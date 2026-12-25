"""Interfaz web local de PDFShrink: arrastrar y soltar en el navegador.

Solo escucha en 127.0.0.1, así que los PDF no salen de tu computador. No necesita nada más que
Python (usa solo la biblioteca estándar) y funciona sin internet.

    GET  /                      la página
    GET  /api/config            niveles y versión
    GET  /api/space             espacio libre en disco (lo único que limita el tamaño de un PDF)
    POST /api/compress          cuerpo = el PDF  →  líneas JSON con el progreso y el resultado
    GET  /api/download/<id>     el PDF comprimido
    GET  /api/zip?ids=a,b       varios PDF comprimidos en un .zip
    GET  /api/preview/<id>      una página en PNG  (?which=orig|out&page=1&zoom=1|2)
"""
from __future__ import annotations

import atexit
import errno
import json
import re
import secrets
import shutil
import sys
import tempfile
import threading
import time
import traceback
import webbrowser
import zipfile
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

import pymupdf

from .. import __version__
from ..engine import NotAPdf, PasswordRequired, PdfShrinkError, compress_path, fmt_size, quiet_mupdf
from ..levels import DEFAULT_LEVEL, LEVELS

HERE = Path(__file__).parent
INDEX = HERE / "index.html"
FONTS = HERE / "fonts"
CHUNK = 1024 * 1024                 # la subida y la descarga van por trozos de 1 MB: el PDF nunca se carga entero
DISK_MARGIN = 100 * 1024 * 1024     # holgura de disco que se pide además del original y del resultado
KEEP_SECONDS = 3 * 3600             # los archivos temporales se borran pasadas 3 horas
SUFFIX = "_comprimido"
ID_RE = r"[0-9a-f]{16}"
CSP = ("default-src 'self'; img-src 'self' blob: data:; style-src 'self' 'unsafe-inline'; "
       "script-src 'self' 'unsafe-inline'; connect-src 'self'; font-src 'self'; "
       "object-src 'none'; base-uri 'none'; frame-ancestors 'none'")


# ───────────────────────────── estado compartido ─────────────────────────────

@dataclass
class Entry:
    id: str
    name: str               # nombre sugerido al descargar
    orig: Path
    out: Path
    pages: int
    password: str | None
    created: float


def _download_name(name: str) -> str:
    stem = Path(name.replace("\\", "/")).stem or "documento"
    stem = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", stem).strip(" .")[:120] or "documento"
    return f"{stem}{SUFFIX}.pdf"


def no_space_message(need: int, free: int) -> str:
    return (f"No hay espacio libre en el disco: para comprimir este PDF hacen falta unos {fmt_size(need)} "
            f"(el original y el resultado) y quedan {fmt_size(free)}. Libera espacio y vuelve a intentarlo.")


def _write_problem(e: OSError) -> tuple[int, str, str]:
    """Un fallo al guardar en la carpeta temporal → (código HTTP, tipo, mensaje para el usuario)."""
    if e.errno == errno.ENOSPC:
        return 507, "nospace", "El disco se llenó mientras se guardaba el PDF. Libera espacio y vuelve a intentarlo."
    return 500, "internal", f"No se pudo guardar el PDF en la carpeta temporal: {e.strerror or e}"


