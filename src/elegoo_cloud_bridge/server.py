"""The local web server: Elegoo's pages, the printer they expect, and an OctoPrint host for OrcaSlicer's uploads.

It only listens on this computer. Web sites open in the user's browser can still send requests to it, so every
request must name this server as its host, and one sent by a page must come from a page of this server.
"""

import json
import logging
import re
import socket
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from . import pages
from .cloud import CloudError
from .jobs import JobError
from .link import LinkError
from .texts import language_of, say
from .websocket import WebSocket, accept_key

log = logging.getLogger("elegoo_cloud_bridge")

WEB = Path(__file__).parent / "web"
STATIC = {"ipc.js": "text/javascript", "overlay.js": "text/javascript", "transport.js": "text/javascript",
          "agora-rtm.js": "text/javascript", "transport.html": "text/html"}
CHUNK = 256 * 1024
MAX_JSON = 1024 * 1024


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False  # On Windows it would let another program take the port over.

    def __init__(self, app, port: int):
        self.app = app
        super().__init__(("127.0.0.1", port), Handler)
        names = [f"{name}:{self.server_port}" for name in ("127.0.0.1", "localhost")]
        self.hosts = set(names)
        self.origins = {"http://" + name for name in names}

    def server_bind(self):
        # HTTPServer's version looks up the computer's full name, which OrcaSlicer would ask permission for.
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        self.socket.bind(self.server_address)
        self.server_address = self.socket.getsockname()
        self.server_name, self.server_port = self.server_address[:2]

    def handle_error(self, request, client_address):
        log.debug("connection dropped", exc_info=True)


