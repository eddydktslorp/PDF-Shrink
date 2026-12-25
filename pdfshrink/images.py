"""Recodificación de UNA imagen. Solo usa Pillow, así que es seguro ejecutarla en varios hilos.

Estrategia, en orden:
  1. Si la imagen tiene más resolución de la necesaria para su tamaño en la página, se reduce (Lanczos).
  2. Si parece una foto o un escaneo: se busca la calidad JPEG MÁS BAJA que mantenga la fidelidad
     (PSNR de luminancia frente a la referencia) por encima del mínimo del nivel.
  3. Si parece un dibujo o una captura (pocos colores): no se usa JPEG (solo lo permite el nivel «Máximo»).
     Se recodifica sin pérdida con filtros PNG (predictor 15 de PDF), que suele ser mucho más pequeño que
     el Flate "crudo".
  4. Solo se devuelve algo si de verdad ahorra; si no, la imagen original se conserva intacta.
"""
from __future__ import annotations

import io
import math
import struct
from dataclasses import dataclass

from PIL import Image, ImageChops, ImageStat

from .levels import Level

MIN_GAIN_LOSSY = 0.10      # un cambio con pérdida solo se acepta si ahorra ≥ 10 %
MIN_GAIN_EXACT = 0.03      # un cambio exacto (sin pérdida) se acepta si ahorra ≥ 3 %
FLAT_COLORS = 4096         # ≤ N colores distintos → dibujo/captura, no foto
GRAY_TOLERANCE = 12        # diferencia máx. entre canales para tratar un RGB como gris
GRAY_OUTLIERS = 0.0005     # fracción de píxeles que puede superar esa tolerancia
GRAY_STRONG = 40           # ...pero NINGÚN color intenso (sello, marcador, firma azul): si lo hay, se conserva el color
GRAY_STRONG_PIXELS = 16    # píxeles sueltos con color intenso que se toleran como ruido
PNG_COMPARE_MAX_PIXELS = 1_500_000  # hasta este tamaño se compara también contra la versión sin pérdida

RESAMPLE = Image.Resampling.LANCZOS


@dataclass
class Recoded:
    data: bytes
    kind: str                   # "jpeg" o "flate"
    mode: str                   # "L" o "RGB"
    size: tuple[int, int]
    psnr: float | None = None   # None → exacto respecto a la referencia


def psnr_luma(a: Image.Image, b: Image.Image) -> float:
    """PSNR (dB) entre dos imágenes del mismo tamaño, medido sobre la luminancia."""
    if a.mode != "L":
        a = a.convert("L")
    if b.mode != "L":
        b = b.convert("L")
    rms = ImageStat.Stat(ImageChops.difference(a, b)).rms[0]
    return 99.0 if rms < 1e-3 else min(99.0, 20 * math.log10(255.0 / rms))


def _looks_gray(im: Image.Image) -> bool:
    """¿Un RGB cuyos tres canales son casi iguales? (escaneos en 'blanco y negro' guardados como color)"""
    if im.mode != "RGB":
        return False
    r, g, b = im.split()
    limit = GRAY_OUTLIERS * im.width * im.height
    for x, y in ((r, g), (g, b), (r, b)):
        hist = ImageChops.difference(x, y).histogram()
        if sum(hist[GRAY_TOLERANCE + 1:]) > limit or sum(hist[GRAY_STRONG + 1:]) > GRAY_STRONG_PIXELS:
            return False
    return True


def _is_flat(im: Image.Image) -> bool:
    """Dibujo, captura o texto limpio (pocos colores/niveles) en lugar de foto o escaneo."""
    if im.mode == "RGB":
        return im.getcolors(FLAT_COLORS) is not None
    hist = im.histogram()
    n = im.width * im.height
    return sum(1 for c in hist if c > n * 0.001) <= 24


def _flate(im: Image.Image) -> bytes:
    """Datos Flate con filtros PNG por fila: el IDAT de un PNG es exactamente lo que PDF llama Predictor 15."""
    buf = io.BytesIO()
    im.save(buf, "PNG", optimize=True)
    raw = buf.getvalue()
    pos, parts = 8, []
    while pos < len(raw):
        n, kind = struct.unpack_from(">I4s", raw, pos)
        if kind == b"IDAT":
            parts.append(raw[pos + 8: pos + 8 + n])
        pos += 12 + n
    return b"".join(parts)


