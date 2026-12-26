import base64
import http.client
import json
import os
import socket
import struct
import tempfile
import threading
import time
import unittest
from pathlib import Path

from elegoo_cloud_bridge import jobs, mqtt, pages, printer, server, store
from elegoo_cloud_bridge.app import App
from elegoo_cloud_bridge.link import Link, LinkError
from fake_elegoo import SERIAL, THUMBNAIL, USER, FakeCloud

PAGE = ("<head></head>`ws://${Ni.ip}:9001` `http://${Ni.ip}:${WZ}` `http://${Ni.ip}:${WZ}` "
        '"false".toLowerCase()==="true" "false".toLowerCase()==="true" window.wx window.wx window.wx')
SESSION = {"accessToken": "token-1", "refreshToken": "refresh-1", "userId": USER, "nickname": "Ana"}


def eventually(check, seconds=5):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if value := check():
            return value
        time.sleep(0.01)
    raise AssertionError("it never happened")


class Client:
    """A page's WebSocket."""

    def __init__(self, port, path, origin=None):
        self.socket = socket.create_connection(("127.0.0.1", port), 5)
        self.socket.sendall((f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nOrigin: {origin or f'http://127.0.0.1:{port}'}\r\n"
                             "Upgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: a2V5\r\n\r\n").encode())
        self.reader = self.socket.makefile("rb")
        self.status = self.reader.readline().decode()
        while self.reader.readline().strip():
            pass

    def send(self, data, opcode=2):
        mask, size = os.urandom(4), len(data)
        head = bytes([0x80 | opcode, 0x80 | size]) if size < 126 else bytes([0x80 | opcode, 0xFE]) + struct.pack("!H", size)
        self.socket.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def receive(self):
        first, size = self.reader.read(2)
        if size == 126:
            [size] = struct.unpack("!H", self.reader.read(2))
        elif size == 127:
            [size] = struct.unpack("!Q", self.reader.read(8))
        return None if first & 15 == 8 else self.reader.read(size)

    def close(self):
        self.reader.close()
        self.socket.close()


class Transport(Client):
    """What transport.html does, without a browser."""

    def __init__(self, port, cloud, login_code=None):
        super().__init__(port, "/bridge/transport")
        self.cloud, self.login_code = cloud, login_code
        cloud.printer.listeners.append(self.pass_on)
        threading.Thread(target=self.run, daemon=True).start()

    def pass_on(self, text):
        self.tell(op="message", text=text)

    def tell(self, **message):
        try:
            self.send(json.dumps(message).encode(), 1)
        except OSError:
            pass

    def run(self):
        try:
            while data := self.receive():
                message = json.loads(data)
                if message["op"] == "connect":
                    self.attempt = message["attempt"]
                    if self.login_code:
                        self.tell(op="state", attempt=self.attempt, state="failed", code=self.login_code)
                    else:
                        self.tell(op="state", attempt=self.attempt, state="connected")
                elif message["op"] == "publish":
                    if self.cloud.printer.online:
                        self.cloud.printer.command(message["text"])
                    else:
                        self.tell(op="refused", id=message["id"], code=-11033)
        except (OSError, ValueError):
            pass

    def close(self):
        self.cloud.printer.listeners.remove(self.pass_on)
        self.socket.shutdown(2)
        super().close()


