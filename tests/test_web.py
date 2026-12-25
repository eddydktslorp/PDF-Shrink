"""Interfaz web local: un servidor real en un puerto libre, hablando HTTP de verdad."""
from __future__ import annotations

import http.client
import io
import json
import socket
import threading
import time
import zipfile
from collections import namedtuple

import pymupdf
import pytest

from pdfshrink import compress
from pdfshrink.web import server as srv
from pdfshrink.web.server import make_server


@pytest.fixture(scope="module")
def server():
    server = make_server(0)           # 0 = el sistema elige un puerto libre
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()
    server.app.close()


@pytest.fixture(scope="module")
def port(server):
    return server.server_address[1]


def _tmp_files(server) -> list[str]:
    return sorted(p.name for p in server.app.tmp.iterdir())


def _wait_until_tmp_is(server, expected: list[str], seconds: float = 5.0) -> list[str]:
    """El servidor limpia justo después de enviar la respuesta: se espera un instante a que termine."""
    end = time.time() + seconds
    while _tmp_files(server) != expected and time.time() < end:
        time.sleep(0.05)
    return _tmp_files(server)


@pytest.fixture(scope="module")
def squeezed(photo_bytes) -> bytes:
    """Un PDF ya comprimido: una segunda pasada no puede reducirlo más."""
    return compress(photo_bytes, "balanced")[0]


def call(port: int, method: str, path: str, body: bytes | None = None, headers: dict | None = None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=120)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, resp.read()
    finally:
        conn.close()


def compress_over_http(port: int, pdf: bytes, query: str = "name=informe.pdf&level=balanced",
                       headers: dict | None = None) -> list[dict]:
    status, _, raw = call(port, "POST", "/api/compress?" + query, pdf, headers)
    assert status == 200
    return [json.loads(line) for line in raw.decode("utf-8").splitlines() if line.strip()]


def test_page_is_served_with_a_strict_csp(port):
    status, headers, body = call(port, "GET", "/")
    assert status == 200 and b"PDFShrink" in body
    assert "default-src 'self'" in headers["content-security-policy"]


def test_config_lists_the_levels_and_there_is_no_upload_cap(port):
    status, _, body = call(port, "GET", "/api/config")
    cfg = json.loads(body)
    assert status == 200
    assert [lv["key"] for lv in cfg["levels"]] == ["lossless", "balanced", "strong", "extreme", "ultra"]
    assert cfg["default"] == "balanced"
    assert "maxUpload" not in cfg and not hasattr(srv, "MAX_UPLOAD")      # ya no hay tope de tamaño
    assert b"maxUpload" not in call(port, "GET", "/")[2]                   # ni la página lo espera


def test_space_endpoint_reports_the_free_disk(port):
    status, _, body = call(port, "GET", "/api/space")
    info = json.loads(body)
    assert status == 200 and info["free"] > 0 and info["margin"] > 0


def test_font_is_served_and_path_tricks_are_not(port):
    status, headers, body = call(port, "GET", "/fonts/atkinson-hyperlegible-next-latin-wght-normal.woff2")
    assert status == 200 and headers["content-type"] == "font/woff2" and len(body) > 1000
    assert call(port, "GET", "/fonts/..%2fserver.py")[0] == 404
    assert call(port, "GET", "/no-existe")[0] == 404


def test_other_websites_cannot_use_the_server(port):
    assert call(port, "GET", "/api/config", headers={"Host": "evil.example"})[0] == 403
    assert call(port, "GET", "/api/config", headers={"Origin": "http://evil.example"})[0] == 403


def test_desktop_window_uses_the_local_ui(monkeypatch):
    calls = {}

    class FakeWebView:
        settings = {}

        @staticmethod
        def create_window(*args, **kwargs):
            calls["window"] = (args, kwargs)

        @staticmethod
        def start(**kwargs):
            calls["start"] = kwargs

    monkeypatch.setattr(srv, "_window_icon", lambda: None)
    srv._open_desktop_window(FakeWebView, "http://127.0.0.1:8765/")
    assert calls["window"][0] == ("PDF Shrink", "http://127.0.0.1:8765/")
    assert calls["window"][1]["min_size"] == (900, 600)
    assert calls["start"]["private_mode"] is True
    assert "icon" not in calls["start"]
    assert FakeWebView.settings["ALLOW_DOWNLOADS"] is True


def test_full_flow_compress_download_preview_zip(port, photo_bytes):
    events = compress_over_http(port, photo_bytes)
    done = events[-1]
    assert done["t"] == "done" and done["pages"] == 2 and not done["unchanged"]
    assert any(e["t"] == "progress" for e in events)
    assert done["name"] == "informe_comprimido.pdf"
    assert done["result"]["final"] < done["result"]["original"] * 0.5
    eid = done["id"]

    status, headers, pdf = call(port, "GET", f"/api/download/{eid}")
    assert status == 200 and headers["content-type"] == "application/pdf"
    assert pdf.startswith(b"%PDF") and len(pdf) == done["result"]["final"]
    assert "informe_comprimido.pdf" in headers["content-disposition"]

    for which in ("orig", "out"):
        status, _, png = call(port, "GET", f"/api/preview/{eid}?which={which}&page=1")
        assert status == 200 and png.startswith(b"\x89PNG")

    status, _, raw = call(port, "GET", f"/api/zip?ids={eid}")
    assert status == 200
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        assert z.namelist() == ["informe_comprimido.pdf"]


