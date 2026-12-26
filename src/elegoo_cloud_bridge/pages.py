"""The two Elegoo pages the plugin shows, adapted while they are served. Neither is shipped with the plugin.

* The printer page comes with OrcaSlicer (resources/web/elegoolink). It is the build for LAN mode, so its
  addresses are pointed at this server and its built-in cloud camera is switched on.
* The sign-in page is Elegoo's own, from account.elegoo.com. It sends the password straight to Elegoo; the plugin
  only receives the session, through the same call the page uses inside ElegooSlicer.
"""

import json
import re
import threading

from .cloud import USER_AGENT, open_https

SIGN_IN_HOST = "account.elegoo.com"
SIGN_IN_PATH = "/account/slicer-login?region=global&theme=dark"
SIGN_IN_PREFIXES = ("/account/", "/assets/", "/icons/")
MAX_ASSET = 8 * 1024 * 1024

# (what to find, what to put there, how many times it has to be there)
PRINTER_PAGE_CHANGES = (
    (r"`ws://\$\{[\w$]+\.ip\}:9001`", "`ws://${location.host}/mqtt`", 1),
    (r"`http://\$\{[\w$]+\.ip\}:\$\{[\w$]+\}`", "location.origin", 2),
    (r'"false"\.toLowerCase\(\)==="true"', "!0", 2),
    (r"window\.wx\b", "window.__elegooCloud", 3),
)


class PageChanged(Exception):
    """OrcaSlicer's copy of the printer page is not the one this plugin knows how to adapt."""


def adapt_printer_page(html: str) -> str:
    for pattern, replacement, expected in PRINTER_PAGE_CHANGES:
        html, count = re.subn(pattern, lambda _: replacement, html)
        if count != expected:
            raise PageChanged(f"{pattern}: found {count}, expected {expected}")
    if "<head>" not in html:
        raise PageChanged("no <head>")
    return html


def with_scripts(html: str, page: dict, *sources: str) -> str:
    """Put the page's parameters and the plugin's scripts before everything else in <head>."""
    data = json.dumps(page).replace("<", "\\u003c")
    scripts = f'<script id="elegoo-cloud-page" type="application/json">{data}</script>'
    scripts += "".join(f'<script src="{source}"></script>' for source in sources)
    return html.replace("<head>", "<head>" + scripts, 1)


class SignInPage:
    """Read-only copies of Elegoo's sign-in page and its static files."""

    def __init__(self, connect=open_https):
        self._connect = connect
        self._lock = threading.Lock()
        self._assets = {}

    def get(self, path: str) -> tuple[int, str, bytes]:
        with self._lock:
            if path in self._assets:
                return self._assets[path]
        connection = self._connect(SIGN_IN_HOST)
        try:
            connection.request("GET", path, headers={"User-Agent": USER_AGENT})
            response = connection.getresponse()
            body = response.read(MAX_ASSET)
            kind = response.getheader("Content-Type") or "application/octet-stream"
            status = response.status
        finally:
            connection.close()
        if "html" in kind:
            html = body.decode("utf-8")
            body = with_scripts(html, {"signIn": True}, "/bridge/ipc.js").encode("utf-8")
        elif "javascript" in kind:
            body = body.replace(b"window.wx", b"window.__elegooCloud")
        answer = (status, kind, body)
        if status == 200 and path.startswith("/assets/"):
            with self._lock:
                self._assets[path] = answer  # Their names change with their contents.
        return answer
