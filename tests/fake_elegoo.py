"""A pretend Centauri Carbon 2 and the parts of Elegoo's cloud the plugin uses.

The printer's answers have the shape of real ones (firmware 02.02.00.03). The browser reaches the printer through
fake-rtm.js, which takes the place of Agora's SDK.
"""

import base64
import copy
import hashlib
import http.client
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

from elegoo_cloud_bridge.websocket import WebSocket, accept_key

SERIAL, USER = "FAKE0001", "777"


class FakePrinter:
    def __init__(self, cloud):
        self.cloud = cloud
        self.online = True
        self.listeners = []  # Called with each message the printer sends.
        self.received = []
        self.download_result = 1  # The final status of method 6006.
        self.download_silent = False
        self.canvas_connected = True
        self.trays = [("PLA", "#FFFFFF", 1), ("PLA", "#000000", 1), ("PETG", "#FF0000", 1), ("", "", 0)]
        self.color_map = [{"t": 0, "color": "#FFFFFF", "name": "PLA"}]
        self.color_maps = {}  # For files that use other filaments than `color_map`.
        self.files = {}
        self.status = {
            "error_code": 0,
            "external_device": {"camera": True, "type": "0303", "u_disk": False},
            "extruder": {"filament_detect_enable": 1, "filament_detected": 1, "target": 0, "temperature": 25},
            "fans": {n: {"speed": 0.0} for n in ("aux_fan", "box_fan", "controller_fan", "fan", "heater_fan")},
            "gcode_move": {"extruder": 0.0, "speed": 1500, "speed_mode": 1, "x": 5.0, "y": 5.0, "z": 1.0},
            "heater_bed": {"target": 0, "temperature": 21},
            "led": {"status": 0},
            "machine_status": {"exception_status": [], "progress": 0, "status": 1, "sub_status": 0, "sub_status_reason_code": 0},
            "print_status": {"bed_mesh_detect": False, "current_layer": 0, "enable": False, "filament_detect": False,
                             "filename": "", "print_duration": 0, "print_task_id": "", "remaining_time_sec": 0,
                             "state": "", "total_duration": 0, "uuid": ""},
            "tool_head": {"homed_axes": ""},
            "ztemperature_sensor": {"measured_max_temperature": 0, "measured_min_temperature": 0, "temperature": 21},
        }

    def send(self, message: dict) -> None:
        for listener in list(self.listeners):
            listener(json.dumps(message))

    def command(self, text: str) -> None:
        message = json.loads(text)
        self.received.append(message)
        result = getattr(self, f"on_{message['method']}", lambda params: {"error_code": 0})(message["params"])
        self.send({"id": message["id"], "method": message["method"], "result": result})

    def methods(self) -> list[int]:
        return [m["method"] for m in self.received]

    def on_1001(self, params):
        return {"error_code": 0, "hardware_version": "", "hostname": "CC2 de prueba", "ip": "192.168.1.50",
                "machine_model": "Centauri Carbon 2", "protocol_version": "1.0.0", "sn": SERIAL,
                "software_version": {"mcu_version": "00.00.00.00", "ota_version": "02.02.00.03", "soc_version": ""}}

    def on_1002(self, params):
        return copy.deepcopy(self.status)

    def on_1020(self, params):
        if self.status["machine_status"]["status"] != 1:
            return {"error_code": 1009}
        self.status["machine_status"].update(status=2, sub_status=2075, progress=12)
        self.status["print_status"].update(filename=params["filename"], state="printing", current_layer=3,
                                           remaining_time_sec=3400, print_duration=300, total_duration=3700)
        return {"error_code": 0}

    def on_1028(self, params):
        for heater, target in params.items():
            self.status[heater].update(target=target, temperature=target)
        return {"error_code": 0}

    def on_1029(self, params):
        self.status["led"]["status"] = params["power"]
        return {"error_code": 0}

    def on_1044(self, params):
        return {"error_code": 0, "offset": 0, "total": 0, "file_list": []}  # An empty USB drive.

    def on_1045(self, params):
        return {"error_code": 1015}

    def on_1046(self, params):
        if params["filename"] not in self.files:
            return {"error_code": 1021}
        return {"error_code": 0, "filename": params["filename"], "color_map": self.color_maps.get(params["filename"], self.color_map), "layer": 30,
                "print_time": 1268, "size": len(self.files[params["filename"]])}

    def on_1057(self, params):
        def download():
            data = self.cloud.stored[urlsplit(params["url"]).path]
            good = hashlib.md5(data).hexdigest() == params["md5"]
            steps = [] if self.download_silent else [(30, 0), (70, 0), (100, 0), (0, self.download_result if good else 3)]
            for progress, status in steps:
                time.sleep(self.cloud.pace)
                if status == 1:
                    self.files[params["filename"]] = data
                self.send({"id": 0, "method": 6006, "result": {"taskID": params["taskID"], "progress": progress, "status": status}})
        threading.Thread(target=download, daemon=True).start()
        return {"error_code": 0}

    def on_1061(self, params):
        return {"error_code": 0, "mono_filament_info": {"brand": "ELEGOO", "filament_code": "", "filament_color": "#FFFFFF",
                "filament_name": "PLA", "filament_type": "PLA", "max_nozzle_temp": 230, "min_nozzle_temp": 190, "status": 1, "tray_id": 0}}

    def on_2005(self, params):
        return {"error_code": 0, "canvas_info": {"active_canvas_id": 0, "active_tray_id": -1, "auto_refill": False, "canvas_list": [
            {"canvas_id": 0, "connected": int(self.canvas_connected), "tray_list": [
                {"brand": "ELEGOO", "filament_code": "0x0000", "filament_color": color, "filament_name": kind, "filament_type": kind,
                 "max_nozzle_temp": 230, "min_nozzle_temp": 190, "status": status, "tray_id": i}
                for i, (kind, color, status) in enumerate(self.trays)]}]}}


