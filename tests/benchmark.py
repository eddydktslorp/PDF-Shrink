"""Auditoría de calidad del compresor, INDEPENDIENTE del motor.

El motor ya verifica cada resultado por su cuenta; este script lo vuelve a medir con otra vara
(a color, página por página, sin desenfoque) para comprobar que esa verificación es honesta.

    python tests/benchmark.py                     # crea ./samples (si no existe) y prueba los 5 niveles
    python tests/benchmark.py mis_pdf/            # usa tus propios PDF
    python tests/benchmark.py -n balanced,strong  # solo algunos niveles
    python tests/benchmark.py --markdown          # tabla lista para pegar en el README

Por cada combinación archivo × nivel mide: peso, ahorro, tiempo, imágenes cambiadas, páginas y texto
idénticos, y la PEOR página en PSNR (dB) y SSIM (0-1; 1 = idéntica).
SSIM necesita scikit-image (opcional):  pip install scikit-image
"""
from __future__ import annotations

import argparse
import math
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))     # permite ejecutarlo sin instalar el paquete
sys.path.insert(0, str(HERE))

import numpy as np          # noqa: E402
import pymupdf              # noqa: E402

from make_samples import crear_todo                     # noqa: E402
from pdfshrink import LADDER, PdfShrinkError, compress, fmt_pct, fmt_size   # noqa: E402
from pdfshrink.engine import quiet_mupdf                # noqa: E402

try:
    from skimage.metrics import structural_similarity
except ImportError:         # SSIM es opcional
    structural_similarity = None

DPI = 100


def _utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def _positive_int(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError("debe ser un número entero") from None
    if value < 1:
        raise argparse.ArgumentTypeError("debe ser mayor que cero")
    return value


def _pages_to_check(n: int, limit: int) -> list[int]:
    if n <= limit:
        return list(range(n))
    step = (n - 1) / (limit - 1)
    return sorted({round(i * step) for i in range(limit)})


def _render(doc: pymupdf.Document, i: int) -> np.ndarray:
    pix = doc[i].get_pixmap(dpi=DPI, colorspace=pymupdf.csRGB, alpha=False)
    return np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 3)


def _psnr(a: np.ndarray, b: np.ndarray) -> float:
    mse = float(np.mean((a.astype(np.float32) - b.astype(np.float32)) ** 2))
    return 99.0 if mse < 1e-6 else min(99.0, 10 * math.log10(255.0**2 / mse))


def audit(orig: bytes, out: bytes, limit: int) -> dict:
    """Compara el PDF comprimido con el original. Devuelve las peores cifras de las páginas revisadas."""
    a = pymupdf.open(stream=orig, filetype="pdf")
    b = pymupdf.open(stream=out, filetype="pdf")
    try:
        r = {"pages_ok": a.page_count == b.page_count, "text_ok": True, "psnr": 99.0,
             "ssim": 1.0 if structural_similarity else None}
        if not r["pages_ok"]:
            return {**r, "text_ok": False, "psnr": 0.0, "ssim": 0.0 if structural_similarity else None}
        for i in _pages_to_check(a.page_count, limit):
            if a[i].get_text() != b[i].get_text():
                r["text_ok"] = False
            ra, rb = _render(a, i), _render(b, i)
            if ra.shape != rb.shape:
                return {**r, "psnr": 0.0, "ssim": 0.0 if structural_similarity else None}
            r["psnr"] = min(r["psnr"], _psnr(ra, rb))
            if structural_similarity:
                r["ssim"] = min(r["ssim"], float(structural_similarity(ra, rb, channel_axis=2, data_range=255)))
        return r
    finally:
        a.close()
        b.close()


def main() -> int:
    _utf8()
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("rutas", nargs="*", help="PDF y/o carpetas con PDF (por defecto ./samples; se crea si no existe)")
    p.add_argument("-n", "--niveles", default=",".join(LADDER), help="lista separada por comas (por defecto: todos)")
    p.add_argument("--paginas", type=_positive_int, default=6,
                   help="máximo de páginas a comparar por archivo (por defecto 6)")
    p.add_argument("--markdown", action="store_true", help="imprimir la tabla en formato Markdown")
    args = p.parse_args()

    quiet_mupdf()
    files: list[Path] = []
    for path in [Path(x) for x in args.rutas] or [Path("samples")]:
        if path.suffix.lower() == ".pdf":
            files.append(path)
            continue
        if not path.exists() or not any(path.glob("*.pdf")):
            print(f"Creando PDF de muestra en {path}/ …", flush=True)
            crear_todo(path)
        files += sorted(path.glob("*.pdf"))
    levels = [x.strip() for x in args.niveles.split(",") if x.strip()]

    print(f"PyMuPDF {pymupdf.__version__} · {os.cpu_count()} núcleos · "
          f"SSIM {'sí' if structural_similarity else 'no (pip install scikit-image)'}", flush=True)
    head = ["Archivo", "Nivel", "Original", "Final", "Ahorro", "Tiempo", "Imágenes", "PSNR mín", "SSIM mín", "Texto"]
    rows: list[list[str]] = []
    problems = 0

    def show(row: list[str]) -> None:
        rows.append(row)
        if not args.markdown:
            print(f"{row[0]:<20}{row[1]:<12}{row[2]:>10}{row[3]:>10}{row[4]:>8}{row[5]:>8}{row[6]:>10}"
                  f"{row[7]:>10}{row[8]:>10}  {row[9]}", flush=True)

    if not args.markdown:
        print(f"{head[0]:<20}{head[1]:<12}{head[2]:>10}{head[3]:>10}{head[4]:>8}{head[5]:>8}{head[6]:>10}"
              f"{head[7]:>10}{head[8]:>10}  {head[9]}")
        print("-" * 118)

    for f in files:
        data = f.read_bytes()
        for lv in levels:
            try:
                out, res = compress(data, lv)
            except PdfShrinkError as e:        # p. ej. PDF protegido con contraseña: se omite, no es un fallo del motor
                show([f.stem, lv, fmt_size(len(data)), "—", "—", "—", "—", "—", "—", f"omitido: {e}"])
                continue
            a = audit(data, out, args.paginas)
            bad = (res.final > res.original or not a["pages_ok"] or not a["text_ok"])
            problems += bad
            changed = f"{res.images_changed}/{res.images}" if res.images else "—"
            show([f.stem, lv, fmt_size(res.original), fmt_size(res.final), f"−{fmt_pct(res.saved_pct)}%",
                  f"{res.seconds:.1f}s", changed, f"{a['psnr']:.1f} dB",
                  f"{a['ssim']:.4f}" if a["ssim"] is not None else "—",
                  "✓" if not bad else "✗ DIFERENTE"])

    if args.markdown:
        print("| " + " | ".join(head) + " |")
        print("|" + "|".join(["---"] * len(head)) + "|")
        for row in rows:
            print("| " + " | ".join(row) + " |")
    print(f"\n{len(rows)} combinaciones · {problems} con problemas")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