class PrinterPage(Client):
    """What Elegoo's printer page does over MQTT."""

    def __init__(self, port):
        super().__init__(port, "/mqtt")
        self.send(mqtt.packet(mqtt.CONNECT, mqtt.text("MQTT") + b"\x04\x02\x00\x3c" + mqtt.text("page")))
        assert self.packet() == (mqtt.CONNACK, 0, b"\x00\x00")
        for topic in ("api_status", "cli/register_response", "cli/api_response"):
            self.send(mqtt.packet(mqtt.SUBSCRIBE, b"\x00\x01" + mqtt.text(f"elegoo/{SERIAL}/{topic}") + b"\x01", 2))
            assert self.packet()[0] == mqtt.SUBACK
        self.publish("api_register", {"client_id": "cli", "request_id": "cli"})
        assert self.message() == (f"elegoo/{SERIAL}/cli/register_response", {"client_id": "cli", "error": "ok"})

    def packet(self):
        [found] = mqtt.split_packets(bytearray(self.receive()))
        return found

    def publish(self, topic, message):
        self.send(mqtt.packet(mqtt.PUBLISH, mqtt.text(f"elegoo/{SERIAL}/{topic}") + b"\x00\x07" + json.dumps(message).encode(), 2))
        assert self.packet() == (mqtt.PUBACK, 0, b"\x00\x07")

    def message(self):
        kind, _, body = self.packet()
        assert kind == mqtt.PUBLISH
        [size] = struct.unpack_from("!H", body)
        return body[2:2 + size].decode(), json.loads(body[2 + size:])

    def request(self, method, **params):
        self.publish("cli/api_request", {"id": 5, "method": method, "params": params})
        while True:
            topic, message = self.message()
            if topic.endswith("api_response"):
                assert (message["id"], message["method"]) == (5, method)
                return message["result"]


class BridgeTest(unittest.TestCase):
    signed_in = True

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        (self.folder / "page.html").write_text(PAGE, "utf-8")
        self.cloud = FakeCloud()
        self.addCleanup(self.cloud.server_close)
        self.addCleanup(self.cloud.shutdown)
        self.hosts, self.notices = [], []
        self.app = App(self.folder / "data", self.folder / "page.html", 0, self.cloud.connect, self.hosts.append,
                       lambda job: self.notices.append(job.stage))
        if self.signed_in:
            self.app.cloud.sign_in(SESSION)
        self.app.start()
        self.addCleanup(self.app.stop)
        self.port = eventually(lambda: self.app.port)
        self.printer = self.cloud.printer

    def transport(self, **options):
        page = Transport(self.port, self.cloud, **options)
        self.addCleanup(lambda: page.close() if page.pass_on in self.printer.listeners else None)
        eventually(lambda: self.app.link.has_page)
        return page

    def page(self):
        page = PrinterPage(self.port)
        self.addCleanup(page.close)
        return page

    def ask(self, method, path, body=None, **headers):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        try:
            connection.request(method, path, body, {k.replace("_", "-"): v for k, v in headers.items()})
            answer = connection.getresponse()
            return answer.status, answer.read(), answer.headers
        finally:
            connection.close()

    def upload(self, data=b"G28\n" * 1000, name="pieza de prueba.gcode", then_print=True, **headers):
        """The request OrcaSlicer's OctoPrint host sends."""
        mark = "------------------------d74496d66958873e"
        body = b"".join([
            f'--{mark}\r\nContent-Disposition: form-data; name="print"\r\n\r\n{str(then_print).lower()}\r\n'.encode(),
            f'--{mark}\r\nContent-Disposition: form-data; name="path"\r\n\r\n\r\n'.encode(),
            f'--{mark}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
            "Content-Type: application/octet-stream\r\n\r\n".encode(), data, f"\r\n--{mark}--\r\n".encode()])
        return self.ask("POST", "/api/files/local", body, X_Api_Key="", Content_Type=f"multipart/form-data; boundary={mark}", **headers)

    def finished(self):
        job = self.app.sender.job
        self.assertTrue(job.finished.wait(10), job.stage)
        return job


