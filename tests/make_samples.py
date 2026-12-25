"""Genera PDFs de muestra para probar el compresor (no necesita archivos externos).

    python tests/make_samples.py              -> crea ./samples/*.pdf
    python tests/make_samples.py otra_carpeta -> los crea en otra carpeta

Cada PDF imita un caso real:
    escaneo_gris.pdf    hoja escaneada en blanco y negro, guardada como JPEG "RGB"
    escaneo_color.pdf   hoja fotografiada con el celular (papel amarillento + sello rojo)
    fotos.pdf           fotos de alta resolución (JPEG y PNG sin pérdida)
    capturas.pdf        capturas de pantalla (pocos colores, texto nítido)
    transparencias.pdf  imágenes con canal alfa (transparencia)
    informe.pdf         texto + gráficos + alguna foto (un trabajo típico)
    diapositivas.pdf    láminas 16:9 con fondo grande
    texto.pdf           solo texto (casi no hay nada que comprimir)
"""
from __future__ import annotations

import io
import sys
from pathlib import Path

import numpy as np
import pymupdf
from PIL import Image, ImageDraw, ImageFilter, ImageFont

A4 = (595, 842)  # puntos
SLIDE = (960, 540)

_PARRAFO = (
    "Lorem ipsum dolor sit amet, consectetur adipiscing elit, sed do eiusmod tempor "
    "incididunt ut labore et dolore magna aliqua. Ut enim ad minim veniam, quis nostrud "
    "exercitation ullamco laboris nisi ut aliquip ex ea commodo consequat. Duis aute irure "
    "dolor in reprehenderit in voluptate velit esse cillum dolore eu fugiat nulla pariatur. "
)


# --------------------------------------------------------------------------- utilidades
def _font(px: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for nombre in ("DejaVuSans.ttf", "arial.ttf", "Arial.ttf", "LiberationSans-Regular.ttf"):
        try:
            return ImageFont.truetype(nombre, px)
        except OSError:
            continue
    return ImageFont.load_default(px)


def _lineas(texto: str, font, ancho_px: int) -> list[str]:
    salida, actual = [], ""
    for palabra in texto.split():
        prueba = f"{actual} {palabra}".strip()
        if font.getlength(prueba) <= ancho_px:
            actual = prueba
        else:
            salida.append(actual)
            actual = palabra
    if actual:
        salida.append(actual)
    return salida


def _jpeg(img: Image.Image, calidad: int) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=calidad)
    return buf.getvalue()


def _png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "PNG", compress_level=3)
    return buf.getvalue()


def _fractal(rng, w: int, h: int, octavas: int = 7, persistencia: float = 0.55):
    """Ruido con espectro 1/f: se parece a las texturas de una foto real."""
    acc = np.zeros((h, w), np.float32)
    amp, total = 1.0, 0.0
    for o in range(octavas):
        celdas = 2 ** (o + 2)
        cw = max(2, round(celdas * w / max(w, h)))
        ch = max(2, round(celdas * h / max(w, h)))
        chico = Image.fromarray((rng.random((ch, cw)) * 255).astype(np.uint8))
        acc += np.asarray(chico.resize((w, h), Image.BICUBIC), np.float32) / 255.0 * amp
        total += amp
        amp *= persistencia
    return acc / total


def foto_sintetica(w: int, h: int, semilla: int = 0) -> Image.Image:
    rng = np.random.default_rng(semilla)
    img = np.stack([_fractal(rng, w, h) for _ in range(3)], axis=-1)
    img = (img - img.min()) / (np.ptp(img) + 1e-6)
    img = np.clip((img - 0.5) * 1.8 + 0.5, 0, 1)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    sujeto = np.exp(-(((xx - w * 0.5) / (w * 0.28)) ** 2 + ((yy - h * 0.55) / (h * 0.3)) ** 2))[..., None]
    img = img * (1 - 0.5 * sujeto) + np.array([0.8, 0.55, 0.4], np.float32) * (0.5 * sujeto)
    img += rng.normal(0, 0.012, img.shape).astype(np.float32)  # ruido de sensor
    return Image.fromarray((np.clip(img, 0, 1) * 255).astype(np.uint8), "RGB")


