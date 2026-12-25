"""Genera empaquetado/icon.ico, el icono del .exe. Solo hace falta volver a ejecutarlo si cambias el diseño:

    python empaquetado/make_icon.py
"""
from pathlib import Path

from PIL import Image, ImageDraw

HERE = Path(__file__).parent
TEAL = (11, 107, 94, 255)          # el verde de la interfaz (#0B6B5E)
WHITE = (255, 255, 255, 255)
SIZES = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]


def draw(px: int = 1024) -> Image.Image:
    """Hoja con contorno blanco y un bloque lleno adentro (el mismo motivo del logo de la interfaz), sobre verde."""
    k = px / 256
    img = Image.new("RGBA", (px, px), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((0, 0, px - 1, px - 1), radius=58 * k, fill=TEAL)
    d.rounded_rectangle((52 * k, 34 * k, 204 * k, 222 * k), radius=20 * k, outline=WHITE, width=round(17 * k))
    d.rounded_rectangle((90 * k, 112 * k, 166 * k, 194 * k), radius=11 * k, fill=WHITE)
    return img


if __name__ == "__main__":
    draw().resize((256, 256), Image.LANCZOS).save(HERE / "icon.ico", sizes=SIZES)   # dibuja en grande y reduce: bordes suaves
    print("Listo:", HERE / "icon.ico")