class Uploads(BridgeTest):
    def test_octoprint_check(self):
        status, body, _ = self.ask("GET", "/api/version")
        answer = json.loads(body)
        self.assertEqual(status, 200)
        self.assertIn("api", answer)
        self.assertTrue(answer["text"].startswith("OctoPrint"))

    def test_upload_and_print(self):
        self.transport()
        data = os.urandom(700_000) + b"\r\n--------------------------d7449 almost the boundary\r\n"
        status, body, _ = self.upload(data)
        self.assertEqual(status, 201, body)
        job = self.finished()
        self.assertEqual((job.stage, job.error), ("done", None))
        self.assertEqual(self.printer.files, {"pieza de prueba.gcode": data})
        self.assertEqual(self.hosts, ["storage.example"])
        start = next(m["params"] for m in self.printer.received if m["method"] == 1020)
        self.assertEqual(start, {"filename": "pieza de prueba.gcode", "storage_media": "local", "config": {
            "delay_video": False, "printer_check": False, "print_layout": "A", "bedlevel_force": False,
            "slot_map": [{"t": 0, "canvas_id": 0, "tray_id": 0}]}})
        self.assertEqual(list((self.folder / "data" / "outbox").iterdir()), [])

    def test_upload_only_does_not_print(self):
        self.transport()
        self.assertEqual(self.upload(then_print=False)[0], 201)
        self.assertEqual(self.finished().stage, "done")
        self.assertNotIn(1020, self.printer.methods())

    def test_without_canvas_there_is_no_slot_map(self):
        self.printer.canvas_connected = False
        self.transport()
        self.upload()
        self.assertEqual(self.finished().stage, "done")
        start = next(m["params"] for m in self.printer.received if m["method"] == 1020)
        self.assertEqual(start["config"], {"delay_video": False, "printer_check": False, "print_layout": "A"})

    def test_asks_which_filament_when_unsure(self):
        self.printer.color_map = [{"t": 0, "color": "#00FF00", "name": "PLA"}, {"t": 1, "color": "#FF0000", "name": "PETG"}]
        self.transport()
        self.upload()
        job = self.app.sender.job
        eventually(lambda: job.stage == "choosing")
        self.assertNotIn(1020, self.printer.methods())
        shown = json.loads(self.ask("GET", "/bridge/state", User_Agent="BBL-Slicer/v2 (dark) BBL-Language/es_ES")[1])["job"]
        self.assertEqual(shown["title"], "Elegí con qué filamento imprimir")
        self.assertEqual([t["tray_id"] for t in shown["trays"]], [0, 1, 2])  # The empty slot is not offered.
        self.assertEqual(self.ask("POST", "/bridge/job/answer", '{"trays":[1]}')[0], 409)
        self.assertEqual(self.ask("POST", "/bridge/job/answer", '{"trays":[1,2]}')[0], 200)
        self.assertEqual(self.finished().stage, "done")
        start = next(m["params"] for m in self.printer.received if m["method"] == 1020)
        self.assertEqual([s["tray_id"] for s in start["config"]["slot_map"]], [1, 2])

    def test_always_ask(self):
        self.ask("POST", "/bridge/settings", '{"always_ask":true,"bed_leveling":true}')
        self.transport()
        self.upload()
        eventually(lambda: self.app.sender.job.stage == "choosing")
        self.ask("POST", "/bridge/job/cancel", "{}")
        self.assertEqual(self.finished().stage, "cancelled")
        self.assertNotIn(1020, self.printer.methods())

    def test_failed_download_is_reported_at_once(self):
        self.printer.download_result = 3
        self.transport()
        self.upload()
        job = self.finished()
        self.assertEqual((job.stage, job.error.reason), ("failed", "download_failed"))
        self.assertNotIn(1020, self.printer.methods())

    def test_busy_printer_is_noticed_before_uploading(self):
        self.printer.status["machine_status"]["status"] = 2
        self.transport()
        self.upload()
        self.assertEqual(self.finished().error.reason, "printer_busy")
        self.assertEqual(self.cloud.stored, {})

    def test_offline_printer(self):
        self.printer.online = False
        self.transport()
        self.upload()
        self.assertEqual(self.finished().error.reason, "printer_offline")

    def test_storage_refusal(self):
        self.cloud.storage_status = 403
        self.transport()
        self.upload()
        self.assertEqual(self.finished().error.reason, "cloud_failed")

    def test_orca_shows_why_a_file_was_refused(self):
        status, body, _ = self.upload(name="pieza.3mf", User_Agent="x BBL-Language/es")
        self.assertEqual((status, body.decode()), (409, "La impresora solo acepta archivos .gcode."))
        self.assertEqual(list((self.folder / "data" / "outbox").iterdir()), [])

    def test_interrupted_upload_leaves_nothing(self):
        with socket.create_connection(("127.0.0.1", self.port)) as orca:
            orca.sendall(f"POST /api/files/local HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\nContent-Length: 999999\r\n"
                         "Content-Type: multipart/form-data; boundary=x\r\n\r\n--x\r\nContent-Disposition: form-data; "
                         'name="file"; filename="a.gcode"\r\n\r\n'.encode() + b"G28\n" * 100_000)
            eventually(lambda: list((self.folder / "data" / "outbox").iterdir()))
        eventually(lambda: not list((self.folder / "data" / "outbox").iterdir()))
        self.assertIsNone(self.app.sender.job)

    def test_upload_from_the_printer_page(self):
        self.transport()
        data = os.urandom(1_500_000)
        for start in (0, 1 << 20):
            part = data[start:start + (1 << 20)]
            status, body, _ = self.ask("PUT", "/upload", part, X_File_Name="mi%20pieza.gcode", X_File_MD5="m",
                                       Content_Range=f"bytes {start}-{start + len(part) - 1}/{len(data)}")
            self.assertEqual((status, json.loads(body)), (200, {"error_code": 0}))
        self.assertEqual(self.printer.files, {"mi pieza.gcode": data})


