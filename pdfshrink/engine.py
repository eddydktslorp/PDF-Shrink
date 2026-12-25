"""Motor de compresión de PDF.

  • PyMuPDF abre y guarda el PDF, localiza las imágenes y mide a qué tamaño se dibujan.
  • images.recode (Pillow) decide y recodifica cada imagen, en varios hilos.
  • Antes de entregar nada se VERIFICA el resultado: páginas, marcadores, texto y enlaces en
    todas las páginas, y aspecto visual en una muestra. Si algo no cuadra, ese resultado se
    descarta. Jamás se devuelve un archivo más grande que el original, salvo que se pida
    quitar metadatos y el archivo saneado necesite más bytes.

El texto y los gráficos vectoriales no se tocan: solo cambian las imágenes y la estructura.
"""
from __future__ import annotations

import math
import os
import re
import shutil
import time
import zlib
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

import pymupdf
from PIL import Image, ImageFilter

from .images import psnr_luma, recode
from .levels import DEFAULT_LEVEL, LADDER, Level, get_level

Progress = Callable[[str, int, int], None]   # (etapa, hecho, total)

MIN_IMAGE_BYTES = 24 * 1024      # imágenes más pequeñas no merecen el esfuerzo
MAX_PIXELS = 150_000_000         # por seguridad de memoria (una sola imagen)
MAX_INFLIGHT_PIXELS = 100_000_000   # píxeles decodificados a la vez (en cola o en proceso): acota la memoria en escaneos enormes
FONT_PASS_MAX_BYTES = 256 * 1024 * 1024   # por encima de este peso no se reducen las fuentes: aportan poco y cuestan mucha memoria
MIN_FIDELITY_DB = 30.0           # por debajo de esto en la verificación visual, se descarta el resultado (cada nivel puede bajarlo)
BLUR_SIGMA = 1.2                 # desenfoque previo a comparar: ignora desfases de medio píxel al remuestrear texto nítido
MIN_STREAM_BYTES = 512           # no se recomprimen streams más pequeños que esto
MIN_FONT_GAIN = 0.03             # el subconjunto de fuentes solo se acepta si ahorra ≥ 3 % del archivo (ver _subset_pass)
OK_COLORSPACES = {"DeviceRGB", "DeviceGray", "ICCBased", "CalRGB", "CalGray"}
SIMPLE_FILTERS = {"ASCII85Decode", "ASCIIHexDecode", "LZWDecode", "RunLengthDecode", "FlateDecode"}


# ───────────────────────────── errores y resultado ─────────────────────────────

class PdfShrinkError(Exception):
    pass


class NotAPdf(PdfShrinkError):
    pass


class PasswordRequired(PdfShrinkError):
    pass


@dataclass
class Result:
    original: int
    final: int
    pages: int
    level: str | None = None          # nivel con el que se generó el resultado (None = se conservó el original)
    images: int = 0                   # imágenes encontradas
    images_changed: int = 0           # imágenes que se reemplazaron
    fidelity_db: float | None = None  # peor PSNR visual en las páginas verificadas
    identical: bool = False           # las páginas verificadas se ven exactamente igual
    kept_original: bool = False
    target: int | None = None
    target_met: bool | None = None
    seconds: float = 0.0
    notes: list[str] = field(default_factory=list)

    @property
    def saved(self) -> int:
        return self.original - self.final

    @property
    def saved_pct(self) -> float:
        return 100.0 * self.saved / self.original if self.original else 0.0

    def to_dict(self) -> dict:
        d = asdict(self)
        d["saved"] = self.saved
        d["saved_pct"] = round(self.saved_pct, 1)
        return d


def fmt_size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if abs(n) < 1024 or unit == "GB":
            return f"{n:.0f} B" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} B"


def fmt_pct(p: float) -> str:
    """Porcentaje para mostrar: entero hasta 95 %, con un decimal desde ahí (97.8, 99.7…) y nunca «100»,
    porque un PDF nunca queda en 0 bytes y «−100 %» sería engañoso."""
    return f"{min(round(p, 1), 99.9):.1f}" if p >= 95 else f"{round(p):.0f}"


def parse_size(text: str) -> int:
    """'2MB', '500 KB', '1,5mb', '800k' → bytes. Sin unidad se interpreta como MB."""
    m = re.fullmatch(r"\s*(\d+(?:[.,]\d+)?)\s*([kmg]?)b?\s*", str(text).lower())
    if not m:
        raise ValueError(f"Tamaño no válido: {text!r} (ejemplos: 2MB, 500KB)")
    mult = {"k": 1024, "": 1024**2, "m": 1024**2, "g": 1024**3}[m.group(2)]
    value = int(float(m.group(1).replace(",", ".")) * mult)
    if value <= 0:
        raise ValueError(f"El tamaño debe ser mayor que cero: {text!r}")
    return value


