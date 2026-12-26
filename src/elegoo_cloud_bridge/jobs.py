"""Send a sliced file to the printer through the cloud and, if asked, print it."""

import base64
import hashlib
import logging
import threading
import time
from pathlib import Path

from .cloud import CloudError
from .link import LinkError
from .printer import IDLE

log = logging.getLogger("elegoo_cloud_bridge")

MAX_SIZE = 500 * 1024 * 1024  # The printer's whole internal storage is about this big.
DOWNLOAD_DONE, DOWNLOAD_CANCELLED, DOWNLOAD_FAILED = 1, 2, 3
PRINTER_BUSY, NOTHING_TO_CANCEL = 1009, 9005


class JobError(Exception):
    """`reason` is a key of texts.TEXTS; `values` fill its placeholders."""

    def __init__(self, reason: str, **values):
        super().__init__(reason, values)
        self.reason, self.values = reason, values


def _rgb(color: str) -> tuple[int, int, int] | None:
    digits = str(color or "").lower().removeprefix("0x").lstrip("#")
    try:
        return (int(digits[0:2], 16), int(digits[2:4], 16), int(digits[4:6], 16)) if len(digits) >= 6 else None
    except ValueError:
        return None


def color_distance(a: str, b: str) -> float:
    """Roughly how different two colours look: 0 is equal, black to white is about 765."""
    first, second = _rgb(a), _rgb(b)
    if first is None or second is None:
        return 765.0
    mean = (first[0] + second[0]) / 2
    red, green, blue = (x - y for x, y in zip(first, second))
    return ((2 + mean / 256) * red**2 + 4 * green**2 + (2 + (255 - mean) / 256) * blue**2) ** 0.5


def filled_trays(canvas: dict) -> list[dict]:
    trays = []
    for unit in canvas.get("canvas_list") or []:
        if unit.get("connected"):
            trays += [{"canvas_id": unit.get("canvas_id", 0), "tray_id": tray.get("tray_id", 0),
                       "type": str(tray.get("filament_type") or ""), "name": str(tray.get("filament_name") or ""),
                       "color": str(tray.get("filament_color") or "")}
                      for tray in unit.get("tray_list") or [] if tray.get("status")]
    return trays


def match_trays(tools: list[dict], trays: list[dict]) -> tuple[list[int | None], bool]:
    """The best tray (its index) for each tool, and whether that needs no question.

    It needs none when every tool has a tray of its own with the same material and nearly the same colour.
    """
    chosen, sure = [], True
    for tool in tools:
        same = [i for i, tray in enumerate(trays) if tray["type"].strip().upper() == tool["name"].strip().upper()]
        best = min(same, key=lambda i: color_distance(trays[i]["color"], tool["color"]), default=None)
        if best is None or best in chosen or color_distance(trays[best]["color"], tool["color"]) > 100:
            sure = False
        chosen.append(best)
    return chosen, sure


class Job:
    def __init__(self, path: Path, name: str, then_print: bool):
        self.id = time.time_ns() // 1_000_000
        self.path, self.name, self.then_print = path, name, then_print
        self.stage = "preparing"  # preparing, uploading, sending, choosing, starting; then done, failed, cancelled
        self.progress = 0.0
        self.error = None
        self.tools, self.trays, self.choice, self.answer = [], [], [], None
        self.cancelled = threading.Event()
        self.finished = threading.Event()
        self.ended_at = 0.0


