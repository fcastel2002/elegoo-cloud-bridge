"""Settings and the Elegoo session, kept outside the plugin folder (reinstalling deletes that one)."""

import base64
import ctypes
import json
import os
import threading
from pathlib import Path


class _Blob(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("data", ctypes.POINTER(ctypes.c_char))]


def _dpapi(function_name: str, data: bytes) -> bytes:
    """CryptProtectData / CryptUnprotectData: only this Windows user can read the result."""
    crypt32, kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    buffer = ctypes.create_string_buffer(data, len(data))
    source = _Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
    result = _Blob()
    no_ui = 0x1
    if not getattr(crypt32, function_name)(ctypes.byref(source), None, None, None, None, no_ui, ctypes.byref(result)):
        raise OSError(f"{function_name} failed: {ctypes.GetLastError()}")
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        kernel32.LocalFree(ctypes.cast(result.data, ctypes.c_void_p))


DEFAULT_SETTINGS = {
    "serial": "",
    "bed_leveling": False,  # Same defaults as Elegoo's own print dialog.
    "timelapse": False,
    "plate": "A",
    "always_ask": False,
}


class Store:
    def __init__(self, folder: Path):
        self._folder = folder
        folder.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._settings = dict(DEFAULT_SETTINGS)
        self._settings.update(self._read_json("settings.json"))
        self._session = self._read_session()

    @property
    def folder(self) -> Path:
        return self._folder

    def _read_json(self, name: str) -> dict:
        try:
            value = json.loads((self._folder / name).read_text("utf-8"))
            return value if isinstance(value, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write(self, name: str, data: bytes) -> None:
        temporary = self._folder / (name + ".tmp")
        temporary.write_bytes(data)
        os.replace(temporary, self._folder / name)

    def _read_session(self) -> dict | None:
        try:
            protected = base64.b64decode((self._folder / "session.bin").read_bytes())
            return json.loads(_dpapi("CryptUnprotectData", protected))
        except (OSError, ValueError):
            return None

    @property
    def session(self) -> dict | None:
        return self._session

    def set_session(self, session: dict | None) -> None:
        with self._lock:
            self._session = session
            if session is None:
                (self._folder / "session.bin").unlink(missing_ok=True)
            else:
                protected = _dpapi("CryptProtectData", json.dumps(session).encode())
                self._write("session.bin", base64.b64encode(protected))

    def get(self, key: str):
        return self._settings[key]

    def update(self, **changes) -> None:
        with self._lock:
            for key, value in changes.items():
                if key not in DEFAULT_SETTINGS or type(value) is not type(DEFAULT_SETTINGS[key]):
                    raise ValueError(f"Unknown setting or wrong type: {key}")
                self._settings[key] = value
            self._write("settings.json", json.dumps(self._settings, indent=1).encode())

    def settings(self) -> dict:
        return dict(self._settings)