def quiet_mupdf() -> None:
    """MuPDF escribe sus avisos («syntax error…», «ICC profile…») directo en la terminal, aunque el PDF
    se procese bien. La CLI y la interfaz web los silencian; el motor ya comprueba el resultado por su cuenta."""
    try:
        pymupdf.TOOLS.mupdf_display_errors(False)
        pymupdf.TOOLS.mupdf_display_warnings(False)
    except Exception:      # versiones de PyMuPDF sin esta función: no es grave
        pass


# ───────────────────────────── lectura del PDF ─────────────────────────────

# El PDF de entrada puede venir en memoria (bytes) o de un archivo (Path). Desde un archivo NO se carga entero en
# memoria: PyMuPDF lo lee del disco a medida que lo necesita, así que el tamaño del PDF no está limitado por la RAM.

def _size(src: bytes | Path) -> int:
    return len(src) if isinstance(src, bytes) else src.stat().st_size


def _head(src: bytes | Path, n: int = 2048) -> bytes:
    if isinstance(src, bytes):
        return src[:n]
    with src.open("rb") as f:
        return f.read(n)


def _contains(src: bytes | Path, needle: bytes) -> bool:
    """¿Aparece `needle` en el archivo? Si está en disco se busca por trozos, sin cargarlo entero."""
    if isinstance(src, bytes):
        return needle in src
    keep, tail = len(needle) - 1, b""
    with src.open("rb") as f:
        while chunk := f.read(8 * 1024 * 1024):
            if needle in tail + chunk:
                return True
            tail = chunk[-keep:]
    return False


def _as_source(data: bytes | bytearray | memoryview | str | os.PathLike) -> bytes | Path:
    if isinstance(data, bytes):
        return data
    if isinstance(data, (bytearray, memoryview)):
        return bytes(data)
    return Path(data)


def _open(src: bytes | Path, password: str | None = None) -> pymupdf.Document:
    if b"%PDF-" not in _head(src):
        raise NotAPdf("El archivo no parece ser un PDF.")
    try:
        if isinstance(src, bytes):
            doc = pymupdf.open(stream=src, filetype="pdf")
        else:
            doc = pymupdf.open(str(src), filetype="pdf")
    except Exception as e:   # PyMuPDF lanza varios tipos de error
        raise NotAPdf(f"No se pudo abrir el PDF: {e}") from e
    if doc.needs_pass and not (password and doc.authenticate(password)):
        doc.close()
        raise PasswordRequired("El PDF está protegido con contraseña.")
    if doc.page_count == 0:
        doc.close()
        raise NotAPdf("El PDF no tiene páginas.")
    return doc


def _is_pdfa(doc: pymupdf.Document) -> bool:
    try:
        return "pdfaid:part" in (doc.get_xml_metadata() or "")
    except Exception:
        return False


@dataclass
class _Img:
    xref: int
    pages: set[int]
    smask: int
    w: int
    h: int
    bpc: int
    cs: str
    filters: tuple[str, ...] | None    # cadena de filtros del stream; () = sin comprimir; None = no se pudo saber
    dpi: float = 0.0       # ppp efectivos en el lugar donde se dibuja MÁS GRANDE (0 = no se pudo medir)
    stored: int = 0


def _placements(page: pymupdf.Page, items: list) -> dict[int, float]:
    """ppp efectivos por imagen en esta página. Evita el cálculo de hashes (decodifica todo) salvo ambigüedad."""
    infos = page.get_image_info()
    if not infos:
        return {}
    by_size: dict[tuple[int, int], set[int]] = {}
    for it in items:
        by_size.setdefault((it[2], it[3]), set()).add(it[0])
    if any(len(v) > 1 for v in by_size.values()):
        keyed = [(i.get("xref"), i) for i in page.get_image_info(xrefs=True)]
    else:
        keyed = []
        for i in infos:
            xs = by_size.get((i["width"], i["height"]))
            keyed.append((next(iter(xs)) if xs else None, i))
    out: dict[int, float] = {}
    for xref, inf in keyed:
        if not xref:
            continue
        a, b, c, d = inf["transform"][:4]
        w_pt, h_pt = math.hypot(a, b), math.hypot(c, d)
        if w_pt < 1 or h_pt < 1:
            continue
        # Manda el eje con MENOS píxeles por pulgada: si la imagen se estira, no hay que reducirla por debajo de lo que necesita.
        dpi = min(inf["width"] * 72 / w_pt, inf["height"] * 72 / h_pt)
        out[xref] = min(out.get(xref, dpi), dpi)
    return out


