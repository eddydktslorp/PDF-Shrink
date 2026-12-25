"""Línea de comandos: nombres de salida, códigos de salida, JSON y modos de escritura."""
from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import pytest

from pdfshrink.cli import EXIT_FAILED, EXIT_OK, EXIT_TARGET, EXIT_USAGE, SUFFIX, main


@pytest.fixture
def work(tmp_path: Path, photo_pdf: Path) -> Path:
    """Carpeta de trabajo con una copia del PDF de prueba («informe.pdf»)."""
    shutil.copy(photo_pdf, tmp_path / "informe.pdf")
    return tmp_path


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_default_output_goes_next_to_the_original_and_never_touches_it(work, capsys):
    src = work / "informe.pdf"
    before = _sha(src)
    assert main([str(src)]) == EXIT_OK
    out = work / f"informe{SUFFIX}.pdf"
    assert out.exists() and out.stat().st_size < src.stat().st_size * 0.5
    assert _sha(src) == before
    assert "informe.pdf" in capsys.readouterr().out


def test_never_overwrites_an_existing_output(work):
    src = work / "informe.pdf"
    assert main([str(src), "-q"]) == EXIT_OK
    assert main([str(src), "-q"]) == EXIT_OK
    assert (work / f"informe{SUFFIX}.pdf").exists()
    assert (work / f"informe{SUFFIX} (2).pdf").exists()


def test_output_folder_and_output_file(work):
    assert main([str(work / "informe.pdf"), "-o", str(work / "salida"), "-q"]) == EXIT_OK
    assert (work / "salida" / "informe.pdf").exists()
    assert main([str(work / "informe.pdf"), "-o", str(work / "pequeño.pdf"), "-q"]) == EXIT_OK
    assert (work / "pequeño.pdf").exists()


def test_replace_in_place(work):
    src = work / "informe.pdf"
    size = src.stat().st_size
    assert main([str(src), "--reemplazar", "-q"]) == EXIT_OK
    assert src.stat().st_size < size
    assert sorted(p.name for p in work.iterdir()) == ["informe.pdf"]      # sin copias ni archivos .tmp


def test_replace_and_output_cannot_be_combined(work):
    with pytest.raises(SystemExit) as e:
        main([str(work / "informe.pdf"), "--reemplazar", "-o", str(work / "x")])
    assert e.value.code == 2


def test_json_report(work, capsys):
    assert main([str(work / "informe.pdf"), "--json"]) == EXIT_OK
    rows = json.loads(capsys.readouterr().out)
    assert len(rows) == 1
    row = rows[0]
    assert row["status"] == "compressed" and row["level"] == "balanced"
    assert row["final"] < row["original"] and row["saved_pct"] > 50
    assert Path(row["output"]).exists()


def test_spanish_level_names(work, capsys):
    assert main([str(work / "informe.pdf"), "-n", "fuerte", "--json"]) == EXIT_OK
    assert json.loads(capsys.readouterr().out)[0]["level"] == "strong"


def test_folder_scan_never_reprocesses_its_own_outputs(work, capsys):
    for _ in range(2):
        assert main([str(work), "-q"]) == EXIT_OK        # crea «informe_comprimido.pdf» y luego «... (2).pdf»
    capsys.readouterr()
    assert main([str(work), "--json"]) == EXIT_OK        # la tercera vez solo debe procesar el original
    rows = json.loads(capsys.readouterr().out)
    assert [Path(r["file"]).name for r in rows] == ["informe.pdf"]
    assert {p.name for p in work.glob("*.pdf")} == {
        "informe.pdf", f"informe{SUFFIX}.pdf", f"informe{SUFFIX} (2).pdf", f"informe{SUFFIX} (3).pdf"}


def test_missing_file_and_no_arguments(capsys):
    assert main(["no_existe.pdf"]) == EXIT_FAILED
    assert "No se encontró" in capsys.readouterr().err
    assert main([]) == EXIT_USAGE
    assert "pdfshrink" in capsys.readouterr().out         # muestra la ayuda


def test_partial_missing_and_empty_folder_are_failures(work, tmp_path, capsys):
    src = work / "informe.pdf"
    assert main([str(src), str(work / "no-existe.pdf"), "-q"]) == EXIT_FAILED
    assert "No se encontró" in capsys.readouterr().err
    empty = tmp_path / "vacia"
    empty.mkdir()
    assert main([str(empty), "-q"]) == EXIT_FAILED


@pytest.mark.parametrize("extra", [["-t", "0B"], ["--hilos", "0"], ["--hilos", "-1"], ["--puerto", "70000"]])
def test_invalid_numeric_options_are_usage_errors(work, extra):
    with pytest.raises(SystemExit) as e:
        main([str(work / "informe.pdf"), *extra])
    assert e.value.code == 2


def test_desktop_flag_requires_ui(work):
    with pytest.raises(SystemExit) as e:
        main([str(work / "informe.pdf"), "--escritorio"])
    assert e.value.code == 2


def test_a_broken_file_is_reported_not_a_crash(tmp_path, capsys):
    bad = tmp_path / "roto.pdf"
    bad.write_bytes(b"esto no es un pdf")
    assert main([str(bad)]) == EXIT_FAILED
    assert "✗" in capsys.readouterr().out
    assert not list(tmp_path.glob(f"*{SUFFIX}*"))


def test_target_exit_codes(work):
    src = work / "informe.pdf"
    assert main([str(src), "-t", f"{src.stat().st_size // 2048}KB", "-q"]) == EXIT_OK      # la mitad: se alcanza
    assert main([str(src), "-t", "1KB", "-q"]) == EXIT_TARGET                              # imposible: código 3


def test_version_and_invalid_level(capsys):
    with pytest.raises(SystemExit) as e:
        main(["--version"])
    assert e.value.code == 0 and "PDFShrink" in capsys.readouterr().out
    with pytest.raises(SystemExit) as e:
        main(["x.pdf", "-n", "inexistente"])
    assert e.value.code == 2


def test_ultra_level_and_help_lists_the_names_you_type(work, capsys):
    src = work / "informe.pdf"
    assert main([str(src), "-n", "ultra", "-q"]) == EXIT_OK
    out = work / f"informe{SUFFIX}.pdf"
    assert out.stat().st_size < src.stat().st_size * 0.2
    with pytest.raises(SystemExit):
        main(["--help"])
    help_text = capsys.readouterr().out
    for name in ("sin-perdida", "equilibrado", "fuerte", "maximo", "ultra"):
        assert name in help_text
