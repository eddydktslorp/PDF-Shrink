"""Punto de entrada del .exe de PDFShrink.

    PDFShrink.exe                           (doble clic)  → abre la interfaz en una ventana de escritorio
    PDFShrink.exe informe.pdf -n fuerte     → línea de comandos, igual que «pdfshrink»

PyInstaller necesita un script suelto (no un módulo con imports relativos como pdfshrink/__main__.py),
por eso existe este archivo.
"""
import os
import sys


def _title(text: str) -> None:
    """Pone un título amigable a la ventana de la consola (solo Windows)."""
    if os.name == "nt":
        try:
            import ctypes

            ctypes.windll.kernel32.SetConsoleTitleW(text)
        except Exception:
            pass


def run() -> int:
    from pdfshrink import __version__
    from pdfshrink.cli import main

    double_click = len(sys.argv) == 1
    if double_click:
        sys.argv.extend(["--ui", "--escritorio"])
        _title(f"PDFShrink {__version__}")
    try:
        return main()
    except Exception:  # noqa: BLE001 — si no, la ventana se cierra sola y el error se pierde
        import traceback

        traceback.print_exc()
        if double_click:
            try:
                input("\nAlgo salió mal. Presiona Enter para cerrar…")
            except EOFError:
                pass
        return 1


if __name__ == "__main__":
    raise SystemExit(run())