def _inventory(doc: pymupdf.Document) -> dict[int, _Img]:
    imgs: dict[int, _Img] = {}
    for page in doc:
        items = page.get_images(full=True)
        if not items:
            continue
        for it in items:
            if it[0] not in imgs:
                imgs[it[0]] = _Img(xref=it[0], pages={page.number}, smask=it[1], w=it[2], h=it[3],
                                   bpc=it[4], cs=it[5], filters=_filters(doc, it[0]))
            else:
                imgs[it[0]].pages.add(page.number)
        for xref, dpi in _placements(page, items).items():
            if xref in imgs:    # si se dibuja a varios tamaños manda el MÁS GRANDE (menos ppp): es el que más píxeles necesita
                imgs[xref].dpi = dpi if imgs[xref].dpi == 0.0 else min(imgs[xref].dpi, dpi)
    return imgs


def _stored_size(doc: pymupdf.Document, xref: int) -> int:
    kind, val = doc.xref_get_key(xref, "Length")
    if kind == "int":
        return int(val)
    return len(doc.xref_stream_raw(xref) or b"")


def _filters(doc: pymupdf.Document, xref: int) -> tuple[str, ...] | None:
    """Cadena de filtros de un stream, p. ej. ('ASCII85Decode', 'FlateDecode').

    `Page.get_images` solo informa del PRIMER filtro, y productores como ReportLab encadenan ASCII85+Flate,
    así que se lee la cadena completa. () = datos sin comprimir. None = no se pudo saber (se respeta la imagen).
    """
    kind, val = doc.xref_get_key(xref, "Filter")
    if kind == "null":
        return ()
    if kind not in ("name", "array"):
        return None            # p. ej. una referencia indirecta: mejor no tocarla
    return tuple(re.findall(r"/([A-Za-z0-9]+)", val))


def _is_jpeg(im: _Img) -> bool:
    return bool(im.filters) and im.filters[-1] == "DCTDecode"


def _skip_reason(doc: pymupdf.Document, im: _Img) -> str | None:
    """Solo se tocan imágenes 'normales'. Todo lo raro se respeta tal cual.

    Devuelve None si la imagen se puede recomprimir, o por qué no (el texto se usa en los avisos al usuario)."""
    f = im.filters
    last = f[-1] if f else None
    if last == "JPXDecode":
        return "JPEG 2000"
    if last in ("CCITTFaxDecode", "JBIG2Decode") or im.bpc == 1:
        return "de 1 bit (blanco y negro)"            # ya son muy eficientes y delicadas: no se tocan
    if f is None or im.bpc != 8:
        return "de formato poco común"
    if im.cs not in OK_COLORSPACES:
        return "CMYK o indexadas"
    if any(name not in SIMPLE_FILTERS for name in f[:-1]) or (f and f[-1] not in SIMPLE_FILTERS | {"DCTDecode"}):
        return "de formato poco común"
    keys = set(doc.xref_get_keys(im.xref))
    if keys & {"Decode", "Mask", "ImageMask"}:      # inversiones, máscaras por color, stencils
        return "con máscara o colores invertidos"
    if im.smask and "Matte" in doc.xref_get_keys(im.smask):   # alfa premultiplicado
        return "con transparencia premultiplicada"
    return None


def _skipped_note(skipped: dict[str, int], total: int) -> str | None:
    """Aviso cuando buena parte del archivo son imágenes que no se recomprimen: explica por qué el ahorro es menor."""
    weight = sum(skipped.values())
    if not total or weight < 0.3 * total:
        return None
    kinds = ", ".join(sorted(skipped, key=lambda k: skipped[k], reverse=True)[:3])
    return (f"El {100 * weight / total:.0f} % del archivo son imágenes que PDFShrink no recomprime ({kinds}). "
            "Por eso el ahorro es menor.")


def _decode(doc: pymupdf.Document, im: _Img) -> tuple[Image.Image, int] | None:
    pix = pymupdf.Pixmap(doc, im.xref)
    if (pix.alpha or pix.n not in (1, 3) or pix.colorspace is None or pix.colorspace.n != pix.n
            or pix.width * pix.height > MAX_PIXELS):
        return None
    mode = "L" if pix.n == 1 else "RGB"
    return Image.frombuffer(mode, (pix.width, pix.height), pix.samples, "raw", mode, pix.stride, 1), pix.n