def hoja_escaneada(w: int = 2480, h: int = 3508, *, color: bool, semilla: int = 0) -> Image.Image:
    """Una hoja A4 a ~300 ppp con texto, tabla, ruido, viñeteo y leve inclinación."""
    rng = np.random.default_rng(semilla)
    papel = (247, 241, 222) if color else (246, 246, 246)
    img = Image.new("RGB", (w, h), papel)
    d = ImageDraw.Draw(img)
    f, fb = _font(round(w * 0.0185)), _font(round(w * 0.026))
    d.text((w * 0.09, h * 0.05), f"Informe de práctica - hoja {semilla + 1}", font=fb, fill=(28, 28, 28))
    y = h * 0.1
    interlineado = f.size * 1.45
    while y < h * 0.9:
        for linea in _lineas(_PARRAFO, f, int(w * 0.82)):
            d.text((w * 0.09, y), linea, font=f, fill=(35, 35, 35))
            y += interlineado
            if y > h * 0.9:
                break
        y += interlineado * 0.7
    for i in range(6):  # una tablita
        d.line([(w * 0.09, h * 0.9 + i * 14), (w * 0.91, h * 0.9 + i * 14)], fill=(60, 60, 60), width=3)
    if color:
        d.ellipse([w * 0.66, h * 0.82, w * 0.86, h * 0.82 + w * 0.2], outline=(190, 30, 40), width=12)
        d.text((w * 0.70, h * 0.87), "APROBADO", font=fb, fill=(190, 30, 40))
    img = img.rotate(0.35, resample=Image.BICUBIC, fillcolor=papel).filter(ImageFilter.GaussianBlur(0.8))
    arr = np.asarray(img, np.float32)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    arr *= (1 - 0.35 * ((xx / w - 0.5) ** 2 + (yy / h - 0.5) ** 2))[..., None]
    arr += rng.normal(0, 4.0, (h, w, 1)).astype(np.float32)  # ruido de cámara (luminancia)
    if color:
        arr += rng.normal(0, 1.5, arr.shape).astype(np.float32)
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), "RGB")


def captura(w: int = 2400, h: int = 1500, semilla: int = 0) -> Image.Image:
    """Captura de pantalla falsa: fondos planos, texto antialias, pocos colores."""
    img = Image.new("RGB", (w, h), (255, 255, 255))
    d = ImageDraw.Draw(img)
    f, fb = _font(34), _font(46)
    d.rectangle([0, 0, w, 110], fill=(22, 93, 120))
    d.text((40, 30), f"Panel de control #{semilla + 1}", font=fb, fill=(255, 255, 255))
    d.rectangle([0, 110, 380, h], fill=(238, 242, 245))
    for i in range(12):
        d.text((50, 160 + i * 80), f"Menú opción {i + 1}", font=f, fill=(40, 50, 60))
    colores = [(34, 139, 94), (214, 120, 30), (60, 90, 200), (180, 50, 70)]
    for fila in range(14):
        y = 170 + fila * 75
        d.line([(420, y + 60), (w - 40, y + 60)], fill=(220, 224, 228), width=2)
        d.text((430, y), f"Paciente {fila + 1:03d} - control prenatal", font=f, fill=(30, 30, 30))
        d.rounded_rectangle([w - 420, y - 4, w - 120, y + 46], 12, fill=colores[fila % 4])
        d.text((w - 400, y + 2), "Ver detalle", font=f, fill=(255, 255, 255))
    return img


def grafico(w: int = 1600, h: int = 900, semilla: int = 0) -> Image.Image:
    rng = np.random.default_rng(semilla)
    img = Image.new("RGB", (w, h), (255, 255, 255))
    d = ImageDraw.Draw(img)
    f = _font(30)
    d.line([(120, 80), (120, h - 120), (w - 60, h - 120)], fill=(0, 0, 0), width=4)
    ancho = (w - 220) // 12
    for i in range(12):
        alto = int(rng.integers(120, h - 300))
        x = 150 + i * ancho
        d.rectangle([x, h - 120 - alto, x + ancho - 22, h - 120], fill=(48, 110, 190))
        d.text((x, h - 100), f"M{i + 1}", font=f, fill=(0, 0, 0))
    d.text((140, 30), "Casos por mes", font=_font(40), fill=(0, 0, 0))
    return img


def _nueva_pagina(doc, tam):
    return doc.new_page(width=tam[0], height=tam[1])


def _guardar(doc, ruta: Path) -> None:
    # deflate=True: sin esto PyMuPDF deja las imágenes PNG sin comprimir (irreal)
    doc.save(ruta, deflate=True)


# --------------------------------------------------------------------------- PDFs
def pdf_escaneo(ruta: Path, *, color: bool, paginas: int = 4, w: int = 2480, h: int = 3508) -> Path:
    doc = pymupdf.open()
    for i in range(paginas):
        pagina = _nueva_pagina(doc, A4)
        pagina.insert_image(pagina.rect, stream=_jpeg(hoja_escaneada(w, h, color=color, semilla=i), 92))
    _guardar(doc, ruta)
    return ruta


def pdf_fotos(ruta: Path, *, escala: float = 1.0) -> Path:
    doc = pymupdf.open()
    w, h = round(3000 * escala), round(2000 * escala)
    p = _nueva_pagina(doc, A4)  # JPEG enorme dibujado pequeño (~900 ppp efectivos)
    p.insert_image(pymupdf.Rect(50, 60, 545, 60 + 495 * h / w), stream=_jpeg(foto_sintetica(w, h, 1), 95))
    p.insert_text((50, 40), "Foto A: JPEG calidad 95", fontsize=12)
    p = _nueva_pagina(doc, A4)  # PNG sin pérdida a ~300 ppp
    w2, h2 = round(1700 * escala), round(1150 * escala)
    p.insert_image(pymupdf.Rect(50, 60, 545, 60 + 495 * h2 / w2), stream=_png(foto_sintetica(w2, h2, 2)))
    p.insert_text((50, 40), "Foto B: PNG sin pérdida", fontsize=12)
    p = _nueva_pagina(doc, A4)  # JPEG a ~200 ppp (ya razonable)
    w3, h3 = round(1650 * escala), round(1100 * escala)
    p.insert_image(pymupdf.Rect(50, 60, 545, 60 + 495 * h3 / w3), stream=_jpeg(foto_sintetica(w3, h3, 3), 88))
    p.insert_text((50, 40), "Foto C: JPEG calidad 88", fontsize=12)
    _guardar(doc, ruta)
    return ruta