def test_wrong_files_get_a_clear_error_event(port, encrypted_bytes, password):
    assert compress_over_http(port, b"esto no es un pdf")[-1]["code"] == "notpdf"
    assert compress_over_http(port, encrypted_bytes)[-1]["code"] == "password"
    ok = compress_over_http(port, encrypted_bytes, headers={"X-Pdf-Password": password})[-1]
    assert ok["t"] == "done"


def test_protected_pdf_keeps_its_password_and_still_previews(port, encrypted_bytes, password):
    done = compress_over_http(port, encrypted_bytes, headers={"X-Pdf-Password": password})[-1]
    assert done["t"] == "done" and not done["unchanged"]
    eid = done["id"]

    status, _, pdf = call(port, "GET", f"/api/download/{eid}")
    assert status == 200
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        assert doc.needs_pass                       # lo que se descarga sigue protegido

    for which in ("orig", "out"):                   # y las vistas previas funcionan con la contraseña recordada
        status, _, png = call(port, "GET", f"/api/preview/{eid}?which={which}&page=1")
        assert status == 200 and png.startswith(b"\x89PNG")


def test_bad_requests(port, photo_bytes):
    assert call(port, "POST", "/api/compress?target=abc", photo_bytes)[0] == 400      # tamaño máximo inválido
    assert call(port, "POST", "/api/compress", b"")[0] == 400                         # archivo vacío
    assert call(port, "GET", "/api/download/" + "0" * 16)[0] == 404                   # id que no existe
    assert call(port, "GET", "/api/zip?ids=")[0] == 404
    for absurd in ("0", "-3", "inf", "nan"):
        assert call(port, "POST", f"/api/compress?target={absurd}", photo_bytes)[0] == 400


# ───────────────────────────── sin límite de tamaño: la subida va a disco por trozos ─────────────────────────────

def test_a_big_target_weight_is_not_rejected(port, photo_bytes):
    """El peso máximo ya no tiene el viejo tope de 4096 MB: con un PDF que ya lo cumple, solo avisa de que no hace falta."""
    done = compress_over_http(port, photo_bytes, "name=x.pdf&target=5000")[-1]     # 5000 MB
    assert done["t"] == "done" and done["unchanged"] and done["result"]["target_met"] is True

def test_upload_is_streamed_to_disk_in_chunks(server, port, photo_bytes, monkeypatch):
    monkeypatch.setattr(srv, "CHUNK", 4096)                    # con trozos diminutos el PDF debe reconstruirse igual
    done = compress_over_http(port, photo_bytes)[-1]
    assert done["t"] == "done" and not done["unchanged"]
    assert server.app.get(done["id"]).orig.read_bytes() == photo_bytes
    status, headers, pdf = call(port, "GET", f"/api/download/{done['id']}")   # y la descarga también va por trozos
    assert status == 200 and int(headers["content-length"]) == len(pdf) < len(photo_bytes)


def test_a_pdf_that_cannot_shrink_is_served_from_the_uploaded_file(server, port, squeezed):
    done = compress_over_http(port, squeezed)[-1]
    assert done["t"] == "done" and done["unchanged"]
    entry = server.app.get(done["id"])
    assert entry.out == entry.orig                             # no se guardan dos copias
    assert call(port, "GET", f"/api/download/{done['id']}")[2] == squeezed


def test_low_disk_space_is_explained_before_anything_is_stored(server, port, photo_bytes, monkeypatch):
    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(srv.shutil, "disk_usage", lambda _path: usage(10**12, 10**12 - 1024, 1024))
    before = _tmp_files(server)
    status, _, raw = call(port, "POST", "/api/compress?name=x.pdf&level=balanced", photo_bytes)
    event = json.loads(raw)
    assert status == 507 and event["t"] == "error" and event["code"] == "nospace"
    assert "espacio" in event["message"] and "hacen falta" in event["message"]
    assert _tmp_files(server) == before


def test_a_failed_upload_leaves_no_files_behind(server, port, encrypted_bytes):
    before = _tmp_files(server)
    assert compress_over_http(port, b"esto no es un pdf" * 100)[-1]["code"] == "notpdf"
    assert compress_over_http(port, encrypted_bytes)[-1]["code"] == "password"     # sin contraseña
    assert _tmp_files(server) == before


def test_an_upload_that_is_cut_off_is_cleaned_up(server, port):
    before = _tmp_files(server)
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    conn.putrequest("POST", "/api/compress?name=a.pdf&level=balanced")
    conn.putheader("Content-Length", "100000")
    conn.endheaders()
    conn.send(b"%PDF-1.4 " + b"x" * 500)                       # llega solo una parte y se cierra el envío
    conn.sock.shutdown(socket.SHUT_WR)
    resp = conn.getresponse()
    event = json.loads(resp.read())
    conn.close()
    assert resp.status == 400 and event["code"] == "bad"
    assert _tmp_files(server) == before


def test_the_zip_is_built_on_disk_and_removed_afterwards(server, port, photo_bytes):
    ids = [compress_over_http(port, photo_bytes)[-1]["id"] for _ in range(2)]
    before = _tmp_files(server)
    status, _, body = call(port, "GET", "/api/zip?ids=" + ",".join(ids))
    assert status == 200 and zipfile.ZipFile(io.BytesIO(body)).testzip() is None
    assert _wait_until_tmp_is(server, before) == before