def _apply(doc: pymupdf.Document, im: _Img, rec, pix_n: int) -> None:
    x = im.xref
    doc.update_stream(x, rec.data, new=False, compress=False)
    w, h = rec.size
    doc.xref_set_key(x, "Width", str(w))
    doc.xref_set_key(x, "Height", str(h))
    doc.xref_set_key(x, "BitsPerComponent", "8")
    if rec.kind == "jpeg":
        doc.xref_set_key(x, "Filter", "/DCTDecode")
        if "DecodeParms" in doc.xref_get_keys(x):
            doc.xref_set_key(x, "DecodeParms", "null")
    else:
        colors = 1 if rec.mode == "L" else 3
        doc.xref_set_key(x, "Filter", "/FlateDecode")
        doc.xref_set_key(x, "DecodeParms", f"<</Predictor 15/Colors {colors}/BitsPerComponent 8/Columns {w}>>")
    if rec.mode == "L" and pix_n == 3:
        doc.xref_set_key(x, "ColorSpace", "/DeviceGray")


# ───────────────────────────── pasos de optimización ─────────────────────────────

@dataclass
class _Stats:
    images: int = 0
    changed: int = 0
    pages: set[int] = field(default_factory=set)   # páginas donde cambió alguna imagen (para verificar)
    skipped: dict[str, int] = field(default_factory=dict)   # bytes de imágenes que no se recomprimen, según el motivo


def _optimize_images(doc: pymupdf.Document, view: pymupdf.Document, lv: Level, st: _Stats, jobs: int,
                     say: Callable[..., None]) -> None:
    """`doc` es el documento que se guarda; `view` es una copia de solo lectura donde se cargan las páginas
    para medir las imágenes (ver _run: el documento que se guarda no debe cargar páginas)."""
    imgs = _inventory(view)
    st.images = len(imgs)
    todo = []
    for im in imgs.values():
        why = _skip_reason(doc, im)
        try:
            im.stored = _stored_size(doc, im.xref)
        except Exception:
            continue            # no se pudo medir: se respeta tal cual
        if im.stored < MIN_IMAGE_BYTES:
            continue
        if why is None:
            if im.w * im.h > MAX_PIXELS:
                st.skipped["demasiado grande"] = st.skipped.get("demasiado grande", 0) + im.stored
                continue
            todo.append(im)
        else:
            st.skipped[why] = st.skipped.get(why, 0) + im.stored
    todo.sort(key=lambda i: i.stored, reverse=True)       # primero las más pesadas
    total, done, pending, inflight = len(todo), 0, {}, 0
    say("Optimizando imágenes", 0, total)

    with ThreadPoolExecutor(max_workers=jobs) as pool:
        def drain() -> None:
            nonlocal done, inflight
            ready, _ = wait(list(pending), return_when=FIRST_COMPLETED)
            for fut in ready:
                im, pix_n = pending.pop(fut)
                inflight -= im.w * im.h
                done += 1
                try:
                    rec = fut.result()
                except Exception:
                    rec = None      # una imagen problemática nunca debe romper el PDF: se deja igual
                if rec is not None:
                    _apply(doc, im, rec, pix_n)
                    st.changed += 1
                    st.pages.update(im.pages)
                say("Optimizando imágenes", done, total)

        for im in todo:
            px = im.w * im.h
            while pending and inflight + px > MAX_INFLIGHT_PIXELS:    # no acumular más píxeles de los que caben en memoria
                drain()
            try:
                dec = _decode(doc, im)
            except Exception:
                dec = None
            if dec is None:
                done += 1
                st.skipped["de formato poco común"] = st.skipped.get("de formato poco común", 0) + im.stored
                continue
            img, pix_n = dec
            scale = 1.0
            if lv.lossy and lv.dpi and im.dpi > lv.trigger:
                scale = lv.dpi / im.dpi
                if min(img.size) * scale < 64:               # no reducir hasta dejarla minúscula
                    scale = max(scale, min(1.0, 64 / min(img.size)))
            fut = pool.submit(recode, img, scale=scale, level=lv, stored=im.stored,
                              is_jpeg=_is_jpeg(im), exact_only=not lv.lossy)
            pending[fut] = (im, pix_n)
            inflight += px
            if len(pending) >= 2 * jobs:
                drain()
        while pending:
            drain()


