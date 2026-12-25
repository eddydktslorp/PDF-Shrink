"""Fixtures compartidos de las pruebas.

Los PDF se generan al vuelo (no hay archivos binarios en el repositorio) y son pequeños:
toda la suite corre en pocos segundos.
"""
from __future__ import annotations

import io
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))     # permite correr pytest sin instalar el paquete
sys.path.insert(0, str(HERE))

import pymupdf   # noqa: E402
import pytest    # noqa: E402

from make_samples import foto_sintetica   # noqa: E402

PASSWORD = "secreto"
TEXTO = "Árbol, canción y niño: texto con tildes que no debe alterarse."
PARRAFO = ("Lorem ipsum dolor sit amet, consectetur adipiscing elit, sed do eiusmod tempor incididunt ut labore "
           "et dolore magna aliqua. Ut enim ad minim veniam, quis nostrud exercitation ullamco laboris. ") * 3


def _build_photo_pdf(path: Path) -> Path:
    """Página 1: texto, un enlace y una foto de 2000×1400 px dibujada a 5 pulgadas (~400 ppp: de sobra).
    Página 2: solo texto. Con título y autor en los metadatos."""
    doc = pymupdf.open()
    p1 = doc.new_page(width=595, height=842)
    p1.insert_text((50, 60), TEXTO, fontsize=11)
    p1.insert_link({"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(50, 48, 300, 66), "uri": "https://example.com"})
    jpeg = io.BytesIO()
    foto_sintetica(2000, 1400, 7).save(jpeg, "JPEG", quality=95)
    p1.insert_image(pymupdf.Rect(50, 90, 410, 90 + 360 * 1400 / 2000), stream=jpeg.getvalue())
    p2 = doc.new_page(width=595, height=842)
    p2.insert_textbox(pymupdf.Rect(50, 60, 545, 400), PARRAFO, fontsize=10)
    doc.set_metadata({"title": "Informe de prueba", "author": "Autor de prueba"})
    doc.save(path, deflate=True)
    doc.close()
    return path


@pytest.fixture(scope="session")
def password() -> str:
    return PASSWORD


@pytest.fixture(scope="session")
def photo_pdf(tmp_path_factory) -> Path:
    """PDF de 2 páginas con una foto sobredimensionada: se puede comprimir mucho."""
    return _build_photo_pdf(tmp_path_factory.mktemp("muestras") / "informe.pdf")


@pytest.fixture(scope="session")
def photo_bytes(photo_pdf: Path) -> bytes:
    return photo_pdf.read_bytes()


@pytest.fixture(scope="session")
def encrypted_bytes(photo_pdf: Path) -> bytes:
    """El mismo PDF, cifrado con contraseña."""
    with pymupdf.open(photo_pdf) as doc:
        return doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw=PASSWORD, owner_pw=PASSWORD, deflate=True)


@pytest.fixture(scope="session")
def tiny_bytes() -> bytes:
    """Un PDF mínimo que ya viene optimizado: no hay nada que ganar."""
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "Hola")
    data = doc.tobytes(garbage=4, deflate=True)
    doc.close()
    return data
