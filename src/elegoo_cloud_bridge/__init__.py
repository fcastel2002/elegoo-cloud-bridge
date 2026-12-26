"""Elegoo Cloud Bridge: a Centauri Carbon 2 in OrcaSlicer's Device tab, through Elegoo's cloud.

This file is the part that talks to OrcaSlicer; app.py is where everything else starts.
"""

import logging
import logging.handlers
import sys
import threading
from pathlib import Path

try:
    import orca
except ImportError:  # In the tests.
    orca = None

NAME = "Elegoo Cloud Bridge"

if orca is not None:
    from .app import PORT, App
    from .texts import say

    log = logging.getLogger("elegoo_cloud_bridge")

    PRINTER_PAGE = Path(sys.prefix).parent / "resources" / "web" / "elegoolink" / "lan_service_web" / "index.html"
    # The hidden page that keeps the connection to the printer. See web/transport.js.
    TRANSPORT = (f'<body style="margin:8px;font:12px system-ui">Elegoo Cloud<script>'
                 f'location.replace("http://127.0.0.1:{PORT}/bridge/transport.html")</script></body>')

    class CloudBridge(orca.script.ScriptPluginCapabilityBase):
        """Works from the moment it loads. Running it points the current printer preset at it."""

        def __init__(self):
            super().__init__()
            self._app = self._panel = self._log_file = None
            self._panel_loaded = False
            self._language = "en"
            self._allowed = {}  # Host -> event set once the user answered OrcaSlicer's permission question.

        def get_name(self):
            return NAME

        def on_load(self):
            """Runs on a worker thread, like everything here that does not say otherwise."""
            data = Path(orca.host.plugin.storage())
            data.mkdir(parents=True, exist_ok=True)
            self._log_file = logging.handlers.RotatingFileHandler(data / "bridge.log", maxBytes=500_000, backupCount=1,
                                                                  encoding="utf-8")
            self._log_file.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
            log.addHandler(self._log_file)
            log.setLevel(logging.INFO)
            self._app = App(data, PRINTER_PAGE, allow_host=self._allow_host, notify=self._notify)
            self._app.link.open_page = self._open_panel
            if self._app.start():
                self._open_panel()

        def on_unload(self):
            app, self._app = self._app, None
            if app is not None:
                app.stop()
            if self._panel is not None:
                self._panel.close()
            if self._log_file is not None:
                log.removeHandler(self._log_file)
                self._log_file.close()

        def execute(self):
            """Runs from the Plugins dialog, on a thread of its own."""
            if self._app is None or self._app.port is None:
                return orca.ExecutionResult.failure(orca.PluginResult.RecoverableError, self._say("port_taken", port=PORT))
            self._open_panel()
            change = orca.host.preset.printer.begin_update("")
            preset = change.target_name
            if orca.host.ui.message(self._say("set_up", preset=preset), title=NAME, buttons="yes_no", icon="question") != "yes":
                return orca.ExecutionResult.skipped(self._say("set_up_cancelled"))
            change.set("host_type", "octoprint")
            change.set("print_host", f"http://127.0.0.1:{PORT}")
            change.set("print_host_webui", "")
            # OrcaSlicer would add it to every request of the page, also to those that go to other servers.
            change.set("printhost_apikey", "")
            change.commit()
            log.info("set up the printer preset")
            return orca.ExecutionResult.success(self._say("set_up_done", preset=preset))

        def _say(self, key, **values):
            return say(self._language, key, **values)

        # -- The hidden panel ------------------------------------------------------------------------------

        def _open_panel(self):
            if self._panel is None or not self._panel.is_open():
                self._panel_loaded = False  # OrcaSlicer creates it once the Prepare or Preview tab is shown.
                self._panel = orca.host.ui.create_dock_panel(TRANSPORT, title="Elegoo Cloud", width=160, height=80,
                                                             on_message=self._from_panel, dock="right")

        def _from_panel(self, message):
            """Runs on OrcaSlicer's main thread."""
            if not isinstance(message, dict):
                return
            if message.get("op") == "ready":
                self._panel_loaded = True
                self._panel.hide()
                info = orca.host.app_info()  # Only allowed on this thread.
                self._language = "es" if info["language"].lower().startswith("es") else "en"
                log.info("connected to OrcaSlicer %s, language %s", info["version"], info["language"])
            elif message.get("op") == "allow" and message.get("host") in self._allowed:
                try:
                    # What http.client announces before it connects. Here, on the main thread, OrcaSlicer can ask
                    # the user and remember the answer; on the uploading thread it could only refuse.
                    sys.audit("http.client.connect", None, message["host"], 443)
                except PermissionError:
                    log.warning("the user did not allow %s", message["host"])
                finally:
                    self._allowed[message["host"]].set()

        def _allow_host(self, host):
            if not (self._panel_loaded and self._panel.is_open()):
                # From this thread OrcaSlicer asks the user too, but it does not wait: unless the host was already
                # allowed this raises PermissionError, and the next try works.
                sys.audit("http.client.connect", None, host, 443)
                return
            answered = self._allowed.setdefault(host, threading.Event())
            answered.clear()
            self._panel.post({"op": "allow", "host": host})
            answered.wait(120)

        # -- Notices ---------------------------------------------------------------------------------------

        def _notify(self, job):
            if job.stage == "cancelled":
                return
            levels = orca.host.ui.NotificationLevel
            if job.stage == "done":
                level, text = levels.RegularNotificationLevel, self._say("done_print" if job.then_print else "done")
            elif job.stage == "choosing":
                level = levels.ImportantNotificationLevel
                text = self._say("choosing" if job.tools else "choosing_plain") + ". " + self._say("look_at_device")
            else:
                level, text = levels.WarningNotificationLevel, self._say(job.error.reason, **job.error.values)
            try:
                orca.host.ui.push_notification(level, f"{job.name}: {text}")
            except RuntimeError as error:  # OrcaSlicer is closing.
                log.info("no notification: %s", error)

    @orca.plugin
    class Package(orca.base):
        def register_capabilities(self):
            orca.request_permissions(threading=True, network=[
                "https://matrix.elegoo.com", "https://account.elegoo.com", "http://127.0.0.1"])
            orca.register_capability(CloudBridge)