class App:
    """Carpeta temporal, historial de resultados y el cerrojo del motor."""

    def __init__(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="pdfshrink_"))
        self.entries: dict[str, Entry] = {}
        self._guard = threading.Lock()      # protege `entries`
        # PyMuPDF no es seguro entre hilos: comprimir y dibujar vistas previas se turnan.
        # Es reentrante para poder dibujar la primera página justo después de comprimir.
        self.work = threading.RLock()
        atexit.register(self.close)

    def add(self, eid: str, name: str, orig: Path, out: bytes | None, pages: int, password: str | None) -> Entry:
        """Registra un resultado. `orig` ya está en disco (se guardó al subirlo); `out` son los bytes del PDF
        comprimido, o None si no se pudo reducir y el «comprimido» es el mismo archivo."""
        self.prune()
        if out is None:
            final = orig
        else:
            final = self.tmp / f"{eid}-out.pdf"
            try:
                final.write_bytes(out)
            except OSError:
                final.unlink(missing_ok=True)
                raise
        entry = Entry(eid, _download_name(name), orig, final, pages, password, time.time())
        with self._guard:
            self.entries[eid] = entry
        return entry

    def get(self, eid: str) -> Entry | None:
        with self._guard:
            return self.entries.get(eid)

    def prune(self) -> None:
        limit = time.time() - KEEP_SECONDS
        with self._guard:
            old = [e for e in self.entries.values() if e.created < limit]
        for e in old:
            # Si Windows impide borrar porque una descarga o vista previa tiene el archivo
            # abierto, conservamos la entrada para reintentar en la siguiente pasada.
            try:
                for f in self.tmp.glob(f"{e.id}-*"):
                    f.unlink(missing_ok=True)
            except OSError:
                continue
            with self._guard:
                if self.entries.get(e.id) is e:
                    del self.entries[e.id]

    def render(self, e: Entry, which: str, page: int, zoom: int) -> bytes | None:
        """Una página como PNG. `zoom` 1 = ajustada a pantalla (~1200 px), 2 = el doble."""
        cache = self.tmp / f"{e.id}-{which}-{page}-{zoom}.png"
        if cache.exists():
            return cache.read_bytes()
        try:
            with self.work:
                doc = pymupdf.open(e.orig if which == "orig" else e.out)
                try:
                    if doc.needs_pass and not doc.authenticate(e.password or ""):
                        return None
                    pg = doc[page - 1]
                    dpi = min(300, max(40, round(1200 * zoom / (max(pg.rect.width, 1) / 72))))
                    png = pg.get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB, alpha=False).tobytes("png")
                finally:
                    doc.close()
        except Exception:
            return None
        cache.write_bytes(png)
        return png

    def close(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)


# ───────────────────────────── servidor ─────────────────────────────

