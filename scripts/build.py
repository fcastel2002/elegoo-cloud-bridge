"""Builds dist/elegoocloudbridge-<version>-py3-none-any.whl, the file to install in OrcaSlicer.

A wheel is a zip with a few text files. Writing it here needs no tools beyond Python, and keeps those files with the
LF line endings OrcaSlicer expects.
"""

import base64
import hashlib
import io
import re
import tarfile
import tomllib
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "src" / "elegoo_cloud_bridge"
SDK = PACKAGE / "web" / "agora-rtm.js"
SDK_URL = "https://registry.npmjs.org/agora-rtm/-/agora-rtm-2.3.0.tgz"
SDK_SHA512 = "eistl/thwgyCCqtMg11pOAXnNkrEG3c+Zcl2o+Kry/dP3+4U2Qx/YpQwSkE+LtWP5jk7S6m8BeNJpGsjOf+VCQ=="
SDK_FILE_SHA256 = "8b3935e77140a54f3eb0bf0a9bdd81be2c533379ede7c8d2bd103ec65b0445d8"


def fetch_sdk() -> None:
    if not SDK.exists():
        with urllib.request.urlopen(SDK_URL, timeout=60) as response:
            package = response.read()
        if base64.b64encode(hashlib.sha512(package).digest()).decode() != SDK_SHA512:
            raise SystemExit("The downloaded Agora SDK is not the expected one.")
        with tarfile.open(fileobj=io.BytesIO(package)) as archive:
            SDK.write_bytes(archive.extractfile("package/agora-rtm.js").read())
    if hashlib.sha256(SDK.read_bytes()).hexdigest() != SDK_FILE_SHA256:
        raise SystemExit(f"{SDK} was changed. Delete it to download it again.")


def main() -> None:
    fetch_sdk()
    project = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]
    name, version = re.sub(r"[-_.]+", "_", project["name"]).lower(), project["version"]
    info = f"{name}-{version}.dist-info"
    files = {path.relative_to(ROOT / "src").as_posix(): path.read_bytes()
             for path in sorted(PACKAGE.rglob("*")) if path.is_file() and "__pycache__" not in path.parts}
    files[f"{info}/METADATA"] = (
        f"Metadata-Version: 2.1\nName: {project['name']}\nVersion: {version}\nSummary: {project['description']}\n"
        f"Requires-Python: {project['requires-python']}\n").encode()
    files[f"{info}/WHEEL"] = b"Wheel-Version: 1.0\nGenerator: build.py\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
    files[f"{info}/top_level.txt"] = b"elegoo_cloud_bridge\n"
    record = "".join(f"{path},sha256={base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b'=').decode()},{len(data)}\n"
                     for path, data in files.items())
    files[f"{info}/RECORD"] = (record + f"{info}/RECORD,,\n").encode()

    target = ROOT / "dist" / f"{name}-{version}-py3-none-any.whl"
    target.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as wheel:
        for path, data in files.items():
            wheel.writestr(zipfile.ZipInfo(path, (2026, 1, 1, 0, 0, 0)), data, zipfile.ZIP_DEFLATED)
    print(target, target.stat().st_size, "bytes")


if __name__ == "__main__":
    main()
