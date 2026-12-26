"""Answers Elegoo's printer page as a CC2 in LAN mode would, with data from the cloud."""

import base64
import copy
import logging
import threading
import time

from .cloud import AGORA_APP_ID, CloudError
from .link import LinkError

log = logging.getLogger("elegoo_cloud_bridge")

UNAVAILABLE = 9999  # Not one of the printer's codes: the page shows its generic error for it.
OFFLINE, IDLE, PRINTING = -1, 1, 2

# The page waits this long for these commands, so the bridge has to wait nearly as long.
TIMEOUTS = {1021: 55, 1022: 55, 1023: 55, 1024: 280, 1025: 280, 2001: 280, 2002: 280, 1026: 45, 1027: 24}

EMPTY_STATUS = {
    "error_code": 0,
    "external_device": {"camera": True, "type": "0303", "u_disk": False},
    "extruder": {"filament_detect_enable": 0, "filament_detected": 0, "target": 0, "temperature": 0},
    "fans": {name: {"speed": 0} for name in ("aux_fan", "box_fan", "controller_fan", "fan", "heater_fan")},
    "gcode_move": {"extruder": 0, "speed": 0, "speed_mode": 1, "x": 0, "y": 0, "z": 0},
    "heater_bed": {"target": 0, "temperature": 0},
    "led": {"status": 0},
    "machine_status": {"exception_status": [], "progress": 0, "status": OFFLINE, "sub_status": 0,
                       "sub_status_reason_code": 0},
    "print_status": {"bed_mesh_detect": False, "current_layer": 0, "enable": False, "filament_detect": False,
                     "filename": "", "print_duration": 0, "print_task_id": "", "remaining_time_sec": 0, "state": "",
                     "total_duration": 0, "uuid": ""},
    "tool_head": {"homed_axes": ""},
    "ztemperature_sensor": {"measured_max_temperature": 0, "measured_min_temperature": 0, "temperature": 0},
}

# What the page asks by itself when it opens. Without a connection it gets these: an error would make it show
# "unknown error, contact Elegoo", next to the overlay that already says what is wrong. It asks again afterwards.
EMPTY_ANSWERS = {
    1044: {"error_code": 0, "offset": 0, "total": 0, "file_list": []},
    1061: {"error_code": 0, "mono_filament_info": {}},
    2005: {"error_code": 0, "canvas_info": {"active_canvas_id": 0, "active_tray_id": -1, "auto_refill": False,
                                            "canvas_list": []}},
}


def merge(status: dict, changes: dict) -> None:
    for section, value in changes.items():
        if isinstance(value, dict) and isinstance(status.get(section), dict):
            status[section].update(value)
        else:
            status[section] = value


class NoPrinter(CloudError):
    """The account has no printer."""