class Handler(BaseHTTPRequestHandler):
    server_version = "PDFShrink"
    sys_version = ""

    @property
    def app(self) -> App:
        return self.server.app      # type: ignore[attr-defined]

    def log_message(self, _fmt: str, *args) -> None:     # sin ruido en la terminal
        pass

    # --- respuestas

    def _send(self, code: int, body: bytes, ctype: str, extra: dict[str, str] | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8",
                   {"Cache-Control": "no-store"})

    def _text(self, code: int, message: str) -> None:
        self._send(code, message.encode("utf-8"), "text/plain; charset=utf-8")

    def _send_file(self, path: Path, ctype: str, extra: dict[str, str] | None = None) -> None:
        """Envía un archivo del disco por trozos (un PDF grande no se carga entero en memoria)."""
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(path.stat().st_size))
        self.send_header("X-Content-Type-Options", "nosniff")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        with path.open("rb") as f:
            shutil.copyfileobj(f, self.wfile, CHUNK)

    def _guard(self) -> bool:
        """Solo atiende a la propia página: evita que otra web abierta en tu navegador use este servidor."""
        port = self.server.server_address[1]
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if self.headers.get("Host", "") not in hosts:
            self._text(403, "Host no permitido.")
            return False
        origin = self.headers.get("Origin")
        if origin and origin not in {f"http://{h}" for h in hosts}:
            self._text(403, "Origen no permitido.")
            return False
        return True

    # --- GET

    def do_GET(self) -> None:
        try:
            if not self._guard():
                return
            url = urlsplit(self.path)
            path, q = url.path, parse_qs(url.query)
            if path in ("/", "/index.html"):
                self._send(200, INDEX.read_bytes(), "text/html; charset=utf-8",
                           {"Cache-Control": "no-cache", "Content-Security-Policy": CSP})
            elif path == "/api/config":
                self._json(200, {"version": __version__, "default": DEFAULT_LEVEL,
                                 "levels": [lv.public() for lv in LEVELS.values()]})
            elif path == "/api/space":
                self._json(200, {"free": shutil.disk_usage(self.app.tmp).free, "margin": DISK_MARGIN})
            elif path.startswith("/fonts/") and re.fullmatch(r"[A-Za-z0-9._-]+\.woff2", path[7:]):
                font = FONTS / path[7:]
                if font.is_file():
                    self._send(200, font.read_bytes(), "font/woff2",
                               {"Cache-Control": "public, max-age=31536000, immutable"})
                else:
                    self._text(404, "No encontrado.")
            elif (m := re.fullmatch(rf"/api/download/({ID_RE})", path)):
                self._download(m.group(1))
            elif path == "/api/zip":
                self._zip(q.get("ids", [""])[0])
            elif (m := re.fullmatch(rf"/api/preview/({ID_RE})", path)):
                self._preview(m.group(1), q)
            else:
                self._text(404, "No encontrado.")
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _download(self, eid: str) -> None:
        e = self.app.get(eid)
        if not e or not e.out.exists():
            return self._text(404, "El archivo ya no está disponible. Vuelve a comprimirlo.")
        ascii_name = e.name.encode("ascii", "replace").decode().replace('"', "'")
        self._send_file(e.out, "application/pdf",
                        {"Content-Disposition": f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(e.name)}"})

    def _zip(self, ids_text: str) -> None:
        entries = [e for i in ids_text.split(",") if re.fullmatch(ID_RE, i) and (e := self.app.get(i)) and e.out.exists()]
        if not entries:
            return self._text(404, "No hay archivos para descargar.")
        tmp = self.app.tmp / f"zip-{secrets.token_hex(6)}.zip"       # se arma en disco, no en memoria
        try:
            used = set()
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED) as z:      # los PDF ya van comprimidos
                for e in entries:
                    name, n = e.name, 2
                    while name in used:
                        name, n = f"{Path(e.name).stem} ({n}).pdf", n + 1
                    used.add(name)
                    z.write(e.out, name)
            self._send_file(tmp, "application/zip", {"Content-Disposition": 'attachment; filename="pdfshrink.zip"'})
        finally:
            tmp.unlink(missing_ok=True)

    def _preview(self, eid: str, q: dict[str, list[str]]) -> None:
        e = self.app.get(eid)
        if not e:
            return self._text(404, "El archivo ya no está disponible.")
        which = "orig" if q.get("which", ["out"])[0] == "orig" else "out"
        zoom = 2 if q.get("zoom", ["1"])[0] == "2" else 1
        try:
            page = int(q.get("page", ["1"])[0])
        except ValueError:
            page = 1
        png = self.app.render(e, which, min(max(page, 1), e.pages), zoom)
        if png is None:
            return self._text(500, "No se pudo dibujar la página.")
        self._send(200, png, "image/png", {"Cache-Control": "private, max-age=3600"})

    # --- POST

    def do_POST(self) -> None:
        try:
            if not self._guard():
                return
            url = urlsplit(self.path)
            if url.path == "/api/compress":
                self._compress(parse_qs(url.query))
            else:
                self._text(404, "No encontrado.")
        except (BrokenPipeError, ConnectionResetError):
            pass

    # --- subida: el PDF se guarda en disco por trozos (sin límite de tamaño y sin llenar la memoria)

    def _drain(self, n: int) -> None:
        """Descarta lo que falte de la subida: si se responde con un error sin leerla, el navegador solo vería
        «conexión cortada» y no el mensaje."""
        try:
            while n > 0:
                chunk = self.rfile.read(min(CHUNK, n))
                if not chunk:
                    break
                n -= len(chunk)
        except OSError:
            pass

    def _fail(self, code: int, kind: str, message: str, unread: int = 0) -> None:
        self._drain(unread)
        self._json(code, {"t": "error", "code": kind, "message": message})

    def _receive(self, dest: Path, length: int) -> tuple[int, str, str] | None:
        """Guarda el cuerpo de la petición en `dest`, de a 1 MB: el PDF nunca está entero en memoria, así que su
        tamaño solo depende del espacio libre en disco. None = todo bien; si no, (código HTTP, tipo, mensaje)."""
        try:
            f = dest.open("wb")
        except OSError as e:
            self._drain(length)
            return _write_problem(e)
        remaining, problem = length, None
        with f:
            while remaining:
                try:
                    chunk = self.rfile.read(min(CHUNK, remaining))
                except OSError:
                    return 400, "bad", "La subida se cortó. Inténtalo otra vez."     # el navegador ya no escucha
                if not chunk:
                    break
                remaining -= len(chunk)
                if problem is None:
                    try:
                        f.write(chunk)
                    except OSError as e:          # p. ej. disco lleno: se sigue leyendo (sin guardar) para poder avisar
                        problem = _write_problem(e)
        if problem is None and remaining:
            problem = 400, "bad", "La subida se cortó. Inténtalo otra vez."
        return problem

    def _compress(self, q: dict[str, list[str]]) -> None:
        app = self.app
        name = q.get("name", ["documento.pdf"])[0] or "documento.pdf"
        level = q.get("level", [DEFAULT_LEVEL])[0]
        strip = q.get("strip", ["0"])[0] == "1"
        password = unquote(self.headers.get("X-Pdf-Password", "")) or None

        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            return self._fail(411, "bad", "Falta el tamaño del archivo.")
        if length <= 0:
            return self._fail(400, "bad", "El archivo está vacío.")

        target = None
        raw_target = q.get("target", [""])[0].strip().replace(",", ".")
        if raw_target:
            try:
                megabytes = float(raw_target)
            except ValueError:
                megabytes = 0.0
            if not 0.05 <= megabytes <= 1e7:             # solo descarta lo absurdo (0, negativos, «inf»…): no hay otro tope
                return self._fail(400, "bad", "El tamaño máximo no es válido.", length)
            target = int(megabytes * 1024 * 1024)

        # No hay un tope de tamaño: lo único que hace falta es sitio en el disco (el original y el resultado).
        app.prune()
        need, free = 2 * length + DISK_MARGIN, shutil.disk_usage(app.tmp).free
        if free < need:
            return self._fail(507, "nospace", no_space_message(need, free), length)

        eid = secrets.token_hex(8)
        orig = app.tmp / f"{eid}-orig.pdf"
        kept = False
        try:
            problem = self._receive(orig, length)
            if problem:
                # Borrar antes de responder: el cliente puede seguir en cuanto recibe el JSON.
                orig.unlink(missing_ok=True)
                return self._json(problem[0], {"t": "error", "code": problem[1], "message": problem[2]})

            # A partir de aquí la respuesta es un flujo de líneas JSON (una por evento).
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            alive = True

            def emit(obj: dict) -> None:
                nonlocal alive
                if not alive:
                    return
                try:
                    self.wfile.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
                    self.wfile.flush()
                except OSError:
                    alive = False       # el navegador cerró la pestaña: se termina el trabajo en silencio

            if not app.work.acquire(blocking=False):
                emit({"t": "queued"})
                app.work.acquire()
            try:
                last = 0.0

                def progress(stage: str, done: int, total: int) -> None:
                    nonlocal last
                    now = time.perf_counter()
                    if now - last < 0.08 and done != total:
                        return
                    last = now
                    emit({"t": "progress", "stage": stage, "done": done, "total": total})

                try:
                    # Desde el archivo: no se carga entero en memoria. out=None → no se pudo reducir y vale el original.
                    out, res = compress_path(orig, level, target=target, strip_metadata=strip,
                                             password=password, progress=progress)
                except PasswordRequired:
                    return emit({"t": "error", "code": "password", "message": "Este PDF está protegido con contraseña."})
                except NotAPdf as e:
                    return emit({"t": "error", "code": "notpdf", "message": str(e)})
                except (PdfShrinkError, ValueError) as e:
                    return emit({"t": "error", "code": "error", "message": str(e)})
                except Exception:       # un fallo inesperado nunca debe tumbar el servidor
                    traceback.print_exc(file=sys.stderr)
                    return emit({"t": "error", "code": "internal",
                                 "message": "Algo salió mal al comprimir este PDF. Prueba con otro nivel o revisa que no esté dañado."})

                try:
                    entry = app.add(eid, name, orig, out, res.pages, password)
                except OSError as e:
                    _, kind, message = _write_problem(e)
                    return emit({"t": "error", "code": kind, "message": message})
                kept = True
                if not res.kept_original:           # la primera página queda lista para el comparador
                    for which in ("orig", "out"):
                        app.render(entry, which, 1, 1)
                emit({"t": "done", "id": entry.id, "name": entry.name, "pages": res.pages,
                      "unchanged": res.kept_original, "result": res.to_dict(),
                      "levelLabel": LEVELS[res.level].label if res.level else None})
            finally:
                app.work.release()
        finally:
            if not kept:                            # si algo falló, el PDF subido no se queda ocupando disco
                orig.unlink(missing_ok=True)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int]) -> None:
        super().__init__(address, Handler)
        self.app = App()
        self._last_prune = time.monotonic()

    def service_actions(self) -> None:
        """Depura archivos viejos aunque no lleguen peticiones nuevas."""
        super().service_actions()
        now = time.monotonic()
        if now - self._last_prune >= 60:
            self._last_prune = now
            self.app.prune()


