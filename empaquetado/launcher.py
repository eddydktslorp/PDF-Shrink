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


def _set_console_visible(visible: bool) -> None:
    """Oculta la consola en el doble clic; solo queda visible la ventana de la interfaz."""
    if os.name != "nt":
        return
    try:
        import ctypes

        hwnd = ctypes.windll.kernel32.GetConsoleWindow()
        if hwnd:
            ctypes.windll.user32.ShowWindow(hwnd, 5 if visible else 0)
    except Exception:
        pass


def _wait_on_error() -> None:
    try:
        input("\nAlgo salió mal. Presiona Enter para cerrar…")
    except EOFError:
        pass


def run() -> int:
    from pdfshrink import __version__
    from pdfshrink.cli import main

    double_click = len(sys.argv) == 1
    if double_click:
        sys.argv.extend(["--ui", "--escritorio"])
        _title(f"PDFShrink {__version__}")
        _set_console_visible(False)
    try:
        code = main()
    except Exception:  # noqa: BLE001 — si no, la ventana se cierra sola y el error se pierde
        import traceback

        if double_click:
            _set_console_visible(True)
        traceback.print_exc()
        if double_click:
            _wait_on_error()
        return 1
    if double_click and code != 0:
        _set_console_visible(True)
        _wait_on_error()
    return code


if __name__ == "__main__":
    raise SystemExit(run())
