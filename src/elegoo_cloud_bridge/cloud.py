"""Elegoo's cloud HTTP API: account, files, history and the storage uploads go through.

Facts come from Elegoo's Apache-2.0 SDK (github.com/elegooofficial/elegoo-link, src/cloud/services).
"""

import http.client
import json
import logging
import socket
import ssl
import threading
from pathlib import Path
from urllib.parse import quote, urlencode, urlsplit

log = logging.getLogger("elegoo_cloud_bridge")

API_HOST = "matrix.elegoo.com"
ACCOUNT = "/api/v1/account-center-server/account-auth"
DEVICES = "/api/v1/device-management-server"
AGORA_APP_ID = "d035320941e34cd5bc4ec106eff05580"  # Public: it is a constant in Elegoo's SDK.
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
MAX_THUMBNAIL = 4 * 1024 * 1024
SESSION_ENDED = {401, 30010, 30012}


class CloudError(Exception):
    def __init__(self, message: str, code: int = -1):
        super().__init__(message)
        self.code = code


class NotSignedIn(CloudError):
    """There is no session, or Elegoo no longer accepts it."""


def _connect_by_name(address, timeout=None, source_address=None):
    """Connect with the host name instead of a resolved IP.

    OrcaSlicer checks the address a plugin passes to connect() against the hosts the user allowed. With the
    usual create_connection() that is an IP, which matches none of them.
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.settimeout(timeout)
        sock.connect(address)
        return sock
    except BaseException:
        sock.close()
        raise


_tls = None
_tls_lock = threading.Lock()


def open_https(host: str, port: int = 443, timeout: float = 20) -> http.client.HTTPSConnection:
    global _tls
    with _tls_lock:
        if _tls is None:
            _tls = ssl.create_default_context()
    connection = http.client.HTTPSConnection(host, port, timeout=timeout, context=_tls)
    connection._create_connection = _connect_by_name
    return connection


def _seconds(when) -> int:
    """The cloud dates files in milliseconds; the printer, and so its page, uses seconds."""
    when = int(when or 0)
    return when // 1000 if when > 100_000_000_000 else when


class Cloud:
    def __init__(self, store, connect=open_https):
        self._store = store
        self._connect = connect
        self._refresh_lock = threading.Lock()

    # -- Account -------------------------------------------------------------------------------------------

    @property
    def signed_in(self) -> bool:
        return bool(self._store.session)

    @property
    def user_id(self) -> str:
        session = self._store.session
        if not session:
            raise NotSignedIn("not signed in")
        return session["user_id"]

    def sign_in(self, info: dict) -> None:
        """Keep the session Elegoo's own sign-in page reported."""
        token, refresh, user = info.get("accessToken"), info.get("refreshToken"), info.get("userId")
        if not token or not user:
            raise CloudError("Elegoo's page reported no session")
        self._store.set_session({
            "access_token": str(token),
            "refresh_token": str(refresh or ""),
            "user_id": str(user),
            "name": str(info.get("nickname") or info.get("email") or ""),
        })

    def sign_out(self) -> None:
        try:
            self._call("POST", ACCOUNT + "/logout", {})
        except (CloudError, OSError) as error:
            log.info("sign-out was not confirmed by Elegoo: %s", error)
        self._store.set_session(None)

    def _refresh(self, stale_token: str) -> None:
        with self._refresh_lock:
            session = self._store.session
            if not session:
                raise NotSignedIn("not signed in")
            if session["access_token"] != stale_token:
                return  # Another thread already renewed it.
            if session["refresh_token"]:
                try:
                    data = self._request("POST", ACCOUNT + "/token/refresh",
                                         {"refreshToken": session["refresh_token"], "clientId": "Slicer"}, stale_token)
                    if data and data.get("accessToken"):
                        self._store.set_session({
                            **session,
                            "access_token": data["accessToken"],
                            "refresh_token": data.get("refreshToken") or session["refresh_token"],
                        })
                        return
                except CloudError as error:
                    if error.code not in SESSION_ENDED:
                        raise
            self._store.set_session(None)
            raise NotSignedIn("the Elegoo session expired")

    # -- Plumbing ------------------------------------------------------------------------------------------

    def _request(self, method: str, path: str, body, token: str | None):
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        payload = None
        if body is not None:
            payload = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        connection = self._connect(API_HOST)
        try:
            connection.request(method, path, payload, headers)
            response = connection.getresponse()
            raw = response.read()
        except http.client.HTTPException as error:
            raise CloudError(f"Elegoo's cloud sent an invalid answer: {error}") from error
        finally:
            connection.close()
        try:
            answer = json.loads(raw)
            code = int(answer.get("code", -1))
        except (ValueError, TypeError, AttributeError):
            raise CloudError(f"Elegoo's cloud answered HTTP {response.status}", response.status) from None
        if code != 0:
            raise CloudError(str(answer.get("msg") or answer.get("message") or f"error {code}"), code)
        return answer.get("data")

    def _call(self, method: str, path: str, body=None):
        for attempt in (1, 2):
            session = self._store.session
            if not session:
                raise NotSignedIn("not signed in")
            token = session["access_token"]
            try:
                return self._request(method, path, body, token)
            except CloudError as error:
                if error.code not in SESSION_ENDED or attempt == 2:
                    raise
                self._refresh(token)

    def _get(self, path: str, **query):
        return self._call("GET", DEVICES + path + ("?" + urlencode(query, quote_via=quote) if query else ""))

    # -- Printers ------------------------------------------------------------------------------------------

    def agora(self) -> dict:
        """Credentials for the command and video channels, and the printers bound to the account."""
        return self._get("/device/list/agora-token", source="slicer") or {}

    def last_status(self, serial: str) -> dict:
        """The last status the printer reported to the cloud, in the shape method 1002 uses."""
        text_fields = {("external_device", "type"), ("print_status", "uuid"), ("print_status", "filename"),
                       ("print_status", "state"), ("tool_head", "homed_axes")}
        status = {}
        for section, fields in (self._get("/device/report-data/list", deviceCode=serial) or {}).items():
            if not isinstance(fields, list):
                continue
            values = status[section] = {}
            for field in fields:
                name, value = field.get("reportLinkKey"), field.get("reportValue", "")
                if name and (section, name) not in text_fields:
                    try:
                        value = json.loads(value)
                    except (ValueError, TypeError):
                        pass
                if name:
                    values[name] = value
        return status

    # -- Files and history ---------------------------------------------------------------------------------

    @staticmethod
    def _file(item: dict) -> dict:
        try:
            colors = json.loads(item.get("colorMap") or "[]")
        except (ValueError, TypeError):
            colors = []
        return {
            "filename": item.get("filename") or "",
            "type": "file",
            "print_time": item.get("printTime") or 0,
            "layer": item.get("layer") or 0,
            "size": item.get("size") or 0,
            "create_time": _seconds(item.get("createTime")),
            "total_filament_used": item.get("totalFilamentUsed") or 0,
            "total_print_times": item.get("totalPrintTimes") or 0,
            "last_print_time": _seconds(item.get("lastPrintTime")),
            "color_map": [{"t": c.get("t", -1), "color": c.get("color", ""), "name": c.get("type") or c.get("name", "")}
                          for c in colors if isinstance(c, dict)],
        }

    def files(self, serial: str, page: int, size: int) -> tuple[int, list[dict]]:
        data = self._get("/local-file/page", serialNo=serial, pageNo=page, pageSize=size) or {}
        return int(data.get("total") or 0), [self._file(item) for item in data.get("list") or []]

    def file(self, serial: str, filename: str) -> dict | None:
        """Details of one file on the printer."""
        data = self._get("/local-file/filename", serialNo=serial, filename=filename)
        if not data or not data.get("filename"):
            return None
        return self._file(data)

    def thumbnail(self, serial: str, filename: str) -> bytes:
        """The picture of a file on the printer, or nothing if the cloud has none."""
        name = (self._get("/local-file/filename", serialNo=serial, filename=filename) or {}).get("thumbnail")
        if not name:
            return b""
        found = self._get("/oss/generate-pre-access-url", bucketAlias="iot-private", objectName=name) or {}
        source = urlsplit(found.get("accessUrl") or "")
        if source.scheme != "https":
            raise CloudError("Elegoo's cloud gave no address for the thumbnail")
        connection = self._connect(source.hostname, source.port or 443)
        try:
            connection.request("GET", source.path + ("?" + source.query if source.query else ""))
            response = connection.getresponse()
            picture = response.read(MAX_THUMBNAIL + 1)
        except http.client.HTTPException as error:
            raise CloudError(f"the thumbnail was interrupted: {error}") from error
        finally:
            connection.close()
        if response.status != 200 or len(picture) > MAX_THUMBNAIL:
            raise CloudError(f"the storage answered HTTP {response.status} with {len(picture)} bytes", response.status)
        return picture

    def history(self, serial: str, page: int, size: int) -> tuple[int, list[dict]]:
        data = self._get("/device/event-data/page", deviceCode=serial, pageNo=page, pageSize=size,
                         eventKey="history_task", sort="create_time,desc") or {}
        tasks = []
        for item in data.get("list") or []:
            try:
                event = json.loads(item.get("eventValue") or "{}")
            except (ValueError, TypeError):
                event = {}
            tasks.append({
                "task_id": str(item.get("id") or ""),
                "task_name": event.get("task_name") or "",
                "begin_time": event.get("begin_time") or 0,
                "end_time": event.get("end_time") or 0,
                "task_status": event.get("task_status") or 0,
                "time_lapse_video_status": 0,  # The cloud has no time-lapse videos.
                "time_lapse_video_url": "",
                "time_lapse_video_size": 0,
                "time_lapse_video_duration": 0,
            })
        return int(data.get("total") or 0), tasks

    def delete_history(self, serial: str, ids: list[str]) -> None:
        query = "ids=" + ",".join(quote(str(i), safe="") for i in ids) + "&deviceCode=" + quote(serial, safe="")
        self._call("DELETE", DEVICES + "/device-data/event-data?" + query)

    # -- Upload --------------------------------------------------------------------------------------------

    def upload_slot(self, filename: str, md5_base64: str) -> tuple[str, str]:
        """(where to PUT the file, the signed address the printer downloads it from)"""
        data = self._get("/oss/biz-entrypoint", filename=filename, bucketAlias="iot-private", module="gcode",
                         fileMd5=md5_base64) or {}
        if not data.get("entrypoint") or not data.get("accessUrl"):
            raise CloudError("Elegoo's cloud gave no place to upload the file to")
        return data["entrypoint"], data["accessUrl"]

    def upload(self, entrypoint: str, path: Path, md5_base64: str, progress, cancelled) -> None:
        target = urlsplit(entrypoint)
        if target.scheme != "https":
            raise CloudError("Elegoo's cloud asked for an unencrypted upload")
        size = path.stat().st_size
        connection = self._connect(target.hostname, target.port or 443, 60)
        try:
            connection.putrequest("PUT", target.path + ("?" + target.query if target.query else ""))
            connection.putheader("Content-Type", "application/octet-stream")
            connection.putheader("Content-MD5", md5_base64)
            connection.putheader("Content-Length", str(size))
            connection.endheaders()
            sent = 0
            with path.open("rb") as source:
                while chunk := source.read(256 * 1024):
                    if cancelled():
                        return
                    connection.send(chunk)
                    sent += len(chunk)
                    progress(sent / size)
            response = connection.getresponse()
            body = response.read(500)
            if not 200 <= response.status < 300:
                log.warning("storage refused the upload: HTTP %s %r", response.status, body)
                raise CloudError(f"the storage answered HTTP {response.status}", response.status)
        except http.client.HTTPException as error:
            raise CloudError(f"the upload was interrupted: {error}") from error
        finally:
            connection.close()
