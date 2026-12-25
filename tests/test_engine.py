"""Motor: lo que garantiza el compresor (calidad, nunca más grande, objetivo de peso, errores)."""
from __future__ import annotations

import dataclasses
import io
import os

import pymupdf
import pytest
from PIL import Image

from pdfshrink import (LADDER, NotAPdf, PasswordRequired, PdfShrinkError, compress, compress_file, compress_path,
                       fmt_pct, fmt_size, parse_size)
from pdfshrink import engine
from pdfshrink.levels import get_level


def _texts(data: bytes) -> list[str]:
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        return [page.get_text() for page in doc]


@pytest.fixture(scope="module")
def balanced(photo_bytes):
    return compress(photo_bytes, "balanced")


# ───────────────────────────── calidad y peso ─────────────────────────────

def test_balanced_shrinks_a_lot_without_touching_the_text(photo_bytes, balanced):
    out, res = balanced
    assert not res.kept_original
    assert res.level == "balanced"
    assert (res.images, res.images_changed) == (1, 1)
    assert len(out) < len(photo_bytes) * 0.5
    assert res.final == len(out) and res.saved_pct > 50
    assert res.fidelity_db is not None and res.fidelity_db >= 30
    assert _texts(out) == _texts(photo_bytes)


def test_links_and_metadata_survive(balanced):
    out, _ = balanced
    with pymupdf.open(stream=out, filetype="pdf") as doc:
        assert doc.page_count == 2
        assert [link["uri"] for link in doc[0].get_links()] == ["https://example.com"]
        assert doc.metadata["title"] == "Informe de prueba"


def test_strip_metadata(photo_bytes):
    out, _ = compress(photo_bytes, "balanced", strip_metadata=True)
    with pymupdf.open(stream=out, filetype="pdf") as doc:
        assert not doc.metadata.get("title") and not doc.metadata.get("author")


def test_lossless_never_changes_how_pages_look(photo_bytes):
    out, res = compress(photo_bytes, "lossless")
    assert len(out) <= len(photo_bytes)
    assert res.kept_original or res.identical


def test_each_level_is_at_least_as_small_as_the_previous(photo_bytes):
    sizes = [len(compress(photo_bytes, level)[0]) for level in LADDER]
    assert sizes == sorted(sizes, reverse=True)


def test_never_returns_a_bigger_file(tiny_bytes):
    for level in LADDER:
        out, res = compress(tiny_bytes, level)
        assert len(out) <= len(tiny_bytes)
        assert res.final == len(out)
        assert res.kept_original or len(out) < len(tiny_bytes)


# ───────────────────────────── peso objetivo ─────────────────────────────

def test_target_uses_the_gentlest_level_that_fits(photo_bytes, balanced):
    out, res = compress(photo_bytes, target=len(balanced[0]) + 2048)
    assert res.target_met and len(out) <= res.target
    assert res.level == "balanced"          # lossless no alcanza; balanced sí → no se comprime más de lo necesario


def test_target_already_met_returns_the_original_untouched(tiny_bytes):
    out, res = compress(tiny_bytes, target=10 * len(tiny_bytes))
    assert out == tiny_bytes
    assert res.kept_original and res.target_met


def test_strip_metadata_applies_when_target_is_already_met(photo_bytes):
    out, res = compress(photo_bytes, target=10 * len(photo_bytes), strip_metadata=True)
    assert not res.kept_original and res.target_met
    assert res.final < res.original
    with pymupdf.open(stream=out, filetype="pdf") as doc:
        assert not doc.metadata.get("title") and not doc.metadata.get("author")


def test_unreachable_target_is_reported_but_best_effort_is_delivered(photo_bytes):
    out, res = compress(photo_bytes, target=2048)
    assert res.target_met is False
    assert len(out) < len(photo_bytes)
    assert any("No se llegó" in note for note in res.notes)


# ───────────────────────────── errores ─────────────────────────────

def test_encrypted_pdf_needs_the_right_password(encrypted_bytes, password):
    with pytest.raises(PasswordRequired):
        compress(encrypted_bytes, "balanced")
    with pytest.raises(PasswordRequired):
        compress(encrypted_bytes, "balanced", password="incorrecta")
    out, res = compress(encrypted_bytes, "balanced", password=password)
    assert res.images_changed == 1 and len(out) < len(encrypted_bytes)