def read_form(stream, length: int, boundary: bytes, open_file) -> tuple[dict, str]:
    """Read a multipart form without keeping its file in memory. Returns (fields, name of the file)."""
    mark = b"\r\n--" + boundary
    buffer, left = b"\r\n", length

    def copy_until(end: bytes, sink) -> None:
        nonlocal buffer, left
        while (found := buffer.find(end)) < 0:
            keep = len(end) - 1
            if len(buffer) > keep:
                sink(buffer[:-keep])
                buffer = buffer[-keep:]
            data = stream.read(min(left, CHUNK))
            if not data:
                raise ConnectionError("the upload was interrupted")
            left -= len(data)
            buffer += data
        sink(buffer[:found])
        buffer = buffer[found + len(end):]

    def text_until(end: bytes) -> str:
        parts = []
        copy_until(end, parts.append)
        return b"".join(parts).decode("utf-8", "replace")

    fields, file_name = {}, ""
    text_until(mark)
    while text_until(b"\n").strip() != "--":
        headers = text_until(b"\r\n\r\n")
        name = re.search(r'\bname="([^"]*)"', headers)
        file = re.search(r'\bfilename="((?:[^"\\]|\\.)*)"', headers)
        if file:
            file_name = re.sub(r"\\(.)", r"\1", file[1]).replace("%22", '"')
            with open_file() as target:
                copy_until(mark, target.write)
        else:
            value = text_until(mark)
            if name:
                fields[name[1]] = value
        if not buffer and not left:
            break
    return fields, file_name


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version, sys_version = "ElegooCloudBridge", ""
    server: Server

    def log_message(self, format, *args):
        pass

    # -- Entry points --------------------------------------------------------------------------------------

    def _serve(self, routes: dict) -> None:
        self.app = self.server.app
        url = urlsplit(self.path)
        self.route, self.query = url.path, parse_qs(url.query, keep_blank_values=True)
        self.language = language_of(self.headers.get("User-Agent", ""), self.headers.get("Accept-Language", ""))
        origin = self.headers.get("Origin")
        if self.headers.get("Host") not in self.server.hosts or (origin and origin not in self.server.origins):
            self.close_connection = True
            # Closing with unread data would cut the answer off too.
            self.rfile.read(min(int(self.headers.get("Content-Length") or 0), MAX_JSON))
            self._text(HTTPStatus.FORBIDDEN, "Forbidden")
            return
        try:
            action = routes.get(self.route)
            if action is None:
                action = next((a for prefix, a in routes.items() if prefix.endswith("/*") and
                               self.route.startswith(prefix[:-1])), None)
            if action is None:
                self.close_connection = True
                self._text(HTTPStatus.NOT_FOUND, "Not found")
            else:
                action(self)
        except JobError as error:
            self._text(HTTPStatus.CONFLICT, say(self.language, error.reason, **error.values))
        except LinkError as error:
            self._text(HTTPStatus.BAD_GATEWAY, say(self.language, error.reason))
        except (CloudError, KeyError) as error:
            self._text(HTTPStatus.BAD_GATEWAY, say(self.language, "cloud_failed", detail=str(error)))
        except ValueError as error:
            self.close_connection = True
            self._text(HTTPStatus.BAD_REQUEST, str(error))
        except ConnectionError:
            self.close_connection = True

    def do_GET(self):
        self._serve(self.GET_ROUTES)

    def do_POST(self):
        self._serve(self.POST_ROUTES)

    def do_PUT(self):
        self._serve({"/upload": Handler.upload_chunk})

    # -- Answers -------------------------------------------------------------------------------------------

    def _answer(self, status: int, kind: str, body: bytes, cache: str = "no-store", **headers) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _text(self, status: int, message: str) -> None:
        self._answer(status, "text/plain; charset=utf-8", message.encode("utf-8"))

    def _json(self, value, status: int = 200) -> None:
        self._answer(status, "application/json", json.dumps(value).encode())

    def _message_page(self, status: int, key: str) -> None:
        body = (f'<!doctype html><meta charset="utf-8"><title>Elegoo</title><style>body{{margin:0;height:100vh;display:grid;'
                f'place-items:center;background:#1b1c1f;color:#e6e6e6;font:16px/1.5 system-ui}}p{{max-width:32em;'
                f'padding:2em;text-align:center}}</style><p>{say(self.language, key)}</p>')
        self._answer(status, "text/html; charset=utf-8", body.encode("utf-8"))

    def _body(self) -> dict:
        size = int(self.headers.get("Content-Length") or 0)
        if size > MAX_JSON:
            raise ValueError("too long")
        value = json.loads(self.rfile.read(size) or b"{}")
        if not isinstance(value, dict):
            raise ValueError("an object was expected")
        return value

    # -- Pages ---------------------------------------------------------------------------------------------

    def printer_page(self):
        if not self.app.cloud.signed_in:
            self._answer(HTTPStatus.FOUND, "text/plain", b"", Location=pages.SIGN_IN_PATH)
            return
        try:
            html = self.app.printer_page()
        except (pages.PageChanged, OSError) as error:
            log.error("cannot show the printer page: %s", error)
            self._message_page(HTTPStatus.INTERNAL_SERVER_ERROR, "page_changed")
            return
        html = pages.with_scripts(html, {"serial": self.app.known_serial()}, "/bridge/ipc.js", "/bridge/overlay.js")
        self._answer(200, "text/html; charset=utf-8", html.encode("utf-8"))

    def sign_in_page(self):
        try:
            status, kind, body = self.app.sign_in_page.get(self.path)
        except OSError as error:
            log.warning("Elegoo's sign-in page: %s", error)
            self._message_page(HTTPStatus.BAD_GATEWAY, "sign_in_down")
            return
        self._answer(status, kind, body, "max-age=86400" if self.route.startswith("/assets/") else "no-store")

    def static(self):
        name = self.route.removeprefix("/bridge/")
        if name not in STATIC:
            self._text(HTTPStatus.NOT_FOUND, "Not found")
            return
        self._answer(200, STATIC[name] + "; charset=utf-8", (WEB / name).read_bytes())

    def no_download(self):
        self._message_page(HTTPStatus.NOT_IMPLEMENTED, "no_download")

    # -- What the plugin's scripts use ---------------------------------------------------------------------

    def state(self):
        self._json(self.app.state(self.language, "visible" in self.query))

    def video(self):
        self._json(self.app.printer.video_credentials())

    def sign_in(self):
        self.app.sign_in(self._body())
        self._json({})

    def sign_out(self):
        self._body()
        self.app.sign_out()
        self._json({})

    def settings(self):
        self.app.change_settings(self._body())
        self._json({})

    def reconnect(self):
        self._body()
        self.app.link.ensure_connected(take_over=True)
        self.app.poll_now.set()
        self._json({})

    def cancel_job(self):
        self._body()
        self.app.sender.cancel()
        self._json({})

    def answer_job(self):
        self.app.sender.answer(self._body().get("trays") or [])
        self._json({})

    def _websocket(self, serve, protocol: str = ""):
        key = self.headers.get("Sec-WebSocket-Key")
        if self.headers.get("Origin") not in self.server.origins or not key:
            self.close_connection = True
            self._text(HTTPStatus.BAD_REQUEST, "WebSocket expected")
            return
        self.send_response(HTTPStatus.SWITCHING_PROTOCOLS)
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", accept_key(key))
        if protocol:
            self.send_header("Sec-WebSocket-Protocol", protocol)
        self.end_headers()
        self.close_connection = True
        serve(WebSocket(self.rfile, self.connection))

    def transport_socket(self):
        self._websocket(self.app.link.serve_page)

    def mqtt_socket(self):
        self._websocket(self.app.broker.serve_page, "mqtt")

    # -- Uploads -------------------------------------------------------------------------------------------

    def octoprint_version(self):
        self._json({"api": "0.1", "server": "1.0.0", "text": "OctoPrint (Elegoo Cloud Bridge)"})

    def octoprint_upload(self):
        """OrcaSlicer's "Upload" and "Upload and Print"."""
        boundary = re.search(r'boundary="?([^";]+)"?', self.headers.get("Content-Type", ""))
        if not boundary:
            raise ValueError("a form was expected")
        path = self.app.new_file()
        try:
            fields, name = read_form(self.rfile, int(self.headers.get("Content-Length") or 0), boundary[1].encode(),
                                     lambda: path.open("wb"))
            name = re.split(r"[\\/]", name)[-1]
            job = self.app.sender.start(path, name, fields.get("print") == "true")
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        self.app.poll_now.set()
        self._json({"done": True, "files": {"local": {"name": job.name, "origin": "local", "path": job.name}}},
                   HTTPStatus.CREATED)

    def upload_chunk(self):
        """The upload button of the printer page: one request per MiB, and the last one waits for the printer."""
        size = int(self.headers.get("Content-Length") or 0)
        data = self.rfile.read(size)
        part = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", self.headers.get("Content-Range", ""))
        if not part or len(data) != size:
            raise ValueError("a part of a file was expected")
        name = re.split(r"[\\/]", unquote(self.headers.get("X-File-Name", "")))[-1]
        self._json(self.app.page_upload(name, self.headers.get("X-File-MD5", ""), int(part[1]), int(part[3]), data))

    GET_ROUTES = {
        "/": printer_page, "/index": printer_page, "/index.html": printer_page,
        "/account/*": sign_in_page, "/assets/*": sign_in_page, "/icons/*": sign_in_page,
        "/bridge/state": state, "/bridge/video": video, "/bridge/transport": transport_socket, "/bridge/*": static,
        "/mqtt": mqtt_socket, "/api/version": octoprint_version,
        "/download": no_download, "/download/*": no_download,
    }
    POST_ROUTES = {
        "/bridge/sign-in": sign_in, "/bridge/sign-out": sign_out, "/bridge/settings": settings,
        "/bridge/reconnect": reconnect, "/bridge/job/cancel": cancel_job, "/bridge/job/answer": answer_job,
        "/api/files/local": octoprint_upload,
    }
