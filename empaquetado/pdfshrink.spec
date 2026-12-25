# -*- mode: python ; coding: utf-8 -*-
"""Receta de PyInstaller para PDFShrink. Desde la carpeta del proyecto:

    pyinstaller --noconfirm --clean --distpath builds --workpath build empaquetado/pdfshrink.spec

    → builds/PDFShrink/      carpeta con PDFShrink.exe (interfaz, sin consola), PDFShrink-cli.exe (terminal)
                             y sus archivos (lo recomendado): abre en un par de segundos, no deja archivos
                             temporales y suele dar menos falsos avisos del antivirus
    PDFSHRINK_ONEFILE=1 …    → builds/PDFShrink.exe un solo archivo, más fácil de compartir; pero se descomprime en
                             una carpeta temporal cada vez que se abre (tarda más y, si cierras la ventana a la
                             fuerza, esa carpeta temporal se queda ahí)

En Windows pone además el icono (empaquetado/icon.ico) y los datos de versión del .exe.
PyInstaller compila para el sistema donde se ejecuta: el .exe hay que crearlo en Windows (build_exe.bat).
"""
import os
import re
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all

ROOT = Path(SPECPATH).resolve().parent                 # SPECPATH: carpeta de este archivo (la define PyInstaller)
WEB = ROOT / "pdfshrink" / "web"
NAME = "PDFShrink"
AUTHOR = "eddydktslorp"
WINDOWS = sys.platform == "win32"
ONEFILE = os.environ.get("PDFSHRINK_ONEFILE") == "1"
VERSION = re.search(r'__version__\s*=\s*"([^"]+)"', (ROOT / "pdfshrink" / "__init__.py").read_text(encoding="utf-8")).group(1)


def version_file() -> str:
    """Datos de versión de Windows («Propiedades → Detalles» y nombre en el Administrador de tareas)."""
    nums = [int(n) for n in re.findall(r"\d+", VERSION)][:4]
    nums += [0] * (4 - len(nums))
    dotted = ".".join(map(str, nums))
    text = f"""# UTF-8
VSVersionInfo(
  ffi=FixedFileInfo(
    filevers={tuple(nums)},
    prodvers={tuple(nums)},
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo([
      StringTable(u'0C0A04B0', [
        StringStruct(u'FileDescription', u'PDFShrink — compresor de PDF'),
        StringStruct(u'FileVersion', u'{dotted}'),
        StringStruct(u'InternalName', u'{NAME}'),
        StringStruct(u'CompanyName', u'{AUTHOR}'),
        StringStruct(u'LegalCopyright', u'Copyright (C) 2026 {AUTHOR}'),
        StringStruct(u'Author', u'{AUTHOR}'),
        StringStruct(u'OriginalFilename', u'{NAME}.exe'),
        StringStruct(u'ProductName', u'{NAME}'),
        StringStruct(u'ProductVersion', u'{dotted}')
      ])
    ]),
    VarFileInfo([VarStruct(u'Translation', [3082, 1200])])
  ]
)
"""
    # «workpath» (en minúscula) es la carpeta «build» y la define PyInstaller; con «WORKPATH» la receta fallaba con NameError.
    out = Path(globals().get("workpath") or ROOT / "build") / "version_info.txt"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    return str(out)


# La interfaz web (página y tipografía) se busca junto al código del paquete: debe quedar en pdfshrink/web/.
datas = [
    (str(WEB / "index.html"), "pdfshrink/web"),
    (str(WEB / "fonts"), "pdfshrink/web/fonts"),
    (str(ROOT / "LICENSE"), "."),
    (str(ROOT / "empaquetado" / "icon.ico"), "empaquetado"),
]


def used(entry) -> bool:
    """PyMuPDF 2.x trae un análisis de maquetación con IA (pymupdf/layout: modelos ONNX, ~50 MB) y cabeceras de
    desarrollo (mupdf-devel) que PDFShrink no usa. collect_all trae el paquete ENTERO (incluidas las bibliotecas
    nativas, que es lo que importa en Windows), así que se descarta lo que sobra."""
    text = " ".join(entry) if isinstance(entry, (tuple, list)) else str(entry)
    text = text.replace("\\", "/")
    return not any(skip in text for skip in ("pymupdf/layout", "pymupdf.layout", "mupdf-devel"))


binaries, hiddenimports = [], []
pkg_datas, pkg_binaries, pkg_hidden = collect_all("pymupdf")   # motor de PDF
datas += [d for d in pkg_datas if used(d)]
binaries += [b for b in pkg_binaries if used(b)]
hiddenimports += [h for h in pkg_hidden if used(h)]

a = Analysis(
    [str(ROOT / "empaquetado" / "launcher.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    # Piezas pesadas que PDFShrink no usa: solo las necesitan las pruebas, el benchmark o el análisis con IA de PyMuPDF.
    excludes=["tkinter", "numpy", "scipy", "skimage", "matplotlib", "pytest", "IPython",
              "onnxruntime", "networkx", "pandas", "yaml", "psutil", "tabulate", "pymupdf4llm", "pymupdf_layout"],
    noarchive=False,
)
pyz = PYZ(a.pure)

VERSION_FILE = version_file()                          # se genera siempre; solo Windows lo incrusta en el .exe

common = dict(
    debug=False,
    strip=False,
    upx=False,                                         # UPX hace que los antivirus desconfíen más y a veces rompe DLL
    icon=str(ROOT / "empaquetado" / "icon.ico") if WINDOWS else None,
    version=VERSION_FILE if WINDOWS else None,
)

if ONEFILE:
    # Un solo archivo para el usuario final: interfaz gráfica, sin ventana de consola.
    exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], runtime_tmpdir=None, name=NAME, console=False, **common)
else:
    exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name=NAME, console=False, **common)
    cli = EXE(pyz, a.scripts, [], exclude_binaries=True, name=f"{NAME}-cli", console=True, **common)
    coll = COLLECT(exe, cli, a.binaries, a.datas, strip=False, upx=False, name=NAME)