def test_protected_pdf_stays_protected(encrypted_bytes, password):
    """Comprimir no debe dejar al descubierto un PDF protegido: el resultado conserva la contraseña."""
    out, res = compress(encrypted_bytes, "balanced", password=password)
    assert not res.kept_original and res.images_changed == 1
    with pymupdf.open(stream=out, filetype="pdf") as doc:
        assert doc.needs_pass
        assert not doc.authenticate("incorrecta")
        assert doc.authenticate(password)
        assert doc.page_count == 2


def test_permission_restrictions_are_kept(photo_pdf):
    """Un PDF que abre sin clave pero tiene restricciones (solo imprimir) las conserva al comprimirse."""
    with pymupdf.open(photo_pdf) as src:
        restricted = src.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_128, user_pw="", owner_pw="dueño",
                                 permissions=int(pymupdf.PDF_PERM_PRINT), deflate=True)
    out, res = compress(restricted, "balanced")
    assert not res.kept_original
    with pymupdf.open(stream=restricted, filetype="pdf") as before, pymupdf.open(stream=out, filetype="pdf") as after:
        assert not before.permissions & pymupdf.PDF_PERM_MODIFY      # el original sí está restringido
        assert after.permissions == before.permissions


@pytest.mark.parametrize("data", [b"", b"hola mundo", b"%PDF-1.7\nesto esta roto"])
def test_garbage_is_rejected_with_a_clear_error(data):
    with pytest.raises(NotAPdf):
        compress(data)


def test_compress_file_never_overwrites_the_source(tmp_path, photo_pdf):
    with pytest.raises(PdfShrinkError):
        compress_file(photo_pdf, photo_pdf)
    dst = tmp_path / "subcarpeta" / "salida.pdf"
    res = compress_file(photo_pdf, dst, level="balanced")
    assert dst.exists() and dst.stat().st_size == res.final < photo_pdf.stat().st_size


# ───────────────────────────── utilidades ─────────────────────────────

def test_parse_size():
    assert parse_size("2MB") == 2 * 1024**2
    assert parse_size("500 KB") == 500 * 1024
    assert parse_size("1,5mb") == int(1.5 * 1024**2)
    assert parse_size("800k") == 800 * 1024
    assert parse_size("2") == 2 * 1024**2        # sin unidad: MB
    with pytest.raises(ValueError):
        parse_size("mucho")
    with pytest.raises(ValueError):
        parse_size("0")


def test_invalid_target_and_jobs_are_rejected(photo_bytes):
    with pytest.raises(ValueError):
        compress(photo_bytes, target=0)
    with pytest.raises(ValueError):
        compress(photo_bytes, "balanced", jobs=0)


def test_fmt_size():
    assert fmt_size(500) == "500 B"
    assert fmt_size(1536) == "1.5 KB"
    assert fmt_size(5 * 1024**2) == "5.0 MB"


def test_fmt_pct_never_says_one_hundred():
    assert [fmt_pct(p) for p in (0, 3.4, 49.6, 94.9)] == ["0", "3", "50", "95"]
    assert [fmt_pct(p) for p in (95, 97.84, 98, 99.7)] == ["95.0", "97.8", "98.0", "99.7"]
    assert fmt_pct(99.96) == fmt_pct(99.999) == "99.9"      # un PDF no queda en 0 bytes: «−100 %» engañaría


# ───────────────────────────── sin límite de tamaño: el PDF se lee del disco ─────────────────────────────

def test_a_path_gives_the_same_result_as_the_bytes(photo_pdf, photo_bytes, balanced):
    out, res = compress(photo_pdf, "balanced")                 # ruta: se lee del disco, no se carga entero
    assert out[:5] == b"%PDF-" and res.original == len(photo_bytes)
    assert abs(len(out) - len(balanced[0])) <= 0.01 * len(balanced[0])
    assert _texts(out) == _texts(photo_bytes)


def test_compress_path_returns_none_when_there_is_nothing_to_gain(tmp_path, balanced):
    squeezed = balanced[0]                       # un PDF ya comprimido: una segunda pasada no gana nada
    src = tmp_path / "ya-comprimido.pdf"
    src.write_bytes(squeezed)
    out, res = compress_path(src, "balanced")
    assert out is None and res.kept_original and res.final == res.original == len(squeezed)
    assert compress(src, "balanced")[0] == squeezed       # compress() con la misma ruta devuelve el original tal cual


def test_compress_path_returns_the_pdf_when_it_shrinks(photo_pdf):
    out, res = compress_path(photo_pdf, "balanced")
    assert out is not None and len(out) == res.final < photo_pdf.stat().st_size


