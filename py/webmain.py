"""MPC60 Studio, web version: the Studio's own request handler, called straight from the
browser (no server). Runs in Pyodide, inside the page's engine worker."""
import json
import os
import urllib.parse
from pathlib import Path

os.environ["MPC60_DATA"] = "/data"
import mpc60_studio as ms  # noqa: E402

CARD = Path("/cardfs/HD0.ISO")
ms.UNDO_DIR = Path("/tmp/undo")
ms.default_image = lambda: ""
ms.last_card = lambda: ""
ms.card_images = lambda: []
ms.PLATFORM = "web"


class WebH(ms.H):
    def __init__(self):  # no socket
        self.out = (500, "text/plain", b"")
        self.headers = {}

    def send(self, code, body, ctype):
        self.out = (code, ctype, bytes(body))

    def body(self):
        return self._body


def handle(method: str, path: str, body) -> tuple:
    h = WebH()
    h.path = path
    h._body = bytes(body) if body is not None else b""
    u = urllib.parse.urlparse(path)
    q = urllib.parse.parse_qs(u.query)
    if u.path == "/api/web_file":            # a file of a partition, as it is (for downloads)
        try:
            return (200, "application/octet-stream", ms.ST.img.read(q["part"][0], q["name"][0]))
        except Exception as ex:  # noqa: BLE001
            h.js({"error": str(ex)}, 400)
            return h.out
    (h.do_GET if method == "GET" else h.do_POST)()
    if u.path == "/api/state" and h.out[0] == 200:       # the picked file's name, not the engine's path
        d = json.loads(h.out[2])
        if d.get("image"):
            d["image"] = NAME or "HD0.ISO"
        d["web"] = True
        h.out = (200, h.out[1], json.dumps(d).encode())
    return h.out


NAME = ""


def mount(name: str = "") -> None:
    """A disk image was picked: open it (its partitions are read once)."""
    global NAME
    NAME = name
    handle("POST", "/api/open", ('{"path": "%s"}' % CARD).encode())


def tick() -> None:
    ms.ST.save_session()


ms.ST.load_recover()


def remember(path: str) -> None:
    """The User Library's last folder, to come back to it next time."""
    d = ms.pc_prefs()
    d["last"] = path
    ms.pc_prefs_save(d)
