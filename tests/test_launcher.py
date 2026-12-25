"""El .exe gráfico abre la interfaz; el .exe de CLI conserva los argumentos de terminal."""
import importlib.util
import sys
from pathlib import Path

import pytest

LAUNCHER = Path(__file__).resolve().parent.parent / "empaquetado" / "launcher.py"


@pytest.fixture()
def launcher(monkeypatch):
    spec = importlib.util.spec_from_file_location("pdfshrink_launcher", LAUNCHER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.error_messages = []
    monkeypatch.setattr(module, "_show_error", lambda message: module.error_messages.append(message))
    return module


def fake_main(calls, error=None, code=0):
    def main(argv=None):
        calls.append(list(sys.argv[1:]))
        if error:
            raise error
        return code
    return main


def test_gui_exe_opens_the_desktop_ui(launcher, monkeypatch):
    calls = []
    monkeypatch.setattr("pdfshrink.cli.main", fake_main(calls))
    monkeypatch.setattr(sys, "executable", "PDFShrink.exe")
    monkeypatch.setattr(sys, "argv", ["PDFShrink.exe"])
    assert launcher.run() == 0
    assert calls == [["--ui", "--escritorio"]]
    assert launcher.error_messages == []


def test_cli_exe_keeps_command_line_arguments(launcher, monkeypatch):
    calls = []
    monkeypatch.setattr("pdfshrink.cli.main", fake_main(calls))
    monkeypatch.setattr(sys, "executable", "PDFShrink-cli.exe")
    monkeypatch.setattr(sys, "argv", ["PDFShrink-cli.exe", "informe.pdf", "-n", "fuerte"])
    assert launcher.run() == 0
    assert calls == [["informe.pdf", "-n", "fuerte"]]
    assert launcher.error_messages == []


def test_gui_exe_ignores_file_arguments_and_opens_the_ui(launcher, monkeypatch):
    calls = []
    monkeypatch.setattr("pdfshrink.cli.main", fake_main(calls))
    monkeypatch.setattr(sys, "executable", "PDFShrink.exe")
    monkeypatch.setattr(sys, "argv", ["PDFShrink.exe", "informe.pdf", "--reemplazar"])
    assert launcher.run() == 0
    assert calls == [["--ui", "--escritorio"]]


def test_development_launcher_keeps_cli_arguments(launcher, monkeypatch):
    calls = []
    monkeypatch.setattr("pdfshrink.cli.main", fake_main(calls))
    monkeypatch.setattr(sys, "executable", sys.executable)
    monkeypatch.setattr(sys, "argv", ["launcher.py", "informe.pdf"])
    assert launcher.run() == 0
    assert calls == [["informe.pdf"]]


def test_an_error_in_the_gui_exe_shows_a_dialog(launcher, monkeypatch, capsys):
    monkeypatch.setattr("pdfshrink.cli.main", fake_main([], error=RuntimeError("fallo de prueba")))
    monkeypatch.setattr(sys, "executable", "PDFShrink.exe")
    monkeypatch.setattr(sys, "argv", ["PDFShrink.exe"])
    assert launcher.run() == 1
    assert len(launcher.error_messages) == 1
    assert "fallo de prueba" in launcher.error_messages[0]


def test_an_error_in_the_cli_exe_does_not_show_a_dialog(launcher, monkeypatch, capsys):
    monkeypatch.setattr("pdfshrink.cli.main", fake_main([], error=RuntimeError("fallo de prueba")))
    monkeypatch.setattr(sys, "executable", "PDFShrink-cli.exe")
    monkeypatch.setattr(sys, "argv", ["PDFShrink-cli.exe", "informe.pdf"])
    assert launcher.run() == 1
    assert launcher.error_messages == []
    assert "fallo de prueba" in capsys.readouterr().err