def make_server(port: int = 8765, host: str = "127.0.0.1") -> Server:
    """Crea el servidor sin arrancarlo (port=0 elige un puerto libre; lo usan las pruebas)."""
    return Server((host, port))


def _window_icon() -> str | None:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2]))
    icon = base / "empaquetado" / "icon.ico"
    return str(icon) if icon.is_file() else None


def _open_desktop_window(webview_module, url: str) -> None:
    """Abre la interfaz en una ventana nativa (WebView2 en Windows)."""
    # WebView2 cancela todas las descargas por defecto. Sin esto, el botón «Descargar»
    # no hace nada dentro de la aplicación de escritorio.
    try:
        webview_module.settings["ALLOW_DOWNLOADS"] = True
    except Exception:
        pass
    webview_module.create_window(
        "PDF Shrink", url, width=1280, height=860, min_size=(900, 600),
        background_color="#F1F5F6", text_select=True,
    )
    options = {"private_mode": True}
    icon = _window_icon()
    if icon:
        options["icon"] = icon
    webview_module.start(**options)


def serve(port: int = 8765, open_browser: bool = True, desktop: bool = False) -> int:
    quiet_mupdf()
    webview_module = None
    if desktop:
        try:
            import webview as webview_module
        except ImportError:
            print("No se pudo abrir la ventana de escritorio: falta pywebview. Se abrirá en el navegador.",
                  file=sys.stderr)
            desktop, open_browser = False, True
    server = None
    for candidate in range(port, port + 20):        # si el puerto está ocupado, prueba el siguiente
        try:
            server = make_server(candidate)
            break
        except (OSError, OverflowError):
            continue
    if server is None:
        print(f"No se pudo abrir ningún puerto entre {port} y {port + 19}.", file=sys.stderr)
        return 1
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    # flush=True: si la salida va a un archivo o a otro programa, Python la guarda en un búfer y el aviso no se vería hasta cerrar
    if desktop:
        print(f"PDFShrink {__version__} · interfaz de escritorio en {url}", flush=True)
        print("Cierra la ventana de PDF Shrink para salir.", flush=True)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.3}, daemon=True)
        thread.start()
        failed = False
        try:
            _open_desktop_window(webview_module, url)
        except Exception as exc:  # WebView2 ausente, error gráfico, etc.
            failed = True
            print(f"No se pudo abrir la ventana de escritorio: {exc}", file=sys.stderr)
            if open_browser:
                print("Se abrirá en el navegador.", file=sys.stderr)
                webbrowser.open(url)
                try:
                    while thread.is_alive():
                        thread.join(timeout=0.5)
                except KeyboardInterrupt:
                    pass
        finally:
            server.shutdown()
            thread.join(timeout=5)
            server.server_close()
            server.app.close()
        return 1 if failed and not open_browser else 0

    print(f"PDFShrink {__version__} · interfaz web en {url}", flush=True)
    print("Déjala abierta mientras la uses. Para cerrarla, cierra esta ventana o pulsa Ctrl+C.", flush=True)
    if open_browser:
        threading.Timer(0.5, webbrowser.open, args=(url,)).start()
    try:
        server.serve_forever(poll_interval=0.3)
    except KeyboardInterrupt:
        print("\nCerrando…")
    finally:
        server.server_close()
        server.app.close()
    return 0
