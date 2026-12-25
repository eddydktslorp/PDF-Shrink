"""Punto de entrada de los ejecutables de PDFShrink.

    PDFShrink.exe                           → interfaz en una ventana de escritorio (sin consola)
    PDFShrink-cli.exe informe.pdf -n fuerte → línea de comandos, igual que «pdfshrink»

PyInstaller necesita un script suelto (no un módulo con imports relativos como pdfshrink/__main__.py),
por eso existe este archivo.
"""
import os
import sys
from pathlib import Path


def _mode() -> str:
    """Detecta si el ejecutable es el de interfaz, el de CLI o un intérprete de desarrollo."""
    stem = Path(sys.executable).stem.lower()
    if stem == "pdfshrink":
        return "gui"
    if stem == "pdfshrink-cli":
        return "cli"
    return "python"


def _show_error(message: str) -> None:
    """En la app gráfica no hay consola: muestra el error en un diálogo nativo."""
    if os.name == "nt":
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(0, message, "PDF Shrink", 0x10)
            return
        except Exception:
            pass
    try:
        print(message, file=sys.stderr)
    except Exception:
        pass


def run() -> int:
    from pdfshrink.cli import main

    mode = _mode()
    gui = mode == "gui" or (mode == "python" and len(sys.argv) == 1)
    if mode == "gui":
        # El ejecutable gráfico siempre abre la interfaz. Para terminal está PDFShrink-cli.exe.
        sys.argv = [sys.argv[0], "--ui", "--escritorio"]
    elif gui:
        sys.argv.extend(["--ui", "--escritorio"])

    try:
        code = main()
    except Exception:  # noqa: BLE001 — sin consola, una traza perdería el error
        import traceback

        if gui:
            _show_error("PDF Shrink no pudo iniciarse.\n\n" + traceback.format_exc())
        else:
            traceback.print_exc()
        return 1
    if gui and code != 0:
        _show_error(f"PDF Shrink no pudo iniciar la interfaz (código {code}).")
    return code


if __name__ == "__main__":
    raise SystemExit(run())
