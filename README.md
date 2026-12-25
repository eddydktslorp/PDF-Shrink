# PDF Shrink

Reduce el tamaño de los archivos pdf considerablemente sin perder calidad.

PDF Shrink recodifica imágenes y reorganiza la estructura del PDF sin convertir las páginas en imágenes: el texto sigue siendo seleccionable. Funciona desde la terminal, como aplicación de escritorio o interfaz web local, y como biblioteca de Python.

[![Licencia: AGPL v3+](https://img.shields.io/badge/licencia-AGPL--3.0--or--later-0B6B5E.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB.svg)](pyproject.toml)

## Descargar

El ejecutable portable de Windows está en **[Releases](https://github.com/eddydktslorp/PDF-Shrink/releases/latest)**. No necesita Python ni instalación; descomprime el ZIP y ejecuta `PDFShrink.exe`. Al abrirlo se muestra la interfaz en una ventana de escritorio nativa (WebView2), sin ventana de consola ni navegador.

- `PDFShrink-portable.zip`: carpeta portable con `PDFShrink.exe`, `PDFShrink-cli.exe` y sus archivos.
- `PDFShrink.exe`: ejecutable único de la interfaz, sin consola.

## Características

- Reduce imágenes sobredimensionadas y busca la menor calidad JPEG que supere el umbral de cada nivel.
- Mantiene texto, gráficos vectoriales, enlaces y marcadores.
- Verifica todas las páginas: número de páginas, marcadores, texto y enlaces. El aspecto visual se revisa en una muestra de páginas.
- Nunca entrega un archivo más grande, salvo que se pida quitar metadatos y el resultado saneado necesite más bytes. Tampoco sobrescribe el original salvo con `--reemplazar`, y solo si el resultado es menor.
- Conserva contraseñas y restricciones cuando el PDF está protegido.
- La interfaz local solo escucha en `127.0.0.1`, no usa internet ni carga recursos externos.
- Las descargas de PDF y ZIP abren el diálogo nativo «Guardar como» dentro de la aplicación.
- No hace OCR ni rasteriza las páginas.

## Uso desde la terminal

```bash
pip install -e .
pdfshrink informe.pdf                      # → informe_comprimido.pdf
pdfshrink carpeta/ -r -n fuerte -o salida/ # procesa todos los PDF
pdfshrink escaneo.pdf -t 2MB               # busca el primer nivel que quepa en 2 MB
pdfshrink contrato.pdf --clave "secreto"   # PDF protegido
pdfshrink --ui                             # interfaz web local
pdfshrink --ui --escritorio                # ventana de escritorio (pywebview/WebView2)
```

Niveles: `sin-perdida`, `equilibrado` (por defecto), `fuerte`, `maximo`, `ultra`.

Opciones principales:

| Opción | Uso |
|---|---|
| `-n, --nivel` | Nivel de compresión |
| `-t, --objetivo` | Tamaño máximo deseado (`2MB`, `500KB`, etc.) |
| `-o, --salida` | Archivo o carpeta de destino |
| `-r, --recursivo` | Incluye subcarpetas |
| `--reemplazar` | Sustituye el original solo si el resultado es menor |
| `--quitar-metadatos` | Quita título, autor y XMP del documento; no limpia anotaciones, adjuntos, formularios ni capas |
| `--clave` | Contraseña del PDF |
| `--hilos` | Hilos de procesamiento de imágenes |
| `--escritorio` | Con `--ui`: abre una ventana de escritorio en vez del navegador |
| `--json` | Resultado en JSON |
| `--version` | Muestra la versión |

Códigos de salida: `0` correcto, `1` algún archivo falló o faltó, `2` uso incorrecto, `3` no se alcanzó el objetivo de peso.

## Interfaz

```bash
pdfshrink --ui
```

Abre `http://127.0.0.1:8765/` (si está ocupado, prueba los siguientes puertos). Con `--escritorio` se muestra en una ventana nativa usando pywebview; si WebView2 no está disponible, abre el navegador. Permite arrastrar varios PDF, elegir nivel o peso máximo, comparar páginas, descargar cada resultado o un ZIP.

Los temporales se eliminan al cerrar la aplicación y se depuran durante el servidor. El PDF resultante se mantiene en memoria durante la compresión, por lo que archivos muy grandes requieren RAM proporcional al resultado.

## Biblioteca

```python
from pathlib import Path
from pdfshrink import compress, compress_file, compress_path

nuevo, res = compress(Path("informe.pdf").read_bytes(), "balanced")
Path("informe_pequeno.pdf").write_bytes(nuevo)

res = compress_file("informe.pdf", "salida.pdf", level="strong")
nuevo, res = compress_path("escaneo.pdf", "ultra")
```

`compress` devuelve `(bytes, Result)`. `compress_path` devuelve `None` si no se pudo reducir. Errores: `PdfShrinkError`, `NotAPdf` y `PasswordRequired`.

## Desarrollo

Requiere Python 3.11 o superior.

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\Activate.ps1
pip install -e ".[dev,desktop]"   # quita desktop si no vas a usar --escritorio
pytest -q
python tests/benchmark.py
```

El benchmark genera muestras sintéticas y mide tamaño, tiempo, PSNR, SSIM y texto en las páginas revisadas. También acepta PDF propios:

```bash
python tests/benchmark.py mis_pdf/
python tests/benchmark.py -n balanced,strong --markdown
```

## Build portable

```bat
build_exe.bat
build_exe.bat unarchivo
```

La salida fija es `builds/`:

- `builds\PDFShrink\PDFShrink.exe` (interfaz sin consola), `builds\PDFShrink\PDFShrink-cli.exe` (terminal)
  y `builds\PDFShrink-portable.zip` (modo carpeta).
- `builds\PDFShrink.exe` (interfaz, un solo archivo).

Hace falta PyInstaller; el script crea su propio entorno `.venv-exe`.
`PDFShrink.exe` abre directamente la interfaz en una ventana de escritorio. Para la línea de comandos usa el
comando `pdfshrink` instalado o `PDFShrink-cli.exe`, incluido en el ZIP.

## Estructura

```text
pdfshrink/            motor, imágenes, niveles, CLI y servidor web
tests/                pruebas, muestras sintéticas y benchmark
empaquetado/          lanzador, icono y receta de PyInstaller
builds/               salidas locales de los builds (ignoradas por Git)
.github/workflows/    integración continua
```

## Licencia y autoría

© 2026 **eddydktslorp**. Proyecto disponible bajo la [GNU AGPL v3 o posterior](LICENSE).

PDF Shrink usa [PyMuPDF](https://github.com/pymupdf/PyMuPDF), disponible bajo AGPL-3.0 o una licencia comercial de Artifex. Si distribuyes este proyecto debes cumplir la AGPL o contar con la licencia comercial correspondiente. También usa Pillow (HPND), pywebview (BSD-3-Clause) y pythonnet (MIT). La fuente Atkinson Hyperlegible Next se distribuye bajo SIL OFL 1.1; consulta [su licencia](pdfshrink/web/fonts/LICENSE-OFL.txt).