class PrinterPageTest(BridgeTest):
    def test_status_and_commands(self):
        self.transport()
        page = self.page()
        self.assertEqual(page.request(1001)["sn"], SERIAL)
        self.assertEqual(page.request(1002), self.printer.status)
        self.assertEqual(page.request(1029, power=1), {"error_code": 0})
        self.assertEqual(page.request(1002)["led"], {"status": 1})  # Not the copy from before the command.

    def test_heartbeat(self):
        page = self.page()
        page.publish("cli/api_request", {"id": 1, "type": "PING"})
        self.assertEqual(page.message()[1], {"type": "PONG"})

    def test_reports_reach_the_page_with_consecutive_numbers(self):
        self.transport()
        page = self.page()
        page.request(1002)
        self.printer.send({"id": 900, "method": 6000, "result": {"extruder": {"temperature": 60}}})
        topic, first = page.message()
        self.printer.send({"id": 950, "method": 6000, "result": {"extruder": {"temperature": 61}}})
        second = page.message()[1]
        self.assertEqual(topic, f"elegoo/{SERIAL}/api_status")
        self.assertEqual(first["result"], {"extruder": {"temperature": 60}})
        self.assertEqual(second["id"], first["id"] + 1)
        status = page.request(1002)
        self.assertEqual((status["extruder"]["temperature"], status["extruder"]["target"]), (61, 0))

    def test_polling_sends_only_what_changed(self):
        self.transport()
        page = self.page()
        page.request(1002)
        self.printer.status["heater_bed"]["target"] = 60
        self.app.poll_now.set()
        self.assertEqual(page.message()[1]["result"], {"heater_bed": {"target": 60, "temperature": 21}})

    def test_a_visible_page_is_kept_up_to_date(self):
        self.transport()
        page = self.page()
        page.request(1002)
        self.printer.status["led"]["status"] = 1
        self.ask("GET", "/bridge/state?visible")
        self.assertEqual(page.message()[1]["result"], {"led": {"status": 1}})
        self.printer.status["led"]["status"] = 0
        started = time.monotonic()
        self.assertEqual(page.message()[1]["result"], {"led": {"status": 0}})
        self.assertLess(time.monotonic() - started, 5)

    def test_changes_seen_by_another_request_also_reach_the_page(self):
        self.transport()
        page = self.page()
        page.request(1002)
        self.printer.status["led"]["status"] = 1
        self.app.printer.status(max_age=0)
        self.assertEqual(page.message()[1]["result"], {"led": {"status": 1}})

    def test_files_and_history_come_from_the_cloud(self):
        self.transport()
        self.printer.files = {f"{i}.gcode": b"x" * i for i in range(5)}
        page = self.page()
        files = page.request(1044, storage_media="local", offset=2, limit=2)
        self.assertEqual(files["file_list"][0]["create_time"], 1766600000)  # The page expects seconds.
        self.assertEqual((files["total"], [f["filename"] for f in files["file_list"]]), (5, ["2.gcode", "3.gcode"]))
        self.assertEqual(files["file_list"][0]["color_map"], self.printer.color_map)
        self.assertEqual(page.request(1036)["history_task_list"][0]["task_name"], "soporte.gcode")
        self.assertEqual(page.request(1038, list=["h1"]), {"error_code": 0})
        self.assertEqual(self.cloud.requests[-1][::2], ("DELETE", {"ids": "h1", "deviceCode": SERIAL}))

    def test_thumbnails_come_from_the_cloud(self):
        self.transport()
        self.printer.files = {"a.gcode": b"x"}
        page = self.page()

        def ask(name):
            return page.request(1045, storage_media="local", file_name=name)
        self.assertEqual(ask("a.gcode"), {"error_code": 0, "thumbnail": base64.b64encode(THUMBNAIL).decode()})
        self.assertEqual(ask("gone.gcode"), {"error_code": 0, "thumbnail": ""})
        self.cloud.has_thumbnails = False
        self.assertEqual(ask("a.gcode"), {"error_code": 0, "thumbnail": ""})

    def test_offline_printer_and_its_return(self):
        self.printer.online = False
        self.transport()
        page = self.page()
        status = page.request(1002)
        self.assertEqual(status["machine_status"]["status"], printer.OFFLINE)
        self.assertEqual((status["led"], status["print_status"]["filename"]), ({"status": 1}, ""))
        self.assertEqual(page.request(2005)["canvas_info"]["canvas_list"], [])
        self.assertEqual(page.request(1029, power=1), {"error_code": printer.UNAVAILABLE})
        state = json.loads(self.ask("GET", "/bridge/state")[1])
        self.assertIn("off or has no internet", state["problem"])
        self.printer.online = True
        self.app.poll_now.set()
        self.assertIsNone(page.receive())  # Closed, so that the page connects again and loads everything.
        self.assertEqual(json.loads(self.ask("GET", "/bridge/state")[1])["problem"], "")

    def test_another_app_took_the_connection(self):
        first = self.transport()
        page = self.page()
        page.request(1002)
        first.tell(op="state", attempt=first.attempt, state="failed", code="SAME_UID_LOGIN")
        eventually(lambda: self.app.link.state == "kicked")
        self.assertEqual(page.request(1029, power=1), {"error_code": printer.UNAVAILABLE})  # It does not fight back.
        self.assertTrue(json.loads(self.ask("GET", "/bridge/state")[1])["canReconnect"])
        self.assertEqual(self.ask("POST", "/bridge/reconnect", "{}")[0], 200)
        self.assertEqual(page.request(1029, power=1), {"error_code": 0})

    def test_a_refused_sign_in_is_not_repeated_by_every_request(self):
        first = self.transport(login_code="INVALID_TOKEN")
        page = self.page()
        for method in (1001, 1061, 2005):
            page.request(method)
        self.assertEqual(first.attempt, 1)
        self.assertIn("Cannot connect", json.loads(self.ask("GET", "/bridge/state")[1])["problem"])

    def test_a_second_page_takes_over(self):
        first = self.transport()
        page = self.page()
        self.assertEqual(page.request(1029, power=1), {"error_code": 0})
        self.transport()
        first.close()
        eventually(lambda: len(self.app.link._pages) == 1)
        self.assertEqual(page.request(1029, power=0), {"error_code": 0})


