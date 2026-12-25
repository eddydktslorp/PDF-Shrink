"""El .exe: doble clic (sin argumentos) abre la interfaz web; con argumentos se comporta como la línea de comandos."""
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
    module.console_calls = []
    monkeypatch.setattr(module, "_set_console_visible", lambda visible: module.console_calls.append(visible))
    return module


def fake_main(calls, error=None):
    def main(argv=None):
        calls.append(list(sys.argv[1:]))
        if error:
            raise error
        return 0
    return main


def test_double_click_opens_the_web_ui(launcher, monkeypatch):
    calls = []
    monkeypatch.setattr("pdfshrink.cli.main", fake_main(calls))
    monkeypatch.setattr(sys, "argv", ["PDFShrink.exe"])
    assert launcher.run() == 0
    assert calls == [["--ui", "--escritorio"]]
    assert launcher.console_calls == [False]


def test_with_arguments_it_behaves_like_the_command_line(launcher, monkeypatch):
    calls = []
    monkeypatch.setattr("pdfshrink.cli.main", fake_main(calls))
    monkeypatch.setattr(sys, "argv", ["PDFShrink.exe", "informe.pdf", "-n", "fuerte"])
    assert launcher.run() == 0
    assert calls == [["informe.pdf", "-n", "fuerte"]]
    assert launcher.console_calls == []


def test_an_error_after_double_click_waits_so_the_window_does_not_vanish(launcher, monkeypatch, capsys):
    asked = []
    monkeypatch.setattr("pdfshrink.cli.main", fake_main([], error=RuntimeError("fallo de prueba")))
    monkeypatch.setattr(sys, "argv", ["PDFShrink.exe"])
    monkeypatch.setattr("builtins.input", lambda prompt="": asked.append(prompt) or "")
    assert launcher.run() == 1
    assert len(asked) == 1
    assert "fallo de prueba" in capsys.readouterr().err
    assert launcher.console_calls == [False, True]


def test_an_error_with_arguments_does_not_wait_for_a_key(launcher, monkeypatch):
    monkeypatch.setattr("pdfshrink.cli.main", fake_main([], error=RuntimeError("fallo de prueba")))
    monkeypatch.setattr(sys, "argv", ["PDFShrink.exe", "informe.pdf"])
    monkeypatch.setattr("builtins.input", lambda prompt="": pytest.fail("no debe pedir ninguna tecla"))
    assert launcher.run() == 1
