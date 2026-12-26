"""Puts the parts together. Knows nothing about OrcaSlicer, so it also runs in the tests."""

import logging
import logging.handlers
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

from . import pages
from .cloud import Cloud, CloudError, NotSignedIn, open_https
from .jobs import JobError, Sender
from .link import Link, LinkError
from .mqtt import Broker
from .printer import Printer
from .server import Server
from .store import Store
from .texts import say

log = logging.getLogger("elegoo_cloud_bridge")

PORT = 47890
POLL_WATCHED, POLL_HIDDEN = 3, 30  # Seconds between status requests.


class App:
    def __init__(self, data: Path, printer_page: Path, port: int = PORT, connect=open_https,
                 allow_host=lambda host: None, notify=lambda job: None):
        self._page_path, self._port = printer_page, port
        self.store = Store(data)
        self._files = data / "outbox"
        self._files.mkdir(exist_ok=True)
        for left_over in self._files.iterdir():
            left_over.unlink()
        self.cloud = Cloud(self.store, connect)
        self.sign_in_page = pages.SignInPage(connect)
        self.link = Link(lambda: self.printer.channel_credentials(), self._on_report)
        self.printer = Printer(self.store, self.cloud, self.link)
        self._workers = ThreadPoolExecutor(12, "elegoo-page")
        self._notify = notify
        self.broker = Broker(self.printer, self._workers)
        self.link.page_opened = lambda: self.poll_now.set()
        self.printer.push = self.broker.push_status
        self.printer.reload_pages = self.broker.drop_pages
        self._allow_host = allow_host
        self.sender = Sender(self.store, self.cloud, self.link, self.printer,
                             lambda url: allow_host(urlsplit(url).hostname), self._job_news)
        self._server = None
        self._adapted = None
        self._partial = None  # The file the printer page is uploading: (key, path, job)
        self._watched_at = 0.0
        self._stopping = threading.Event()
        self.poll_now = threading.Event()

    # -- Life cycle ----------------------------------------------------------------------------------------

    def start(self) -> bool:
        """Returns whether the port was free. If not, this keeps trying to take it."""
        listening = self._open_port()
        for target, name in ((self._listen, "elegoo-server"), (self._poll, "elegoo-status")):
            threading.Thread(target=target, name=name, daemon=True).start()
        return listening

    def _open_port(self) -> bool:
        try:
            self._server = Server(self, self._port)
        except OSError as error:
            # Most likely a second OrcaSlicer window; its uploads go through the first one meanwhile.
            log.warning("port %s is taken: %s", self._port, error)
            return False
        log.info("listening on 127.0.0.1:%s", self._server.server_port)
        return True

    def _listen(self) -> None:
        while self._server is None:
            if self._stopping.wait(15):
                return
            self._open_port()
        with self._server:
            self._server.serve_forever()

    def stop(self) -> None:
        self._stopping.set()
        self.poll_now.set()
        self.sender.cancel()
        self.link.disconnect()
        if self._server:
            self._server.shutdown()
        self._workers.shutdown(wait=False, cancel_futures=True)

    @property
    def port(self) -> int | None:
        return self._server.server_port if self._server else None

    def _on_report(self, message: dict) -> None:
        if message.get("method") == 6006:
            self.sender.on_report(message)
        else:
            self.printer.on_report(message)

    def _job_news(self, job) -> None:
        self.poll_now.set()
        self._notify(job)

    def _poll(self) -> None:
        failures = 0
        while not self._stopping.is_set():
            watched = time.monotonic() - self._watched_at < 10
            self.poll_now.wait(min(60, 5 * 2**failures) if failures else POLL_WATCHED if watched else POLL_HIDDEN)
            self.poll_now.clear()
            if self._stopping.is_set() or not self.cloud.signed_in or not self.broker.has_viewers or self.sender.busy:
                continue
            if self.link.state == "kicked":
                self.printer.problem = "kicked"  # Taking the connection back is up to the user.
                continue
            try:
                self.printer.poll()
                failures = 0
            except NotSignedIn:
                failures = 0
            except (LinkError, CloudError, OSError, KeyError) as error:
                failures = min(failures + 1, 4)
                log.info("status: %s", error)
            except Exception:
                failures = 4
                log.exception("status failed")

    # -- For the server ------------------------------------------------------------------------------------

    def printer_page(self) -> str:
        if self._adapted is None:
            self._adapted = pages.adapt_printer_page(self._page_path.read_text("utf-8"))
        return self._adapted

    def known_serial(self) -> str:
        try:
            return self.printer.serial
        except (CloudError, OSError) as error:
            log.info("no printer yet: %s", error)
            return ""

    def new_file(self) -> Path:
        return self._files / uuid.uuid4().hex

    def page_upload(self, name: str, md5: str, start: int, total: int, data: bytes) -> dict:
        key = (name, md5, total)
        if self._partial is None or self._partial[0] != key:
            if start:
                return {"error_code": 9000}  # The printer's code for a part out of order.
            self.sender.check(name)
            if self._partial:
                self._partial[1].unlink(missing_ok=True)
            self._partial = (key, self.new_file(), None)
        _, path, job = self._partial
        if job is None:
            with path.open("r+b" if start else "wb") as file:
                file.seek(start)
                file.write(data)
            if start + len(data) < total:
                return {"error_code": 0}
            job = self.sender.start(path, name, False)
            self._partial = (key, path, job)
        # The page repeats a failed part. By then the job exists, and its answer is still the same.
        job.finished.wait()
        if job.stage == "done" or job.ended_at < time.time() - 10:
            self._partial = None
        return {"error_code": 0 if job.stage == "done" else 1004}

    def sign_in(self, info: dict) -> None:
        self.cloud.sign_in(info)
        self.printer.forget()
        self.link.disconnect()
        log.info("signed in")
        threading.Thread(target=self._prepare_uploads, name="elegoo-setup", daemon=True).start()

    def _prepare_uploads(self) -> None:
        """Ask for the permission uploads need now, not in the middle of the first one."""
        try:
            entrypoint, _ = self.cloud.upload_slot("setup.gcode", "1B2M2Y8AsgTpgAmY7PhCfg==")
            self._allow_host(urlsplit(entrypoint).hostname)
        except (CloudError, OSError) as error:
            log.info("uploads were not prepared: %s", error)

    def sign_out(self) -> None:
        self.sender.cancel()
        self.link.disconnect()
        self.cloud.sign_out()
        self.printer.forget()

    def change_settings(self, changes: dict) -> None:
        serial = changes.get("serial")
        if serial is not None and serial not in [d["serial"] for d in self.printer.devices]:
            raise ValueError("unknown printer")
        if changes.get("plate", "A") not in ("A", "B"):
            raise ValueError("unknown plate")
        self.store.update(**changes)
        if serial is not None:
            devices = self.printer.devices
            self.printer.forget()
            self.printer.devices = devices
            self.link.disconnect()

    # -- What the overlay shows ----------------------------------------------------------------------------

    def state(self, language: str, visible: bool) -> dict:
        if visible:
            if time.monotonic() - self._watched_at > 10:
                self.poll_now.set()
            self._watched_at = time.monotonic()
        texts = ("reconnect", "cancel", "close", "print", "settings", "printer", "when_printing", "bed_leveling",
                 "timelapse", "always_ask", "plate", "plate_a", "plate_b", "sign_out", "account", "choose_slot", "slot")
        device, session = self.printer.device, self.store.session
        problem = "kicked" if self.link.state == "kicked" else self.printer.problem
        return {
            "signedIn": self.cloud.signed_in,
            "account": session["name"] if session else "",
            "serial": device["serial"] if device else "",
            "printers": self.printer.devices,
            "settings": self.store.settings(),
            "problem": say(language, problem) if problem else "",
            "canReconnect": problem == "kicked",
            "job": self._job(language),
            "texts": {key: say(language, key) for key in texts},
        }

    def _job(self, language: str) -> dict | None:
        job = self.sender.job
        if job is None or job.stage in ("done", "cancelled") and time.time() - job.ended_at > 15:
            return None
        stage = job.stage
        key = {("done", True): "done_print", ("choosing", False): "choosing_plain"}.get(
            (stage, bool(job.tools) if stage == "choosing" else job.then_print), stage)
        if stage == "failed" and job.then_print and job.error.reason in (
                "print_refused", "no_filament", "no_filament_info", "no_choice"):
            key = "failed_print"
        error = job.error if isinstance(job.error, JobError) and stage == "failed" else None
        return {
            "id": job.id, "name": job.name, "stage": stage, "title": say(language, key),
            "detail": say(language, error.reason, **error.values) if error else "",
            "progress": job.progress if stage in ("uploading", "sending") else None,
            "finished": job.finished.is_set(),
            "tools": job.tools, "trays": job.trays, "choice": job.choice,
        }