def test_compress_file_copies_the_original_when_it_cannot_shrink(tmp_path, balanced):
    src, dst = tmp_path / "a.pdf", tmp_path / "salida" / "b.pdf"
    src.write_bytes(balanced[0])
    res = compress_file(src, dst)
    assert res.kept_original and dst.read_bytes() == balanced[0]


def test_a_missing_file_is_an_oserror_not_a_crash(tmp_path):
    with pytest.raises(OSError):
        compress_path(tmp_path / "no-existe.pdf")


def test_images_waiting_in_memory_are_capped_without_changing_the_result(photo_bytes, balanced, monkeypatch):
    monkeypatch.setattr(engine, "MAX_INFLIGHT_PIXELS", 1)      # cada imagen espera a que acabe la anterior
    out, _ = compress(photo_bytes, "balanced")
    assert abs(len(out) - len(balanced[0])) <= 0.01 * len(balanced[0])


def test_huge_files_skip_the_font_pass_to_save_memory(photo_bytes, monkeypatch):
    monkeypatch.setattr(engine, "FONT_PASS_MAX_BYTES", 1)
    monkeypatch.setattr(engine, "_subset_pass", lambda *a, **k: pytest.fail("no debía recorrer las fuentes"))
    out, res = compress(photo_bytes, "balanced", subset_fonts=True)
    assert len(out) < len(photo_bytes)


# ───────────────────────────── nivel Ultra ─────────────────────────────

def test_ultra_is_the_last_level_and_the_most_aggressive():
    assert LADDER[-1] == "ultra"
    ultra, extreme = get_level("ultra"), get_level("maximo")
    assert ultra.lossy and ultra.dpi < extreme.dpi and ultra.q_min <= extreme.q_min


def test_ultra_shrinks_more_than_extreme_and_the_text_survives(photo_bytes):
    out_x, _ = compress(photo_bytes, "extreme")
    out_u, res = compress(photo_bytes, "ultra")
    assert res.level == "ultra" and len(out_u) < len(out_x)
    assert _texts(out_u) == _texts(photo_bytes)
    assert res.fidelity_db is not None and res.fidelity_db >= 24.0


def test_target_goes_all_the_way_to_ultra_when_it_has_to(photo_bytes):
    ultra_size = len(compress(photo_bytes, "ultra")[0])
    extreme_size = len(compress(photo_bytes, "extreme")[0])
    out, res = compress(photo_bytes, target=(ultra_size + extreme_size) // 2)
    assert res.target_met and res.level == "ultra"


def test_a_level_can_set_its_own_verification_floor(photo_bytes, monkeypatch):
    monkeypatch.setattr(engine, "MIN_FIDELITY_DB", 99.0)       # ningún resultado real llega a 99 dB
    strict = dataclasses.replace(get_level("ultra"), key="x", label="X", verify_db=0.0)
    out, res = compress(photo_bytes, strict)
    assert res.level == "lossless" and any("no pasó la verificación" in n for n in res.notes)
    relaxed = dataclasses.replace(strict, verify_db=20.0)
    out, res = compress(photo_bytes, relaxed)
    assert res.level == "x" and len(out) < len(photo_bytes) * 0.2


# ───────────────────────────── aviso de imágenes que no se recomprimen ─────────────────────────────

def test_it_explains_when_most_of_the_weight_is_images_it_cannot_recompress():
    noise = Image.frombytes("CMYK", (1400, 1400), os.urandom(1400 * 1400 * 4))
    jpeg = io.BytesIO()
    noise.save(jpeg, "JPEG", quality=90)
    doc = pymupdf.open()
    doc.new_page(width=595, height=842).insert_image(pymupdf.Rect(40, 40, 540, 540), stream=jpeg.getvalue())
    data = doc.tobytes()
    doc.close()
    _, res = compress(data, "ultra")
    # MuPDF la guarda con colores invertidos (Decode); según la versión puede figurar como CMYK: cualquiera de las dos
    assert any("no recomprime" in n and ("CMYK" in n or "invertidos" in n) for n in res.notes)


def test_levels_accept_spanish_names():
    assert get_level("equilibrado").key == "balanced"
    assert get_level(" Sin-Perdida ").key == "lossless"      # ignora mayúsculas y espacios
    assert get_level("MÁXIMO").key == "extreme"
    assert get_level("strong").key == "strong"
    assert get_level("ultra").key == "ultra"
    with pytest.raises(ValueError, match="equilibrado"):          # el mensaje lista los nombres que se escriben
        get_level("inexistente")
