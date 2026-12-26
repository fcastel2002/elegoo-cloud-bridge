"""Loads the built wheel the way OrcaSlicer does, with a pretend `orca` module and its permission and thread rules.

Run scripts/build.py first.
"""

import http.client
import json
import socket
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

HOST = r'''
import http.client, json, os, queue, sys, threading, time, types
from pathlib import Path
package, storage = Path(sys.argv[1]), Path(sys.argv[2])
calls, allowed, denied = [], set(), []

# OrcaSlicer loads and runs plugins on worker threads. Its main thread runs the UI, and only that one may touch some
# parts of the host.
main, ui_calls = threading.main_thread(), queue.Queue()
def on_main():
    return threading.current_thread() is main
def on_ui(function):
    if on_main(): return function()
    done, result = threading.Event(), []
    def run():
        try: result.append((function(), None))
        except BaseException as error: result.append((None, error))
        done.set()
    ui_calls.put(run)
    if not done.wait(20): raise TimeoutError("the UI thread did not answer")
    value, error = result[0]
    if error: raise error
    return value
def worker(function):
    result = []
    def run():
        try: result.append((function(), None))
        except BaseException as error: result.append((None, error))
    thread = threading.Thread(target=run); thread.start(); thread.join()
    value, error = result[0]
    if error: raise error
    return value
def app_info():
    if not on_main(): raise RuntimeError("app_info() must be called from the UI thread")
    return {"language": "es_ES", "version": "2.5.4"}

orca = types.ModuleType("orca")
class Obj:
    def __init__(self, **values): self.__dict__.update(values)
class Base:
    def __init__(self): pass
class Panel:
    opened = True
    def is_open(self): return self.opened
    def hide(self): ui_calls.put(lambda: calls.append("hide"))
    def close(self): self.opened = False; calls.append("close")
    def post(self, data): ui_calls.put(lambda: self.on_message(data))  # transport.js echoes it
class Change:
    target_name, values = "CC2 0.4", {}
    def set(self, key, value): self.values[key] = value
    def commit(self): on_ui(lambda: calls.append(("commit", self.values)))
def panel(html, title, width, height, on_message, dock):
    calls.append("panel"); p = Panel(); p.on_message = on_message
    ui_calls.put(lambda: on_message({"op": "ready"}))  # transport.js says so once it has loaded.
    return p
def message(text, title, buttons, icon):
    on_ui(lambda: calls.append(text)); return "yes"
def request_permissions(threading, network):
    allowed.update(url.split("//")[1] for url in network)
orca.script = Obj(ScriptPluginCapabilityBase=Base)
orca.base = Base
orca.plugin = lambda cls: setattr(orca, "found", cls) or cls
orca.register_capability = lambda cls: setattr(orca, "capability", cls)
orca.request_permissions = request_permissions
orca.PluginResult = Obj(RecoverableError="error")
orca.ExecutionResult = Obj(success=lambda text: ("ok", text), skipped=lambda text: ("skipped", text), failure=lambda *a: a)
levels = Obj(RegularNotificationLevel=1, ImportantNotificationLevel=2, WarningNotificationLevel=3)
orca.host = Obj(plugin=Obj(storage=lambda: str(storage)), app_info=app_info,
                preset=Obj(printer=Obj(begin_update=lambda name: on_ui(Change))),
                ui=Obj(create_dock_panel=panel, message=message, NotificationLevel=levels,
                       push_notification=lambda level, text: on_ui(lambda: calls.append((level, text)))))
sys.modules["orca"] = orca

roots = [str(p).lower() for p in (storage, package, sys.prefix, Path(sys.prefix).parent / "resources")]
def audit(event, args):
    target = None
    if event == "http.client.connect": target = args[1]
    elif event in ("socket.connect", "socket.bind"): target = args[1][0]
    elif event == "socket.getaddrinfo": target = args[0]
    elif event in ("subprocess.Popen", "os.system", "socket.gethostbyaddr", "socket.gethostname"): denied.append(event); raise PermissionError(event)
    elif event == "open" and isinstance(args[0], str):
        if not os.path.abspath(args[0]).lower().startswith(tuple(roots)): denied.append(args[0]); raise PermissionError(args[0])
    if target is not None and target not in allowed:
        denied.append((event, target)); raise PermissionError(target)

sys.path.insert(0, str(package))
import elegoo_cloud_bridge as plugin
orca.found().register_capabilities()
sys.addaudithook(audit)
capability = orca.capability()

def get(path):
    c = http.client.HTTPConnection("127.0.0.1", plugin.PORT, timeout=20); c.request("GET", path)
    r = c.getresponse(); return r.status, r.read(), r.getheader("Location")

def scenario():
    out = {}
    try:
        worker(capability.on_load)
    except Exception as error:
        return {"load_error": f"{type(error).__name__}: {error}"}
    on_ui(lambda: None)  # The panel has loaded.
    out |= {"name": capability.get_name(), "version": get("/api/version")[0], "root": get("/")[::2]}
    status, body, _ = get("/account/slicer-login?region=global&theme=dark")
    out["sign_in"] = status, b"/bridge/ipc.js" in body
    out["execute"] = worker(capability.execute)
    capability._app.cloud.sign_in({"accessToken": "a", "refreshToken": "r", "userId": "1", "nickname": "n"})
    page = get("/")
    out["page"] = page[0], len(page[1]) > 1_000_000, b"/bridge/overlay.js" in page[1]
    out["denied_before"] = list(denied)
    worker(lambda: capability._allow_host("storage.example"))
    out["asked"] = [d for d in denied if d[0] == "http.client.connect"]
    capability._panel_loaded = False
    try: worker(lambda: capability._allow_host("early.example")); out["asked_early"] = "allowed"
    except PermissionError as error: out["asked_early"] = str(error)
    worker(lambda: capability._notify(Obj(stage="done", then_print=True, name="a.gcode")))
    on_ui(capability.on_unload)
    try: get("/api/version"); out["closed"] = False
    except OSError: out["closed"] = True
    out["calls"], out["log"] = calls, (storage / "bridge.log").read_text("utf-8")
    return out

def finish():
    try: out = scenario()
    except BaseException: import traceback; traceback.print_exc(); sys.stderr.flush(); os._exit(1)
    print(json.dumps(out)); sys.stdout.flush(); os._exit(0)

threading.Thread(target=finish).start()
while True: ui_calls.get()()
'''


