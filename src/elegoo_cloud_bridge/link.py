"""The command channel to the printer.

Elegoo relays commands over Agora RTM, which only has a browser SDK. A small page (web/transport.html) runs that
SDK and talks to this class over a local WebSocket. More than one such page may be open (the hidden panel and the
Device tab); only the first one is used, because Elegoo allows a single session per account.
"""

import itertools
import json
import logging
import random
import re
import threading
import time

log = logging.getLogger("elegoo_cloud_bridge")

SAME_USER_LOGIN = "SAME_UID_LOGIN"
RECEIVER_OFFLINE = {-11033, "-11033"}


class LinkError(Exception):
    """A command could not be delivered. `reason` is a key of texts.TEXTS."""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(f"{reason} {detail}".strip())
        self.reason = reason


class Link:
    def __init__(self, credentials, on_event):
        """credentials() -> {"app_id", "user", "token", "account", "serial"}; on_event(message: dict)"""
        self._credentials = credentials
        self._on_event = on_event
        self.page_opened = lambda: None
        self.open_page = lambda: None  # Set by whoever can open a transport page when there is none.
        self._changed = threading.Condition()
        self._connecting = threading.Lock()
        self._pages = []
        self._pending = {}
        # Other apps of the same account may see the answers, so start somewhere they are unlikely to be counting.
        self._ids = itertools.count(random.randrange(10**6, 10**8))
        self._serial = self._account = ""
        self._attempt = 0
        self._failed_at = float("-inf")
        self.state = "idle"  # idle, connecting, connected, kicked, failed
        self.printer_online = None  # None until the first command was answered or refused.

    # -- Transport pages -----------------------------------------------------------------------------------

    def serve_page(self, ws) -> None:
        """Runs for as long as a transport page keeps its WebSocket open."""
        with self._changed:
            self._pages.append(ws)
            if len(self._pages) == 1:
                self._failed_at = float("-inf")
            self._changed.notify_all()
        self.page_opened()
        try:
            while (text := ws.receive()) is not None:
                self._from_page(ws, json.loads(text))
        finally:
            with self._changed:
                was_active = self._pages[0] is ws
                self._pages.remove(ws)
                if was_active:
                    if self.state in ("connecting", "connected"):
                        self.state = "idle"
                    self._fail_pending("the page closed")
                self._changed.notify_all()

    def _from_page(self, ws, message: dict) -> None:
        op = message.get("op")
        if op == "message":
            self._from_printer(message.get("text", ""))
            return
        with self._changed:
            if not self._pages or self._pages[0] is not ws:
                return
            if op == "state" and message.get("attempt") == self._attempt:
                code, state = message.get("code"), message.get("state")
                if code == SAME_USER_LOGIN:
                    state = "kicked"
                if state != self.state:
                    log.info("command channel: %s %s", state, code or "")
                self.state = state
                self._changed.notify_all()
            elif op == "refused":
                waiting = self._pending.get(message.get("id"))
                if waiting is not None:
                    code = message.get("code")
                    offline = code in RECEIVER_OFFLINE
                    waiting["error"] = LinkError("printer_offline" if offline else "no_link", str(code))
                    if offline:
                        self.printer_online = False
                    self._changed.notify_all()
        if op == "renew":
            try:
                ws.send(json.dumps({"op": "renew", "token": self._credentials()["token"]}))
            except Exception as error:  # The channel stays up until the old token runs out.
                log.warning("could not renew the command channel: %s", error)

    def _from_printer(self, text: str) -> None:
        try:
            message = json.loads(text)
        except ValueError:
            # Agora cuts messages that are too long. Do not leave the caller waiting for the timeout.
            found = re.match(r'\{[^{}\[\]]*"id"\s*:\s*(\d+)', text)
            message = {"id": int(found[1]), "truncated": True} if found else {}
        if not isinstance(message, dict):
            return
        with self._changed:
            waiting = self._pending.get(message.get("id"))
            if waiting is not None and message.get("method", waiting["method"]) == waiting["method"]:
                self.printer_online = True
                if message.get("truncated"):
                    waiting["error"] = LinkError("answer_too_long")
                else:
                    waiting["result"] = message.get("result") or {}
                self._changed.notify_all()
                return
        if message.get("method") in (6000, 6006, 6008):
            self._on_event(message)

    # -- Commands ------------------------------------------------------------------------------------------

    @property
    def has_page(self) -> bool:
        return bool(self._pages)

    def ensure_connected(self, take_over: bool = False, timeout: float = 25) -> None:
        """Sign the active page in to the command channel. `take_over` also undoes having been kicked out."""
        with self._connecting:
            if self.state == "connected":
                return
            if self.state == "kicked" and not take_over:
                raise LinkError("kicked")
            if time.monotonic() - self._failed_at < 3 and not take_over:
                raise LinkError("no_link", "just failed")  # Several requests were waiting for the same attempt.
            deadline = time.monotonic() + timeout
            if not self._pages:
                self.open_page()
            with self._changed:
                if not self._changed.wait_for(lambda: self._pages, 10):
                    raise LinkError("no_page")
                page = self._pages[0]
            who = self._credentials()
            with self._changed:
                self._attempt += 1
                self._serial, self._account = who["serial"], who["account"]
                self.state = "connecting"
                page.send(json.dumps({"op": "connect", "attempt": self._attempt, "appId": who["app_id"],
                                      "user": who["user"], "token": who["token"], "channel": who["account"]}))
                self._changed.wait_for(lambda: self.state != "connecting", max(0.1, deadline - time.monotonic()))
                if self.state != "connected":
                    if self.state == "connecting":
                        self.state = "failed"
                        log.warning("command channel: no answer from the transport page")
                    self._failed_at = time.monotonic()
                    raise LinkError("kicked" if self.state == "kicked" else "no_link")

    def _fail_pending(self, why: str) -> None:
        for waiting in self._pending.values():
            waiting.setdefault("error", LinkError("no_link", why))

    def disconnect(self) -> None:
        with self._changed:
            if self._pages:
                self._pages[0].send(json.dumps({"op": "disconnect"}))
            self._attempt += 1
            self.state, self.printer_online = "idle", None
            self._failed_at = float("-inf")
            self._fail_pending("disconnected")
            self._changed.notify_all()

    def request(self, method: int, params: dict | None = None, timeout: float = 12) -> dict:
        self.ensure_connected()
        waiting = {"method": method}
        with self._changed:
            if not self._pages:
                raise LinkError("no_page")
            number = next(self._ids)
            self._pending[number] = waiting
            try:
                self._pages[0].send(json.dumps({
                    "op": "publish", "id": number, "channel": self._account + self._serial,
                    "text": json.dumps({"id": number, "method": method, "params": params or {}}),
                }))
                self._changed.wait_for(lambda: len(waiting) > 1, timeout)
            finally:
                del self._pending[number]
        if "error" in waiting:
            raise waiting["error"]
        if "result" not in waiting:
            raise LinkError("no_answer", str(method))
        return waiting["result"]