class Printer:
    def __init__(self, store, cloud, link):
        self._store = store
        self._cloud = cloud
        self._link = link
        self._lock = threading.Lock()  # Guards the cached values below.
        self._asking = threading.Lock()  # One status request at a time.
        self._status, self._status_at = None, 0.0
        self._attributes = None
        self.devices = []
        self.problem = None  # A key of texts.TEXTS, or None while everything works.
        self._shown_offline = False  # The page stops asking once it saw the printer offline.
        self.push = lambda result, method=6000: None  # Set to Broker.push_status.
        self.reload_pages = lambda: None  # Set to Broker.drop_pages.
        self._local = {1002: self._get_status, 1036: self._history, 1038: self._delete_history, 1042: self._video,
                       1044: self._files, 1045: self._thumbnail, 1046: self._file}

    # -- Which printer -------------------------------------------------------------------------------------

    @property
    def device(self) -> dict | None:
        chosen = self._store.get("serial")
        return next((d for d in self.devices if d["serial"] == chosen), self.devices[0] if self.devices else None)

    @property
    def serial(self) -> str:
        if not self.devices:
            self.agora()
        if not self.devices:
            raise NoPrinter("the account has no printer")
        return self.device["serial"]

    def agora(self) -> dict:
        answer = self._cloud.agora()
        self.devices = [{"serial": str(d.get("serialNo") or ""), "name": str(d.get("deviceName") or d.get("serialNo"))}
                        for d in answer.get("devices") or [] if d.get("serialNo")]
        return answer.get("agoraToken") or {}

    def channel_credentials(self) -> dict:
        """What Link needs to sign in to the command channel."""
        token = self.agora()
        return {"app_id": AGORA_APP_ID, "user": str(token["rtmUserId"]), "token": token["rtmToken"],
                "account": str(token.get("userId") or self._cloud.user_id), "serial": self.serial}

    def video_credentials(self) -> dict:
        token = self.agora()
        return {"rtcToken": token["rtcToken"], "userId": token["rtcUserId"],
                "rtcTokenExpireTime": int(time.time()) + int(token.get("rtcExpiresIn") or 0)}

    def forget(self) -> None:
        """Another account or printer: nothing cached applies any more."""
        with self._lock:
            self._status = self._attributes = self.problem = None
        self.devices = []

    # -- Requests from the page ----------------------------------------------------------------------------

    def handle(self, method: int, params: dict) -> dict:
        try:
            if method in self._local:
                return self._local[method](params)
            if method == 1001 and self._attributes:
                return self._attributes
            result = self._link.request(method, params, TIMEOUTS.get(method, 12))
            self.problem = None
            if method == 1001 and not result.get("error_code"):
                self._attributes = result
            elif method not in (1048, 1055, 1061, 1062, 2005):
                self._status_at = 0  # A command probably changed the status.
            return result
        except (LinkError, CloudError, OSError, KeyError) as error:
            self._failed(error)
            log.info("method %s: %s", method, error)
            if method == 1001 and self.devices:
                return {"error_code": 0, "hardware_version": "", "hostname": self.device["name"], "ip": "",
                        "machine_model": "Centauri Carbon 2", "protocol_version": "1.0.0", "sn": self.serial,
                        "software_version": {"mcu_version": "", "ota_version": "", "soc_version": ""}}
            if method in EMPTY_ANSWERS:
                self._shown_offline = True
                return EMPTY_ANSWERS[method]
            return {"error_code": UNAVAILABLE}

    def _failed(self, error: Exception) -> None:
        if isinstance(error, LinkError):
            if error.reason != "answer_too_long":
                self.problem = error.reason
        elif isinstance(error, NoPrinter):
            self.problem = "no_printer"
        else:
            self.problem = "no_cloud"

    # -- Status --------------------------------------------------------------------------------------------

    def status(self, max_age: float = 4) -> dict:
        """The printer's full status. Raises LinkError when it cannot be asked.

        Whoever asks, the open pages are told what changed.
        """
        with self._asking:
            with self._lock:
                if self._status and time.monotonic() - self._status_at < max_age:
                    return copy.deepcopy(self._status)
            result = self._link.request(1002)
            if result.get("error_code"):
                raise LinkError("no_answer", f"status error {result['error_code']}")
            with self._lock:
                before = self._status
                self._status, self._status_at, self.problem = copy.deepcopy(result), time.monotonic(), None
        if before is not None:
            changes = {key: value for key, value in result.items() if key != "error_code" and before.get(key) != value}
            if changes:
                self.push(changes)
        return result

    def _get_status(self, params: dict) -> dict:
        try:
            return self.status()
        except (LinkError, CloudError, OSError, KeyError) as error:
            self._failed(error)
            return self._offline_status()

    def _offline_status(self) -> dict:
        self._shown_offline = True
        status = copy.deepcopy(EMPTY_STATUS)
        try:
            merge(status, self._cloud.last_status(self.serial))
        except (CloudError, OSError) as error:
            log.info("no last known status: %s", error)
        # Old temperatures and an old "printing" would look current.
        merge(status, {key: copy.deepcopy(EMPTY_STATUS[key]) for key in ("machine_status", "extruder", "heater_bed",
                                                                        "print_status", "external_device")})
        return status

    def on_report(self, message: dict) -> None:
        """A status change the printer sent by itself (methods 6000 and 6008)."""
        result = message.get("result")
        if not isinstance(result, dict):
            return
        if message["method"] == 6000:
            with self._lock:
                if self._status:
                    merge(self._status, copy.deepcopy(result))
        self.push(result, message["method"])

    def poll(self) -> None:
        """Ask for the status, which passes on what changed, and notice when the printer goes or comes back."""
        try:
            self.status(max_age=0)
        except (LinkError, CloudError, OSError, KeyError) as error:
            self._failed(error)
            if self.problem == "printer_offline" and not self._shown_offline:
                self._shown_offline = True
                self.push({"machine_status": EMPTY_STATUS["machine_status"]})
            raise
        if self._shown_offline:
            self._shown_offline = False
            self.reload_pages()

    # -- Files, history, video -----------------------------------------------------------------------------

    def _files(self, params: dict) -> dict:
        if params.get("storage_media", "local") != "local":
            return self._link.request(1044, params, 28)  # The cloud does not know what is on a USB drive.
        size = max(1, min(int(params.get("limit") or 20), 100))
        offset = max(0, int(params.get("offset") or 0))
        total, files = self._cloud.files(self.serial, offset // size + 1, size)
        return {"error_code": 0, "offset": offset, "total": total, "file_list": files}

    def _file(self, params: dict) -> dict:
        if params.get("storage_media", "local") != "local":
            return self._link.request(1046, params)
        found = self._cloud.file(self.serial, params.get("filename") or "")
        return {"error_code": 0, **found} if found else self._link.request(1046, params)

    def _thumbnail(self, params: dict) -> dict:
        if params.get("storage_media", "local") != "local":
            return self._link.request(1045, params)
        try:  # From the printer it would not fit in a message of the command channel.
            picture = self._cloud.thumbnail(self.serial, params.get("file_name") or "")
        except (CloudError, OSError) as error:  # Not worth an error message on the page.
            log.info("no thumbnail: %s", error)
            picture = b""
        return {"error_code": 0, "thumbnail": base64.b64encode(picture).decode()}

    def _history(self, params: dict) -> dict:
        total, tasks = self._cloud.history(self.serial, 1, 100)
        return {"error_code": 0, "total": total, "history_task_list": tasks}

    def _delete_history(self, params: dict) -> dict:
        self._cloud.delete_history(self.serial, params.get("list") or [])
        return {"error_code": 0}

    @staticmethod
    def _video(params: dict) -> dict:
        return {"error_code": 0, "url": ""}  # The page's own cloud viewer shows the camera.