class Plugin(unittest.TestCase):
    def test_life_in_orcaslicer(self):
        wheel = max((ROOT / "dist").glob("*.whl"), key=lambda p: p.stat().st_mtime)
        with tempfile.TemporaryDirectory() as folder:
            package, storage = Path(folder, "package"), Path(folder, "storage")
            zipfile.ZipFile(wheel).extractall(package)
            storage.mkdir()
            with socket.create_server(("127.0.0.1", 0)) as free:  # An open OrcaSlicer may be using the real port.
                port = free.getsockname()[1]
            app = package / "elegoo_cloud_bridge" / "app.py"
            self.assertIn("PORT = 47890", app.read_text("utf-8"))
            app.write_text(app.read_text("utf-8").replace("PORT = 47890", f"PORT = {port}"), "utf-8")
            script = Path(folder, "host.py")
            script.write_text(HOST, "utf-8")
            done = subprocess.run([sys.executable, "-X", "utf8", str(script), str(package), str(storage)], capture_output=True,
                                  text=True, encoding="utf-8", timeout=120)
        self.assertTrue(done.stdout, done.stderr)
        out = json.loads(done.stdout)
        self.assertNotIn("load_error", out)
        self.assertEqual(out["denied_before"], [], "OrcaSlicer would block this")
        self.assertEqual((out["version"], out["root"]), (200, [302, "/account/slicer-login?region=global&theme=dark"]))
        self.assertEqual(out["sign_in"], [200, True])
        self.assertEqual(out["page"], [200, True, True])
        self.assertEqual(out["execute"][0], "ok")
        self.assertIn("CC2 0.4", out["execute"][1])
        self.assertIn(["commit", {"host_type": "octoprint", "print_host": f"http://127.0.0.1:{port}", "print_host_webui": "",
                                  "printhost_apikey": ""}], out["calls"])
        self.assertEqual(out["calls"].count("panel"), 1)
        self.assertIn("hide", out["calls"])
        self.assertEqual(out["asked"], [["http.client.connect", "storage.example"]])
        self.assertEqual(out["asked_early"], "early.example")  # Before the panel exists.
        self.assertIn([1, "a.gcode: Impresión iniciada"], out["calls"])
        self.assertTrue(out["closed"])
        self.assertIn(f"listening on 127.0.0.1:{port}", out["log"])
        self.assertIn("connected to OrcaSlicer 2.5.4, language es_ES", out["log"])


if __name__ == "__main__":
    unittest.main()