def _jpeg(ref: Image.Image, lv: Level) -> tuple[bytes, float] | None:
    """Menor calidad JPEG del rango del nivel que cumple la fidelidad mínima; None si ninguna la cumple."""
    ref_l = ref if ref.mode == "L" else ref.convert("L")

    def trial(q: int) -> tuple[bytes, float]:
        buf = io.BytesIO()
        ref.save(buf, "JPEG", quality=q, optimize=True, subsampling="4:2:0" if q < 90 else "4:4:4")
        data = buf.getvalue()
        dec = Image.open(io.BytesIO(data))
        dec.draft("L", dec.size)   # decodifica solo la luminancia: más rápido y es lo que medimos
        dec.load()
        return data, psnr_luma(ref_l, dec)

    lo, hi = lv.q_min, lv.q_max
    q = (lo + hi) // 2
    data, p = trial(q)
    if p >= lv.psnr:
        best, hi = (data, p), q
    else:
        lo = q
        data, p = trial(hi)
        if p < lv.psnr:
            return None          # ni con la calidad máxima del nivel: no es buena candidata a JPEG
        best = (data, p)
    while hi - lo > 4:
        q = (lo + hi) // 2
        data, p = trial(q)
        if p >= lv.psnr:
            best, hi = (data, p), q
        else:
            lo = q
    return best


def recode(img: Image.Image, *, scale: float, level: Level, stored: int,
           is_jpeg: bool, exact_only: bool) -> Recoded | None:
    """Devuelve la nueva versión de la imagen o None si conviene dejarla como está.

    img        imagen decodificada ("L" o "RGB") a su resolución original
    scale      factor de reducción (1.0 = no cambiar el tamaño)
    stored     bytes que ocupa hoy la imagen dentro del PDF
    is_jpeg    ¿hoy está guardada como JPEG? (entonces nunca se pasa a PNG)
    exact_only solo se permiten cambios sin pérdida de píxeles (nivel "Sin pérdida")
    """
    resized = scale < 0.97 and not exact_only
    if resized:
        size = (max(8, round(img.width * scale)), max(8, round(img.height * scale)))
        ref = img.resize(size, RESAMPLE, reducing_gap=3.0)
    else:
        ref = img

    if exact_only:
        if is_jpeg:
            return None
        data = _flate(ref)
        return Recoded(data, "flate", ref.mode, ref.size) if len(data) <= stored * (1 - MIN_GAIN_EXACT) else None

    gray_converted = False
    if _looks_gray(ref):
        ref, gray_converted = ref.convert("L"), True

    # ¿Dibujo/captura o foto? Se decide con la imagen ORIGINAL, no con la reducida: al reducirla, el suavizado de
    # los bordes del texto añade colores y la misma captura cambiaba de «plana» a «foto» según el nivel (acababa
    # en JPEG, o «Máximo» pesaba más que «Fuerte»). Si es un gris guardado como RGB se mide ya en gris: un escaneo
    # con ruido tiene como mucho 256 colores distintos y, medido en RGB, parecería una captura.
    flat = _is_flat(img.convert("L") if gray_converted else img)
    jpeg = None if flat and not level.flat_jpeg else _jpeg(ref, level)
    png = None
    if not is_jpeg and (flat or jpeg is None or ref.width * ref.height <= PNG_COMPARE_MAX_PIXELS):
        png = Recoded(_flate(ref), "flate", ref.mode, ref.size)
    jpg = Recoded(jpeg[0], "jpeg", ref.mode, ref.size, jpeg[1]) if jpeg else None

    if jpg and png:
        best = png if len(png.data) <= 2 * len(jpg.data) else jpg   # lo exacto gana si no es mucho más grande
    else:
        best = jpg or png
    if best is None:
        return None
    exact = best.kind == "flate" and not resized and not gray_converted
    gain = MIN_GAIN_EXACT if exact else MIN_GAIN_LOSSY
    return best if len(best.data) <= stored * (1 - gain) else None