def pdf_capturas(ruta: Path, *, paginas: int = 3) -> Path:
    doc = pymupdf.open()
    for i in range(paginas):
        p = _nueva_pagina(doc, A4)
        p.insert_image(pymupdf.Rect(30, 60, 565, 60 + 535 * 1500 / 2400), stream=_png(captura(semilla=i)))
        p.insert_text((30, 40), f"Captura {i + 1}", fontsize=12)
    _guardar(doc, ruta)
    return ruta


def pdf_transparencias(ruta: Path) -> Path:
    doc = pymupdf.open()
    for i in range(2):
        p = _nueva_pagina(doc, A4)
        p.draw_rect(p.rect, color=None, fill=(0.85, 0.92, 0.98))
        w, h = 1800, 1200
        foto = foto_sintetica(w, h, 10 + i)
        yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
        alfa = np.clip(1.4 - 1.6 * np.sqrt(((xx / w - 0.5) / 0.5) ** 2 + ((yy / h - 0.5) / 0.5) ** 2), 0, 1)
        foto.putalpha(Image.fromarray((alfa * 255).astype(np.uint8), "L"))
        p.insert_image(pymupdf.Rect(40, 100, 555, 100 + 515 * h / w), stream=_png(foto))
        p.insert_text((40, 60), f"Imagen con transparencia {i + 1}", fontsize=14)
    _guardar(doc, ruta)
    return ruta


def pdf_informe(ruta: Path, *, paginas: int = 8) -> Path:
    doc = pymupdf.open()
    for i in range(paginas):
        p = _nueva_pagina(doc, A4)
        p.insert_text((50, 60), f"Capítulo {i + 1}", fontsize=20)
        p.insert_textbox(pymupdf.Rect(50, 80, 545, 330), _PARRAFO * 3, fontsize=10.5)
        if i % 2 == 0:
            p.insert_image(pymupdf.Rect(50, 340, 545, 340 + 495 * 900 / 1600), stream=_png(grafico(semilla=i)))
        else:
            p.insert_image(pymupdf.Rect(50, 340, 545, 340 + 495 * 1200 / 1800), stream=_jpeg(foto_sintetica(1800, 1200, 20 + i), 93))
    _guardar(doc, ruta)
    return ruta


def pdf_diapositivas(ruta: Path, *, laminas: int = 10) -> Path:
    doc = pymupdf.open()
    fondo = _jpeg(foto_sintetica(2400, 1350, 99), 90)  # el mismo fondo en todas las láminas
    for i in range(laminas):
        p = _nueva_pagina(doc, SLIDE)
        p.insert_image(p.rect, stream=fondo)
        p.draw_rect(pymupdf.Rect(40, 40, 920, 140), color=None, fill=(1, 1, 1), fill_opacity=0.8)
        p.insert_text((60, 100), f"Lámina {i + 1}: resultados", fontsize=32)
        p.insert_image(pymupdf.Rect(560, 170, 920, 170 + 360 * 900 / 1600), stream=_png(grafico(semilla=i)))
    _guardar(doc, ruta)
    return ruta


def pdf_texto(ruta: Path, *, paginas: int = 20) -> Path:
    doc = pymupdf.open()
    for i in range(paginas):
        p = _nueva_pagina(doc, A4)
        p.insert_text((50, 60), f"Página {i + 1}", fontsize=16)
        p.insert_textbox(pymupdf.Rect(50, 80, 545, 800), _PARRAFO * 9, fontsize=10)
    _guardar(doc, ruta)
    return ruta


def crear_todo(carpeta: Path) -> dict[str, Path]:
    carpeta.mkdir(parents=True, exist_ok=True)
    return {
        "escaneo_gris": pdf_escaneo(carpeta / "escaneo_gris.pdf", color=False),
        "escaneo_color": pdf_escaneo(carpeta / "escaneo_color.pdf", color=True),
        "fotos": pdf_fotos(carpeta / "fotos.pdf"),
        "capturas": pdf_capturas(carpeta / "capturas.pdf"),
        "transparencias": pdf_transparencias(carpeta / "transparencias.pdf"),
        "informe": pdf_informe(carpeta / "informe.pdf"),
        "diapositivas": pdf_diapositivas(carpeta / "diapositivas.pdf"),
        "texto": pdf_texto(carpeta / "texto.pdf"),
    }


if __name__ == "__main__":
    destino = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("samples")
    for nombre, ruta in crear_todo(destino).items():
        print(f"{nombre:16s} {ruta.stat().st_size / 1e6:7.2f} MB  {ruta}")