class Sender:
    def __init__(self, store, cloud, link, printer, allow_host=lambda host: None, notify=lambda job: None):
        """allow_host(host) asks the user, through OrcaSlicer, to let the plugin reach a new host."""
        self._store, self._cloud, self._link, self._printer = store, cloud, link, printer
        self._allow_host, self._notify = allow_host, notify
        self._changed = threading.Condition()
        self._download = {}
        self.job = None

    @property
    def busy(self) -> bool:
        return self.job is not None and not self.job.finished.is_set()

    def check(self, name: str) -> None:
        """Refuse early, while OrcaSlicer can still show the reason in its upload window."""
        if not self._cloud.signed_in:
            raise JobError("sign_in_first")
        if not name.lower().endswith(".gcode"):
            raise JobError("only_gcode")
        if self.busy:
            raise JobError("already_sending", name=self.job.name)

    def start(self, path: Path, name: str, then_print: bool) -> Job:
        with self._changed:
            self.check(name)
            if path.stat().st_size > MAX_SIZE:
                raise JobError("file_too_big")
            job = self.job = Job(path, name, then_print)
        threading.Thread(target=self._run, args=(job,), name="elegoo-send", daemon=True).start()
        return job

    def cancel(self) -> None:
        with self._changed:
            if self.busy:
                self.job.cancelled.set()
                self._changed.notify_all()

    def answer(self, trays: list[int]) -> None:
        """The slots the user picked for the tools of the waiting job."""
        with self._changed:
            job = self.job
            if job is None or job.stage != "choosing":
                raise JobError("nothing_to_choose")
            if len(trays) != len(job.tools) or not all(type(i) is int and 0 <= i < len(job.trays) for i in trays):
                raise JobError("choose_all")
            job.answer = trays
            self._changed.notify_all()

    def on_report(self, message: dict) -> None:
        """Method 6006: how far the printer is with downloading the file."""
        with self._changed:
            result = message.get("result") or message.get("params") or {}
            self._download = {**result, "count": self._download.get("count", 0) + 1}
            self._changed.notify_all()

    # -- The work, on its own thread -----------------------------------------------------------------------

    def _run(self, job: Job) -> None:
        try:
            self._send(job)
            if job.then_print:
                self._print(job)
            job.stage = "done"
        except JobError as error:
            job.error = error
        except LinkError as error:
            job.error = JobError(error.reason)
        except PermissionError as error:
            log.warning("OrcaSlicer blocked the upload: %s", error)
            job.error = JobError("not_allowed")
        except (CloudError, OSError, KeyError) as error:
            log.warning("sending failed: %r", error)
            job.error = JobError("cloud_failed", detail=str(error))
        except Exception as error:
            log.exception("sending failed")
            job.error = JobError("cloud_failed", detail=str(error))
        finally:
            if job.stage != "done":
                job.stage = "cancelled" if job.cancelled.is_set() else "failed"
            log.info("%s: %s %s", job.name, job.stage, job.error or "")
            job.ended_at = time.time()
            job.path.unlink(missing_ok=True)
            job.finished.set()
            self._notify(job)

    @staticmethod
    def _stop_if_cancelled(job: Job) -> None:
        if job.cancelled.is_set():
            raise JobError("cancelled")

    def _send(self, job: Job) -> None:
        if job.then_print:
            # Finding out after a long upload that it cannot print would be annoying.
            if self._printer.status(max_age=0)["machine_status"]["status"] != IDLE:
                raise JobError("printer_busy")
        else:
            self._link.ensure_connected()
        digest = hashlib.md5(usedforsecurity=False)
        with job.path.open("rb") as source:
            while chunk := source.read(1024 * 1024):
                digest.update(chunk)
        md5_base64 = base64.b64encode(digest.digest()).decode()

        serial = self._printer.serial
        job.stage = "uploading"
        entrypoint, url = self._cloud.upload_slot(job.name, md5_base64)
        self._allow_host(entrypoint)
        self._cloud.upload(entrypoint, job.path, md5_base64, lambda part: setattr(job, "progress", part),
                           job.cancelled.is_set)
        self._stop_if_cancelled(job)

        job.stage, job.progress = "sending", 0.0
        self._forget_download(serial)
        time.sleep(1)  # Elegoo's SDK gives the printer this pause too.
        with self._changed:
            self._download = {}
        result = self._link.request(1057, {"filename": job.name, "url": url, "md5": digest.hexdigest(), "taskID": serial}, 20)
        if result.get("error_code"):
            code = result["error_code"]
            raise JobError("printer_busy") if code == PRINTER_BUSY else JobError("printer_refused", code=code)
        self._wait_for_download(job, serial)

    def _forget_download(self, serial: str) -> None:
        try:
            self._link.request(1058, {"taskID": serial}, 5)
        except LinkError as error:
            log.info("nothing to cancel: %s", error)

    def _wait_for_download(self, job: Job, serial: str) -> None:
        seen = 0
        while True:
            with self._changed:
                self._changed.wait_for(lambda: self._download.get("count", 0) != seen or job.cancelled.is_set(), 60)
                report = dict(self._download)
            if job.cancelled.is_set():
                self._forget_download(serial)
                self._stop_if_cancelled(job)
            if report.get("count", 0) == seen:
                # No news for a minute. The final report may have been lost, so look for the file itself.
                found = self._cloud.file(serial, job.name)
                if found and found["size"] == job.path.stat().st_size:
                    return
                raise JobError("download_stalled")
            seen = report["count"]
            if report.get("taskID") not in (None, serial):
                continue
            status = report.get("status")
            if status == DOWNLOAD_DONE:
                return
            if status in (DOWNLOAD_CANCELLED, DOWNLOAD_FAILED):
                raise JobError("download_failed")
            job.progress = min(1.0, max(job.progress, float(report.get("progress") or 0) / 100))

    def _print(self, job: Job) -> None:
        job.stage, job.progress = "starting", 0.0
        config = {"delay_video": self._store.get("timelapse"), "printer_check": self._store.get("bed_leveling"),
                  "print_layout": self._store.get("plate")}
        canvas = self._link.request(2005).get("canvas_info") or {}
        connected = any(unit.get("connected") for unit in canvas.get("canvas_list") or [])
        ask = self._store.get("always_ask")
        if connected:
            job.tools, job.trays = self._tools(job), filled_trays(canvas)
            if not job.trays:
                raise JobError("no_filament")
            job.choice, sure = match_trays(job.tools, job.trays)
            if ask or not sure:
                self._ask(job)
            config["bedlevel_force"] = False
            config["slot_map"] = [{"t": tool["t"], "canvas_id": job.trays[i]["canvas_id"], "tray_id": job.trays[i]["tray_id"]}
                                  for tool, i in zip(job.tools, job.choice)]
        elif ask:
            self._ask(job)
        self._wait_until_idle(job)
        self._stop_if_cancelled(job)
        result = self._link.request(1020, {"filename": job.name, "storage_media": "local", "config": config}, 30)
        code = result.get("error_code")
        if code:
            raise JobError("printer_busy") if code == PRINTER_BUSY else JobError("print_refused", code=code)

    def _tools(self, job: Job) -> list[dict]:
        """The filaments the file uses, as the printer read them from it."""
        for attempt in range(5):
            found = self._link.request(1046, {"storage_media": "local", "filename": job.name})
            if not found.get("error_code") and found.get("color_map"):
                return [{"t": c.get("t", 0), "color": str(c.get("color") or ""), "name": str(c.get("name") or "")}
                        for c in found["color_map"]]
            self._stop_if_cancelled(job)
            time.sleep(1 + attempt)
        raise JobError("no_filament_info")

    def _ask(self, job: Job) -> None:
        job.answer, job.stage = None, "choosing"
        self._notify(job)
        with self._changed:
            self._changed.wait_for(lambda: job.answer is not None or job.cancelled.is_set(), 30 * 60)
            answer = job.answer
        self._stop_if_cancelled(job)
        if answer is None:
            raise JobError("no_choice")
        job.choice, job.stage = answer, "starting"

    def _wait_until_idle(self, job: Job) -> None:
        for _ in range(15):
            if self._printer.status(max_age=0)["machine_status"]["status"] == IDLE:
                return
            if job.cancelled.wait(1):
                return
        raise JobError("printer_busy")