class Account(BridgeTest):
    signed_in = False

    def test_sign_in_and_out(self):
        status, _, headers = self.ask("GET", "/")
        self.assertEqual((status, headers["Location"]), (302, pages.SIGN_IN_PATH))
        self.assertEqual(self.upload()[0], 409)
        self.assertEqual(self.ask("POST", "/bridge/sign-in", json.dumps(SESSION))[0], 200)
        eventually(lambda: self.hosts == ["storage.example"])  # The permission is asked for now, not later.
        status, body, _ = self.ask("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(f'"serial": "{SERIAL}"'.encode(), body)
        self.assertNotIn(b"token-1", self.ask("GET", "/bridge/state")[1])
        saved = (self.folder / "data" / "session.bin").read_bytes()
        self.assertNotIn(b"token-1", saved + base64.b64decode(saved))
        self.assertEqual(store.Store(self.folder / "data").session["access_token"], "token-1")
        self.ask("POST", "/bridge/sign-out", "{}")
        self.assertFalse((self.folder / "data" / "session.bin").exists())

    def test_expired_token_is_renewed(self):
        self.app.cloud.sign_in({**SESSION, "accessToken": "old"})
        self.assertEqual(self.app.printer.serial, SERIAL)
        self.assertEqual(self.app.store.session["refresh_token"], "refresh-2")

    def test_ended_session_asks_to_sign_in(self):
        self.app.cloud.sign_in({**SESSION, "accessToken": "old"})
        self.cloud.refresh_works = False
        self.assertEqual(self.app.known_serial(), "")
        self.assertFalse(json.loads(self.ask("GET", "/bridge/state")[1])["signedIn"])


class Safety(BridgeTest):
    def test_other_web_sites_are_refused(self):
        self.assertEqual(self.ask("POST", "/bridge/job/cancel", "{}", Origin="https://evil.example")[0], 403)
        self.assertEqual(self.upload(Origin="null")[0], 403)
        self.assertEqual(self.ask("GET", "/bridge/state", Host="evil.example")[0], 403)  # DNS rebinding
        for path in ("/mqtt", "/bridge/transport"):
            client = Client(self.port, path, "https://evil.example")
            self.assertIn("403", client.status)
            client.close()

    def test_only_its_own_files_are_served(self):
        self.assertEqual(self.ask("GET", "/bridge/transport.html")[0], 200)
        for path in ("/bridge/../app.py", "/bridge/%2e%2e/app.py", "/bridge/x", "/etc"):
            self.assertEqual(self.ask("GET", path)[0], 404, path)

    def test_settings_are_checked(self):
        for wrong in ({"plate": "C"}, {"serial": "other"}, {"timelapse": 1}, {"unknown": True}):
            self.assertEqual(self.ask("POST", "/bridge/settings", json.dumps(wrong))[0], 400, wrong)


class Pieces(unittest.TestCase):
    def test_changed_printer_page_is_not_served_broken(self):
        self.assertNotIn("9001", pages.adapt_printer_page(PAGE))
        with self.assertRaises(pages.PageChanged):
            pages.adapt_printer_page(PAGE.replace(":9001", ":9002"))

    def test_the_installed_printer_page_can_be_adapted(self):
        path = Path(r"C:\Program Files\OrcaSlicer\resources\web\elegoolink\lan_service_web\index.html")
        if not path.exists():
            self.skipTest("OrcaSlicer is not installed")
        pages.adapt_printer_page(path.read_text("utf-8"))

    def test_matching_filaments(self):
        trays = [{"type": "PLA", "color": "#FFFFFF"}, {"type": "PLA", "color": "#101010"}, {"type": "PETG", "color": "#FF0000"}]
        tool = lambda name, color: {"t": 0, "name": name, "color": color}
        for tools, expected in (
            ([tool("PLA", "#000000")], ([1], True)),
            ([tool("PLA", "#000000"), tool("PLA", "0xFFFFFF")], ([1, 0], True)),
            ([tool("PLA", "#0000FF")], ([1], False)),  # The colour is not loaded.
            ([tool("ABS", "#FFFFFF")], ([None], False)),
            ([tool("PLA", "#000000"), tool("PLA", "#111111")], ([1, 1], False)),  # Two filaments, one slot.
            ([tool("PLA", "")], ([0], False)),
        ):
            self.assertEqual(jobs.match_trays(tools, trays), expected, tools)

    def test_packets_split_anywhere(self):
        data = mqtt.packet(mqtt.PUBLISH, b"x" * 300) + mqtt.packet(mqtt.PINGREQ, b"")
        buffer, found = bytearray(), []
        for byte in data:
            buffer.append(byte)
            found += mqtt.split_packets(buffer)
        self.assertEqual(found, [(mqtt.PUBLISH, 0, b"x" * 300), (mqtt.PINGREQ, 0, b"")])

    def test_cut_off_answer_does_not_wait_for_the_timeout(self):
        link = Link(dict, None)
        link._pending[42] = waiting = {"method": 1045}
        link._from_printer('{"id": 42, "method": 1045, "result": {"thumbnail": "iVBOR')
        self.assertIsInstance(waiting["error"], LinkError)

    def test_every_text_has_both_languages(self):
        from elegoo_cloud_bridge.texts import TEXTS
        for key, texts in TEXTS.items():
            self.assertEqual(len(texts), 2, key)


if __name__ == "__main__":
    unittest.main()