def _recompress_streams(doc: pymupdf.Document) -> None:
    """Recomprime con Flate nivel 9 los streams que no son imágenes (contenido, fuentes, etc.). Sin pérdida."""
    for xref in range(1, doc.xref_length()):
        try:
            if not doc.xref_is_stream(xref):
                continue
            flt = doc.xref_get_key(xref, "Filter")[1].replace(" ", "")
            if flt not in ("/FlateDecode", "[/FlateDecode]"):
                continue
            if doc.xref_get_key(xref, "Type")[1] in ("/ObjStm", "/XRef", "/Metadata"):
                continue
            if doc.xref_get_key(xref, "Subtype")[1] == "/Image" or "DecodeParms" in doc.xref_get_keys(xref):
                continue
            raw = doc.xref_stream_raw(xref)
            if len(raw) < MIN_STREAM_BYTES:
                continue
            new = zlib.compress(doc.xref_stream(xref), 9)
            if len(new) < len(raw) * 0.98:
                # OJO: update_stream() borra /Filter aunque se pida compress=False (da el stream por "crudo").
                # Si no se vuelve a declarar, al guardar con deflate=True se comprimiría OTRA vez y el stream
                # quedaría corrupto (fuentes, perfiles ICC y formularios que ningún visor puede leer).
                doc.update_stream(xref, new, new=False, compress=False)
                doc.xref_set_key(xref, "Filter", "/FlateDecode")
        except Exception:
            continue   # optimización oportunista: si un stream da problemas, se deja como está


def _subset_pass(data: bytes, password: str | None) -> bytes | None:
    """Paso aparte (y verificado aparte): deja en cada fuente incrustada solo los glifos que se usan.

    Es lo más delicado de tocar, por eso va separado: si algo sale mal se descarta SOLO este paso y se
    conserva el resultado anterior. Devuelve None si no se pudo o si no ahorra al menos MIN_FONT_GAIN.

    Por qué ese mínimo: reescribir una fuente cambia (muy poco) cómo la dibujan algunos visores —Poppler,
    PDFium— aunque el texto sea el mismo. En un PDF normal las fuentes ya vienen recortadas y el ahorro es
    <1 %: no compensa. Solo vale la pena cuando hay fuentes completas incrustadas y el ahorro es real.
    """
    try:
        doc = _open(data, password)
    except PdfShrinkError:
        return None
    try:
        pdfa = _is_pdfa(doc)
        doc.subset_fonts()          # MuPDF recorre las páginas para saber qué glifos se usan
        out = _save(doc, pdfa)
        return out if len(out) <= len(data) * (1 - MIN_FONT_GAIN) else None
    except Exception:
        return None
    finally:
        doc.close()


def _cleanup(doc: pymupdf.Document, strip: bool) -> None:
    # OJO: no se recorren las páginas con `for page in doc`. Cargar una página hace que MuPDF "arregle" sus
    # anotaciones (les cambia el /Rect, añade /AP vacíos) y esos cambios acaban en el archivo guardado.
    # `page_xref` da el objeto de la página sin cargarla.
    for n in range(doc.page_count):
        px = doc.page_xref(n)
        if doc.xref_get_key(px, "Thumb")[0] != "null":      # miniaturas incrustadas: no sirven de nada
            doc.xref_set_key(px, "Thumb", "null")
        if strip and doc.xref_get_key(px, "PieceInfo")[0] != "null":
            doc.xref_set_key(px, "PieceInfo", "null")
    if strip:
        doc.set_metadata({})
        doc.del_xml_metadata()
        doc.xref_set_key(doc.pdf_catalog(), "PieceInfo", "null")


def _save(doc: pymupdf.Document, pdfa: bool) -> bytes:
    # PDF_ENCRYPT_KEEP: si el original tiene contraseña o restricciones (imprimir, copiar...), el resultado las
    # conserva. Sin esto PyMuPDF guarda el archivo SIN cifrar, y comprimir dejaría al descubierto un PDF protegido.
    opts = dict(garbage=4, deflate=True, deflate_images=True, deflate_fonts=True,
                encryption=pymupdf.PDF_ENCRYPT_KEEP)
    try:
        return doc.tobytes(use_objstms=0 if pdfa else 1, **opts)   # PDF/A-1 no admite object streams
    except TypeError:                                                # PyMuPDF antiguo sin use_objstms
        return doc.tobytes(**opts)


