"""Elegoo's real printer page, talking through the plugin to a pretend printer: http://127.0.0.1:47891

--signed-out starts at Elegoo's real sign-in page, to look at it only.
--real-sdk uses Agora's SDK. The sign-in is made up, so its server has to refuse it.
"""

import logging
import shutil
import sys
import tempfile
import threading
from pathlib import Path

HERE = Path(__file__).parent
sys.path[:0] = [str(HERE.parent / "src"), str(HERE)]

from elegoo_cloud_bridge import cloud as cloud_module, pages, server
from elegoo_cloud_bridge.app import App
from fake_elegoo import USER, FakeCloud

PAGE = Path(r"C:\Program Files\OrcaSlicer\resources\web\elegoolink\lan_service_web\index.html")

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
fake = FakeCloud(pace=1.5)
fake.printer.files = {"soporte.gcode": b"G28\n" * 5000, "caja con tapa.gcode": b"G28\n" * 90000}
fake.printer.color_maps = {"dos colores.gcode": [{"t": 0, "color": "#00B140", "name": "PLA"}, {"t": 1, "color": "#FF0000", "name": "PETG"}]}

with tempfile.TemporaryDirectory() as folder:
    web = Path(folder) / "web"
    shutil.copytree(server.WEB, web)
    script = (HERE / "fake-rtm.js").read_text("utf-8").replace("FAKE_PORT", str(fake.server_port))
    if "--real-sdk" not in sys.argv:
        (web / "agora-rtm.js").write_text(script, "utf-8")
    server.WEB = web

    def connect(host, port=443, timeout=20):
        return (cloud_module.open_https if host == pages.SIGN_IN_HOST else fake.connect)(host, port, timeout)

    app = App(Path(folder) / "data", PAGE, 47891, connect,
              lambda host: logging.info("would ask OrcaSlicer to allow %s", host),
              lambda job: logging.info("notice: %s %s", job.name, job.stage))
    if "--signed-out" not in sys.argv:
        app.cloud.sign_in({"accessToken": fake.token, "refreshToken": "r", "userId": USER, "nickname": "Prueba"})
    app.start()
    threading.Event().wait()
