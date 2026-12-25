"""Línea de comandos de PDFShrink.

    pdfshrink informe.pdf                     → informe_comprimido.pdf (nivel Equilibrado)
    pdfshrink *.pdf -n fuerte -o salida/      → todos a la carpeta «salida»
    pdfshrink escaneo.pdf -t 2MB              → el menor cambio posible que quepa en 2 MB
    pdfshrink --ui                            → interfaz de arrastrar y soltar en el navegador
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Callable

from . import __version__
from .engine import (PasswordRequired, PdfShrinkError, Result, compress_path, fmt_pct, fmt_size, parse_size,
                     quiet_mupdf)
from .levels import DEFAULT_LEVEL, LEVELS, NAMES_ES, get_level

SUFFIX = "_comprimido"
OWN_OUTPUT = re.compile(rf"{re.escape(SUFFIX)}(?: \(\d+\))?$")   # «x_comprimido» y «x_comprimido (2)»
EXIT_OK, EXIT_FAILED, EXIT_USAGE, EXIT_TARGET = 0, 1, 2, 3


# ───────────────────────────── presentación ─────────────────────────────

class _Style:
    """Colores ANSI solo si la terminal los admite (y respetando NO_COLOR)."""

    def __init__(self) -> None:
        self.on = sys.stdout.isatty() and "NO_COLOR" not in os.environ
        if self.on and os.name == "nt":
            os.system("")      # activa los códigos ANSI en la consola de Windows 10+

    def _wrap(self, code: str, text: str) -> str:
        return f"\033[{code}m{text}\033[0m" if self.on else text

    def green(self, t: str) -> str: return self._wrap("32", t)
    def yellow(self, t: str) -> str: return self._wrap("33", t)
    def red(self, t: str) -> str: return self._wrap("31", t)
    def dim(self, t: str) -> str: return self._wrap("2", t)
    def bold(self, t: str) -> str: return self._wrap("1", t)


def _utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")   # evita errores con tildes y flechas en consolas antiguas
        except Exception:
            pass


def _progress_printer(enabled: bool) -> tuple[Callable[[str, int, int], None] | None, Callable[[], None]]:
    """Devuelve (callback de progreso, función para borrar la línea). Solo dibuja si stderr es una terminal."""
    if not enabled or not sys.stderr.isatty():
        return None, lambda: None
    width = [0]

    def show(stage: str, done: int, total: int) -> None:
        text = f"  {stage}" + (f" {done}/{total}" if total else "…")
        width[0] = max(width[0], len(text))
        sys.stderr.write("\r" + text.ljust(width[0]))
        sys.stderr.flush()

    def clear() -> None:
        if width[0]:
            sys.stderr.write("\r" + " " * width[0] + "\r")
            sys.stderr.flush()
            width[0] = 0

    return show, clear


# ───────────────────────────── entradas y salidas ─────────────────────────────

def _collect(items: list[str], recursive: bool) -> tuple[list[Path], list[str]]:
    """Expande archivos, carpetas y comodines (Windows no expande *.pdf por su cuenta)."""
    found: list[Path] = []
    missing: list[str] = []
    for item in items:
        path = Path(item)
        if path.is_dir():
            walker = path.rglob("*") if recursive else path.iterdir()
            found += sorted(p for p in walker if p.is_file() and p.suffix.lower() == ".pdf" and not OWN_OUTPUT.search(p.stem))
        elif path.is_file():
            found.append(path)
        elif any(ch in item for ch in "*?["):
            matches = [Path(m) for m in glob.glob(item, recursive=recursive) if Path(m).is_file()]
            if matches:
                found += sorted(matches)
            else:
                missing.append(item)
        else:
            missing.append(item)
    unique: dict[Path, None] = {}
    for p in found:
        unique.setdefault(p.resolve(), None)
    return list(unique), missing


def _unique(path: Path) -> Path:
    """Nunca pisa un archivo existente: «x.pdf» → «x (2).pdf»."""
    if not path.exists():
        return path
    n = 2
    while True:
        candidate = path.with_name(f"{path.stem} ({n}){path.suffix}")
        if not candidate.exists():
            return candidate
        n += 1


def _destination(src: Path, args: argparse.Namespace, several: bool) -> Path:
    if args.salida:
        out = Path(args.salida)
        if out.suffix.lower() == ".pdf" and not several:
            return out
        return out / src.name
    return src.with_name(f"{src.stem}{SUFFIX}.pdf")


def _write_atomic(dst: Path, data: bytes | None, copy_from: Path | None = None) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".tmp")
    try:
        if data is not None:
            tmp.write_bytes(data)
        else:
            shutil.copyfile(copy_from, tmp)   # type: ignore[arg-type]
        os.replace(tmp, dst)
    finally:
        if tmp.exists():
            tmp.unlink()


# ───────────────────────────── proceso de un archivo ─────────────────────────────

def _process(src: Path, args: argparse.Namespace, several: bool, progress) -> dict:
    row: dict = {"file": str(src), "output": None, "status": "error", "error": None}
    try:
        # Desde la ruta: el PDF se lee del disco sin cargarlo entero en memoria (no hay límite de tamaño).
        # Si no se pudo reducir, `out` es None y el original queda como está.
        out, res = compress_path(
            src, args.nivel, target=args.objetivo, strip_metadata=args.quitar_metadatos,
            verify=not args.sin_verificar, subset_fonts=not args.sin_fuentes,
            jobs=args.hilos, password=args.clave, progress=progress,
        )
    except PasswordRequired:
        row["error"] = "protegido con contraseña (usa --clave)"
        return row
    except PdfShrinkError as e:
        row["error"] = str(e)
        return row
    except OSError as e:
        row["error"] = f"no se pudo leer: {e.strerror or e}"
        return row

    row.update(res.to_dict())
    row["status"] = "unchanged" if res.kept_original else "compressed"
    try:
        if args.reemplazar:
            if not res.kept_original and res.final < res.original:
                _write_atomic(src, out)
                row["output"] = str(src)
            elif not res.kept_original:
                # --reemplazar nunca debe agrandar el original. Si pidió quitar metadatos y el
                # resultado saneado pesa igual o más, se conserva el archivo actual.
                row["status"] = "unchanged"
                row["notes"].append("No se reemplazó el original: el resultado no es más pequeño que él.")
        elif not res.kept_original:
            dst = _unique(_destination(src, args, several))
            _write_atomic(dst, out)
            row["output"] = str(dst)
        elif args.salida:                      # carpeta de salida explícita: que quede completa
            dst = _unique(_destination(src, args, several))
            _write_atomic(dst, None, copy_from=src)
            row["output"] = str(dst)
    except OSError as e:
        row["status"], row["error"] = "error", f"no se pudo guardar: {e.strerror or e}"
    return row


def _report(row: dict, st: _Style, index: int, total: int) -> None:
    name = Path(row["file"]).name
    head = f"[{index}/{total}] " if total > 1 else ""
    print(f"\n{head}{st.bold(name)}")
    if row["status"] == "error":
        print("   " + st.red(f"✗ {row['error']}"))
        return
    before = fmt_size(row["original"])
    if row["status"] == "unchanged":
        if row["output"]:
            print(f"   {before} " + st.yellow("— ya estaba optimizado; se copió sin cambios"))
            print(f"   → {row['output']}")
        else:
            print(f"   {before} " + st.yellow("— ya estaba optimizado; no se generó archivo nuevo"))
    else:
        after = fmt_size(row["final"])
        if row["saved"] >= 0:
            saved = st.green(f"−{fmt_pct(row['saved_pct'])}%")
        else:
            saved = st.yellow(f"+{fmt_pct(-row['saved_pct'])}% (más grande)")
        extra = f"nivel {LEVELS[row['level']].label} · {row['seconds']:.1f} s" if row.get("level") else ""
        print(f"   {before} → {st.green(after)}   {saved}   {st.dim(extra)}")
        detail = []
        if row["images"]:
            detail.append(f"imágenes {row['images_changed']}/{row['images']}")
        if row["identical"]:
            detail.append("las páginas se ven idénticas")
        elif row["fidelity_db"] is not None:
            detail.append(f"fidelidad visual {row['fidelity_db']:.0f} dB")
        if detail:
            print("   " + st.dim(" · ".join(detail)))
        if row["output"]:
            print(f"   → {row['output']}")
    if row.get("target") is not None:
        mark = st.green("✓ cumple") if row["target_met"] else st.yellow("✗ no se alcanzó")
        print(f"   objetivo {fmt_size(row['target'])}: {mark}")
    for note in row.get("notes", []):
        print("   " + st.yellow(f"! {note}"))


# ───────────────────────────── argumentos ─────────────────────────────

def _level_arg(text: str) -> str:
    try:
        return get_level(text).key
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from None


def _size_arg(text: str) -> int:
    try:
        return parse_size(text)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from None


def _positive_int(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError("debe ser un número entero") from None
    if value < 1:
        raise argparse.ArgumentTypeError("debe ser mayor que cero")
    return value


def _port_arg(text: str) -> int:
    value = _positive_int(text)
    if value > 65535:
        raise argparse.ArgumentTypeError("debe estar entre 1 y 65535")
    return value


def build_parser() -> argparse.ArgumentParser:
    # La ayuda muestra el nombre en español, que es el que se escribe en -n (el nombre interno en inglés también vale).
    niveles = "\n".join(f"  {NAMES_ES.get(k, k):<12} {lv.label}: {lv.desc}" for k, lv in LEVELS.items())
    p = argparse.ArgumentParser(
        prog="pdfshrink",
        description="Reduce el peso de tus PDF cuidando la calidad. Nunca modifica el original (salvo --reemplazar) "
                    "y no entrega un archivo más grande, salvo al quitar metadatos y hacer falta uno nuevo.",
        epilog="Niveles (-n):\n" + niveles + "\n\nEjemplos:\n"
               "  pdfshrink informe.pdf\n"
               "  pdfshrink carpeta/ -r -n fuerte -o comprimidos/\n"
               "  pdfshrink escaneo.pdf -t 2MB        (la menor compresión que lo deje bajo 2 MB)\n"
               "  pdfshrink --ui                      (interfaz en el navegador)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("archivos", nargs="*", help="PDF, carpetas o comodines (*.pdf)")
    p.add_argument("-n", "--nivel", type=_level_arg, default=DEFAULT_LEVEL,
                   help="sin-perdida | equilibrado | fuerte | maximo | ultra (por defecto: equilibrado)")
    p.add_argument("-t", "--objetivo", type=_size_arg, metavar="TAMAÑO",
                   help="peso máximo deseado (2MB, 500KB…); prueba de menos a más compresión hasta lograrlo")
    p.add_argument("-o", "--salida", metavar="RUTA", help="archivo de salida (si es uno solo) o carpeta de destino")
    p.add_argument("-r", "--recursivo", action="store_true", help="buscar PDF también en las subcarpetas")
    p.add_argument("--reemplazar", action="store_true", help="sobrescribir el original (solo si el resultado es menor)")
    p.add_argument("--quitar-metadatos", action="store_true",
                   help="quitar título, autor y XMP del documento (no anotaciones ni adjuntos)")
    p.add_argument("--clave", metavar="CONTRASEÑA", help="contraseña de PDF protegidos")
    p.add_argument("--hilos", type=_positive_int, metavar="N",
                   help="hilos para procesar imágenes (por defecto: núcleos, máx. 8)")
    p.add_argument("--sin-fuentes", action="store_true", help="no reducir las fuentes incrustadas")
    p.add_argument("--sin-verificar", action="store_true", help="omitir la comprobación del resultado (más rápido, menos seguro)")
    p.add_argument("--json", action="store_true", help="resultado en JSON (para scripts)")
    p.add_argument("-q", "--silencioso", action="store_true", help="mostrar solo errores")
    p.add_argument("--ui", action="store_true", help="abrir la interfaz web local")
    p.add_argument("--escritorio", action="store_true",
                   help="con --ui: abrir en una ventana de escritorio (WebView2)")
    p.add_argument("--puerto", type=_port_arg, default=8765, help="puerto de la interfaz web (por defecto: 8765)")
    p.add_argument("--no-abrir", action="store_true", help="con --ui: no abrir el navegador automáticamente")
    p.add_argument("--version", action="version", version=f"PDFShrink {__version__}")
    return p


def main(argv: list[str] | None = None) -> int:
    import multiprocessing

    multiprocessing.freeze_support()   # necesario si algún día se empaqueta como .exe
    _utf8()
    quiet_mupdf()
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.escritorio and not args.ui:
        parser.error("--escritorio solo se usa con --ui")
    if args.ui:
        from .web.server import serve

        return serve(port=args.puerto, open_browser=not args.no_abrir, desktop=args.escritorio)

    if not args.archivos:
        parser.print_help()
        return EXIT_USAGE
    if args.reemplazar and args.salida:
        parser.error("--reemplazar y --salida no se pueden usar juntos")

    files, missing = _collect(args.archivos, args.recursivo)
    for item in missing:
        print(f"No se encontró: {item}", file=sys.stderr)
    if not files:
        print("No hay PDF que procesar.", file=sys.stderr)
        return EXIT_FAILED
    if args.salida and len(files) > 1 and Path(args.salida).suffix.lower() == ".pdf":
        parser.error("con varios archivos, --salida debe ser una carpeta")

    st = _Style()
    quiet = args.silencioso or args.json
    if not quiet:
        mode = f"objetivo {fmt_size(args.objetivo)}" if args.objetivo else f"nivel {LEVELS[args.nivel].label}"
        print(st.bold(f"PDFShrink {__version__}") + st.dim(f" · {mode}"))

    progress, clear = _progress_printer(not quiet)
    rows: list[dict] = []
    several = len(files) > 1
    for i, src in enumerate(files, 1):
        row = _process(src, args, several, progress)
        clear()
        rows.append(row)
        if args.json:
            if row["status"] == "error":
                print(f"{src.name}: {row['error']}", file=sys.stderr)
        elif not args.silencioso or row["status"] == "error":
            _report(row, st, i, len(files))

    ok = [r for r in rows if r["status"] != "error"]
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    elif not quiet and len(rows) > 1 and ok:
        before, after = sum(r["original"] for r in ok), sum(r["final"] for r in ok)
        diff = before - after
        change = (f"−{fmt_pct(100 * diff / before)}%, ahorro {fmt_size(diff)}" if diff >= 0
                  else f"+{fmt_pct(-100 * diff / before)}%, aumento {fmt_size(-diff)}")
        total = f"Total: {fmt_size(before)} → {fmt_size(after)}  ({change})"
        failed = f"  · {len(rows) - len(ok)} con error" if len(ok) != len(rows) else ""
        print("\n" + st.bold(total) + failed)

    if len(ok) != len(rows) or missing:
        return EXIT_FAILED
    if any(r.get("target_met") is False for r in rows):
        return EXIT_TARGET
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