THUMBNAIL = b"\x89PNG" + bytes(40_000)  # Too long for the command channel.


class FakeCloud(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port=0, pace=0.01):
        super().__init__(("127.0.0.1", port), _Handler)
        self.pace = pace
        self.printer = FakePrinter(self)
        self.stored = {}
        self.token = "token-1"
        self.refresh_works = True
        self.requests = []
        self.storage_status = 200
        self.has_thumbnails = True
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def connect(self, host, port=443, timeout=20):
        """Takes the place of cloud.open_https()."""
        return http.client.HTTPConnection("127.0.0.1", self.server_port, timeout=timeout)


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def reply(self, data=None, code=0, status=200):
        body = json.dumps({"code": code, "msg": "", "data": data}).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def do(self):
        cloud, url = self.server, urlsplit(self.path)
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        cloud.requests.append((self.command, url.path, query))
        path = url.path.rpartition("-server/")[2]
        if url.path == "/rtm":
            return self.rtm()
        if self.command == "GET" and url.path == "/bucket/thumbnails/1.png":
            self.send_response(200)
            self.send_header("Content-Length", str(len(THUMBNAIL)))
            self.end_headers()
            return self.wfile.write(THUMBNAIL)
        if url.path.startswith("/bucket/"):
            assert self.headers["Content-MD5"] == base64.b64encode(hashlib.md5(body).digest()).decode()
            if cloud.storage_status == 200:
                cloud.stored[url.path] = body
            return self.reply(status=cloud.storage_status)
        if path == "account-auth/token/refresh":
            if not cloud.refresh_works:
                return self.reply(code=30012)
            cloud.token = "token-2"
            return self.reply({"accessToken": cloud.token, "refreshToken": "refresh-2"})
        if self.headers.get("Authorization") != "Bearer " + cloud.token:
            return self.reply(code=401)
        if path == "device/list/agora-token":
            return self.reply({"agoraToken": {"userId": USER, "rtmUserId": "rtm-user", "rtmToken": "rtm-token",
                                              "rtcToken": "rtc-token", "rtcUserId": 42, "rtcExpiresIn": 3600},
                               "devices": [{"serialNo": SERIAL, "deviceName": "CC2 de prueba"}]})
        if path == "oss/biz-entrypoint":
            target = "https://storage.example/bucket/" + query["filename"].replace(" ", "_")
            return self.reply({"entrypoint": target + "?signature=1", "accessUrl": target + "?signature=2", "objectName": "x"})
        if path == "oss/generate-pre-access-url":
            return self.reply({"accessUrl": f"https://storage.example/bucket/{query['objectName']}?signature=3"})
        if path == "local-file/page":
            files = [self.file(n) for n in cloud.printer.files]
            size, page = int(query["pageSize"]), int(query["pageNo"])
            return self.reply({"total": len(files), "list": files[(page - 1) * size:page * size]})
        if path == "local-file/filename":
            return self.reply(self.file(query["filename"]) if query["filename"] in cloud.printer.files else None)
        if path == "device/event-data/page":
            event = {"task_name": "soporte.gcode", "begin_time": 1766600000, "end_time": 1766603600, "task_status": 1}
            return self.reply({"total": 1, "list": [{"id": "h1", "eventValue": json.dumps(event)}]})
        if path == "device/report-data/list":
            return self.reply({"heater_bed": [{"reportLinkKey": "temperature", "reportValue": "55.5"}],
                               "print_status": [{"reportLinkKey": "filename", "reportValue": "123"}],
                               "led": [{"reportLinkKey": "status", "reportValue": "1"}]})
        return self.reply()

    do_GET = do_POST = do_PUT = do_DELETE = do

    def file(self, name):
        return {"filename": name, "printTime": 1268, "layer": 30, "size": len(self.server.printer.files[name]),
                "thumbnail": "thumbnails/1.png" if self.server.has_thumbnails else "",
                "createTime": 1766600000000,  # Milliseconds, although the history uses seconds.
                "totalFilamentUsed": 9.37, "colorMap": json.dumps([{"t": c["t"], "color": c["color"], "type": c["name"]}
                                                                   for c in self.server.printer.color_map])}

    def rtm(self):
        """The other end of fake-rtm.js."""
        self.send_response(101)
        for name, value in (("Upgrade", "websocket"), ("Connection", "Upgrade"),
                            ("Sec-WebSocket-Accept", accept_key(self.headers["Sec-WebSocket-Key"]))):
            self.send_header(name, value)
        self.end_headers()
        self.close_connection = True
        ws, printer = WebSocket(self.rfile, self.connection), self.server.printer
        listener = lambda text: ws.send(json.dumps({"message": text}))
        printer.listeners.append(listener)
        try:
            while (text := ws.receive()) is not None:
                request = json.loads(text)
                if request["channel"] != USER + SERIAL or not printer.online:
                    ws.send(json.dumps({"refused": request["number"], "code": -11033}))
                else:
                    ws.send(json.dumps({"accepted": request["number"]}))
                    printer.command(request["text"])
        finally:
            printer.listeners.remove(listener)