def _run(src: bytes | Path, lv: Level, *, strip: bool, jobs: int,
         password: str | None, progress: Progress | None, label: str) -> tuple[bytes, _Stats]:
    def say(stage: str, a: int = 0, b: int = 0) -> None:
        if progress:
            progress(label + stage, a, b)

    st = _Stats()
    say("Analizando")
    # Dos copias del mismo PDF. `doc` es la que se modifica y se guarda: NUNCA carga páginas, así el archivo
    # solo cambia en lo que el motor decide cambiar. `view` es de solo lectura: ahí se cargan las páginas
    # para medir a qué tamaño se dibuja cada imagen (xref y objetos coinciden porque son los mismos bytes).
    doc = _open(src, password)
    view = _open(src, password)
    try:
        pdfa = _is_pdfa(doc)
        _optimize_images(doc, view, lv, st, jobs, say)
        say("Optimizando estructura")
        _recompress_streams(doc)
        _cleanup(doc, strip)
        say("Guardando")
        return _save(doc, pdfa), st
    finally:
        view.close()
        doc.close()


# ───────────────────────────── verificación ─────────────────────────────

def _render(page: pymupdf.Page) -> tuple[int, int, bytes]:
    pix = page.get_pixmap(dpi=96, colorspace=pymupdf.csGRAY, alpha=False)
    return pix.width, pix.height, pix.samples


def _soft(w: int, h: int, raw: bytes) -> Image.Image:
    """Render con un desenfoque ligero. Comparar así evita falsas alarmas: al reducir 300→200 ppp el texto
    nítido se desplaza medio píxel y el PSNR píxel a píxel se desploma aunque a la vista no cambie nada."""
    return Image.frombytes("L", (w, h), raw).filter(ImageFilter.GaussianBlur(BLUR_SIGMA))


def _plain(value):
    """Convierte objetos de PyMuPDF en datos comparables y estables."""
    if isinstance(value, pymupdf.Rect):
        return tuple(round(float(v), 3) for v in (value.x0, value.y0, value.x1, value.y1))
    if isinstance(value, pymupdf.Point):
        return (round(float(value.x), 3), round(float(value.y), 3))
    if isinstance(value, dict):
        return tuple(sorted((k, _plain(v)) for k, v in value.items()))
    if isinstance(value, (list, tuple)):
        return tuple(_plain(v) for v in value)
    if isinstance(value, float):
        return round(value, 3)
    return value


def _link_signature(links: list[dict]) -> tuple:
    return tuple(_plain(link) for link in links)


class _Reference:
    """El PDF original, listo para compararlo con cada candidato (con caché de lo que ya se calculó)."""

    def __init__(self, src: bytes | Path, password: str | None):
        self.doc = _open(src, password)
        self.pages = self.doc.page_count
        self.toc = self.doc.get_toc()
        self._cache: dict[int, tuple[str, tuple]] = {}
        self._render_cache: dict[int, tuple[int, int, bytes]] = {}
        self._soft_cache: dict[int, Image.Image] = {}

    def close(self) -> None:
        self.doc.close()      # si el original está en disco, así se libera el archivo

    def text_links(self, n: int) -> tuple[str, tuple]:
        if n not in self._cache:
            pg = self.doc[n]
            self._cache[n] = (pg.get_text(), _link_signature(pg.get_links()))
        return self._cache[n]

    def page(self, n: int) -> tuple[str, tuple, tuple[int, int, bytes]]:
        if n not in self._render_cache:
            self._render_cache[n] = _render(self.doc[n])
        return (*self.text_links(n), self._render_cache[n])

    def soft(self, n: int) -> Image.Image:
        if n not in self._soft_cache:
            w, h, raw = self.page(n)[2]
            self._soft_cache[n] = _soft(w, h, raw)
        return self._soft_cache[n]


def _sample(n_pages: int, changed: set[int]) -> list[int]:
    picks = {0, n_pages - 1}
    ch = sorted(changed)
    if ch:
        picks.update(ch[:: max(1, len(ch) // 3)][:3])
    else:
        picks.add(n_pages // 2)
    return sorted(picks)


def _check(ref: _Reference, out: bytes, lv: Level, st: _Stats, password: str | None) -> tuple[bool, float | None, bool]:
    """Compara el candidato con el original. → (aceptable, peor PSNR visual en dB, idéntico)."""
    try:
        new = _open(out, password)
        try:
            if new.page_count != ref.pages or new.get_toc() != ref.toc:
                return False, None, False
            # Texto y enlaces se comparan en todas las páginas. El render, más costoso, se hace
            # sobre la muestra de páginas modificadas.
            for p in range(ref.pages):
                text, links = ref.text_links(p)
                pg = new[p]
                if pg.get_text() != text or _link_signature(pg.get_links()) != links:
                    return False, None, False
            worst, identical = 99.0, True
            for p in _sample(ref.pages, st.pages):
                _text, _links, (w, h, a) = ref.page(p)
                pg = new[p]
                nw, nh, b = _render(pg)
                if (nw, nh) != (w, h):
                    return False, None, False
                if a != b:
                    identical = False
                    if not lv.lossy:                      # "Sin pérdida" debe verse EXACTAMENTE igual
                        return False, None, False
                    worst = min(worst, psnr_luma(ref.soft(p), _soft(w, h, b)))
            if lv.lossy and worst < (lv.verify_db or MIN_FIDELITY_DB):
                return False, None, False
            return True, worst, identical
        finally:
            new.close()
    except Exception:
        return False, None, False


# ───────────────────────────── API pública ─────────────────────────────

@dataclass
class _Cand:
    level: Level
    data: bytes
    stats: _Stats
    fidelity: float | None
    identical: bool


def _compress(src: bytes | Path, level: str | Level = DEFAULT_LEVEL, *, target: int | None = None,
              strip_metadata: bool = False, verify: bool = True, subset_fonts: bool = True,
              jobs: int | None = None, password: str | None = None,
              progress: Progress | None = None) -> tuple[bytes | None, Result]:
    """Núcleo de compress() y compress_path(). Devuelve (pdf_resultante, resumen); el PDF es None si no se
    pudo reducir y conviene quedarse con el original tal cual (así no hace falta cargarlo ni copiarlo)."""
    t0 = time.perf_counter()
    start = get_level(level)
    if jobs is not None and jobs < 1:
        raise ValueError("El número de hilos debe ser al menos 1.")
    jobs = jobs if jobs is not None else min(os.cpu_count() or 2, 8)
    if target is not None and target <= 0:
        raise ValueError("El tamaño objetivo debe ser mayor que cero.")
    size = _size(src)

    doc = _open(src, password)
    res = Result(original=size, final=size, pages=doc.page_count, target=target)
    pdfa = _is_pdfa(doc)
    doc.close()
    if _contains(src, b"/ByteRange"):
        res.notes.append("Tenía firma digital: al comprimir, la firma deja de ser válida.")
    if pdfa:
        res.notes.append("Declara ser PDF/A: se evitaron las funciones que lo rompen, pero revísalo si te lo exigen.")

    if target is not None and size <= target and not strip_metadata:
        res.kept_original, res.target_met = True, True
        res.notes.append("Ya cumple el tamaño objetivo; no hizo falta comprimir.")
        res.seconds = time.perf_counter() - t0
        return None, res

    ref = _Reference(src, password) if verify else None
    try:
        memo: dict[str, _Cand | None] = {}

        def judge(out: bytes, lv: Level, st: _Stats, label: str) -> _Cand | None:
            """Compara un resultado con el original. None = no pasa la verificación."""
            if ref is None:
                return _Cand(lv, out, st, None, False)
            if progress:
                progress(label + "Verificando calidad", 0, 0)
            ok, fid, ident = _check(ref, out, lv, st, password)
            return _Cand(lv, out, st, fid, ident) if ok else None

        def attempt(lv: Level) -> _Cand | None:
            label = f"{lv.label} · " if target is not None else ""
            out, st = _run(src, lv, strip=strip_metadata, jobs=jobs, password=password, progress=progress, label=label)
            cand = judge(out, lv, st, label)
            if cand is None or not subset_fonts or len(out) > FONT_PASS_MAX_BYTES:
                return cand
            if progress:
                progress(label + "Optimizando fuentes", 0, 0)
            out2 = _subset_pass(out, password)
            cand2 = judge(out2, lv, st, label) if out2 is not None else None
            return cand2 or cand          # si las fuentes dan problemas, se queda el resultado anterior

        def lossless() -> _Cand | None:
            if "lossless" not in memo:
                memo["lossless"] = attempt(get_level("lossless"))
            return memo["lossless"]

        ladder = [get_level(k) for k in LADDER] if target is not None else [start]
        cands: list[_Cand] = []
        chosen: _Cand | None = None
        best: _Cand | None = None
        for lv in ladder:
            cand = lossless() if not lv.lossy else attempt(lv)
            if cand is None:
                if lv.lossy:
                    res.notes.append(f"El nivel «{lv.label}» no pasó la verificación y se descartó.")
                continue
            if target is not None:
                # Con objetivo solo conservamos el mejor candidato visto; guardar todos los intentos
                # completos multiplicaría el uso de RAM en PDFs grandes.
                if best is None or len(cand.data) < len(best.data):
                    best = cand
                if len(cand.data) <= target:
                    chosen = cand
                    break
            else:
                cands.append(cand)
        if target is None and (not cands or min(len(c.data) for c in cands) >= size):
            fallback = lossless()         # el nivel pedido no ayudó (o se descartó): al menos, la mejora sin pérdida
            if fallback:
                cands.append(fallback)
        if chosen is None:
            if target is not None:
                chosen = best
            elif cands:
                chosen = min(cands, key=lambda c: len(c.data))

        if chosen is None or (len(chosen.data) >= size and not strip_metadata):
            res.kept_original = True
            out_bytes = None
            res.notes.append("Este PDF ya está muy optimizado: no se pudo reducir sin perder calidad.")
            if strip_metadata:
                res.notes.append("No se pudieron quitar los metadatos: no se obtuvo una versión válida del PDF.")
        else:
            out_bytes = chosen.data
            res.level = chosen.level.key
            res.images, res.images_changed = chosen.stats.images, chosen.stats.changed
            res.fidelity_db, res.identical = chosen.fidelity, chosen.identical
            if strip_metadata and len(out_bytes) >= size:
                res.notes.append("Se quitaron los metadatos del documento, pero el resultado no es más pequeño que el original.")

        seen = chosen or (cands[0] if cands else None)      # lo que no se recomprime no depende del nivel
        note = _skipped_note(seen.stats.skipped, size) if seen else None
        if note:
            res.notes.append(note)
    finally:
        if ref is not None:
            ref.close()

    res.final = len(out_bytes) if out_bytes is not None else size
    if target is not None:
        res.target_met = res.final <= target
        if not res.target_met:
            res.notes.append(f"No se llegó a {fmt_size(target)}: es lo mínimo que se logra sin destruir el documento. "
                             "Prueba dividirlo en partes.")
    res.seconds = time.perf_counter() - t0
    return out_bytes, res


def compress(data: bytes | bytearray | memoryview | str | os.PathLike, level: str | Level = DEFAULT_LEVEL, *,
             target: int | None = None, strip_metadata: bool = False, verify: bool = True,
             subset_fonts: bool = True, jobs: int | None = None, password: str | None = None,
             progress: Progress | None = None) -> tuple[bytes, Result]:
    """Comprime un PDF. Devuelve (pdf_resultante, resumen).

    data           los bytes del PDF; o la ruta de un archivo, que entonces se lee del disco sin cargarlo entero
                   en memoria (no hay límite de tamaño más que el espacio libre y la paciencia).
    level          "lossless" | "balanced" | "strong" | "extreme" | "ultra"
    target         peso máximo deseado en bytes. Si se indica, se ignora `level` y se prueban los niveles
                   de menos a más agresivo hasta que el resultado quepa (el primero que cumpla gana).
    strip_metadata quita autor, título, XMP y datos de edición del documento. Si se pide, se aplica aunque el
                   resultado no sea más pequeño; no sanea anotaciones, adjuntos, formularios ni capas.
    verify         comprueba texto y enlaces de todas las páginas y el aspecto de una muestra (recomendado).
    subset_fonts   deja en cada fuente incrustada solo los glifos usados (se verifica por separado).
    """
    src = _as_source(data)
    out, res = _compress(src, level, target=target, strip_metadata=strip_metadata, verify=verify,
                         subset_fonts=subset_fonts, jobs=jobs, password=password, progress=progress)
    if out is None:                       # no se pudo reducir: se devuelve el original tal cual
        out = src if isinstance(src, bytes) else src.read_bytes()
    return out, res


def compress_path(src: str | os.PathLike, level: str | Level = DEFAULT_LEVEL, **kwargs) -> tuple[bytes | None, Result]:
    """Como compress() (mismos parámetros), pensada para PDF grandes que están en disco: no se cargan enteros en
    memoria. Si no se pudo reducir devuelve (None, resumen): el original queda como está y no se copia nada."""
    return _compress(Path(src), level, **kwargs)


def compress_file(src: str | Path, dst: str | Path, **kwargs) -> Result:
    """Comprime un archivo y escribe el resultado en `dst` (nunca sobrescribe `src`).
    El original se lee del disco sin cargarlo entero en memoria."""
    src, dst = Path(src), Path(dst)
    if src.resolve() == dst.resolve():
        raise PdfShrinkError("El archivo de salida no puede ser el mismo que el original.")
    out, res = _compress(src, **kwargs)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if out is None:
        shutil.copyfile(src, dst)         # ya estaba optimizado: se copia tal cual
    else:
        dst.write_bytes(out)
    return res
