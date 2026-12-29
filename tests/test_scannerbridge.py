"""The bridge against a pretend Google Drive and a pretend scanner."""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import io
import json
import re
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import requests
from PIL import Image
from scansnap.core.errors import FeedError
from scansnap.core.model import Sheet

from scannerbridge import drive as drive_mod
from scannerbridge import scans as scans_mod
from scannerbridge.drive import FOLDER, SCOPE, Drive, file_path
from scannerbridge.front import caddyfile
from scannerbridge.scans import Scans
from scannerbridge.store import Store
from scannerbridge.web import App, hash_password, is_lan, is_local_name, serve

NOW = dt.datetime(2026, 12, 29, 9, 5, 7)


def jpeg(color: str = "gray") -> bytes:
    b = io.BytesIO()
    Image.new("RGB", (300, 400), color).save(b, "JPEG")
    return b.getvalue()


class Google:
    """As much of Google as the bridge uses. ``fail`` holds what goes wrong."""

    def __init__(self):
        # As with drive.file: what others have made, even "My Drive" itself, does not exist for the bridge
        self.files = {"F": {"id": "F", "name": "Scans", "mimeType": FOLDER, "parents": ["root"]}}
        self.fail: set[str] = set()
        self.free = 10 << 30
        self.ids = 0
        self.sessions: dict[str, dict] = {}
        google = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_a): ...

            def reply(self, status, data, **headers):
                body = json.dumps(data).encode()
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def run(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                url = urllib.parse.urlsplit(self.path)
                q = dict(urllib.parse.parse_qsl(url.query))
                google.handle(self, self.command, url.path, q, body)

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = run

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def error(self, h, status, reason="", message="no"):
        h.reply(status, {"error": {"message": message, "errors": [{"reason": reason}]}})

    def handle(self, h, method, path, q, body):
        if path == "/token":
            if "revoked" in self.fail:
                return h.reply(400, {"error": "invalid_grant"})
            return h.reply(200, {"access_token": "A", "expires_in": 3600, "refresh_token": "R",
                                 "scope": SCOPE + (" " + SCOPE.removesuffix(".file")) * ("wide" in self.fail)})
        if h.headers.get("Authorization") != "Bearer A":
            return self.error(h, 401)
        if path == "/drive/v3/about":
            return h.reply(200, {"user": {"emailAddress": "someone@example.com"},
                                 "storageQuota": {"limit": str(100 << 30), "usage": str((100 << 30) - self.free)}})
        if path == "/drive/v3/files/generateIds":
            self.ids += 1
            return h.reply(200, {"ids": [f"id{self.ids}"]})
        if path == "/drive/v3/drives":
            return h.reply(200, {"drives": []})
        if path == "/drive/v3/files" and method == "GET":
            parent = re.search(r"'([^']+)' in parents", q["q"])
            name = re.search(r"name = '((?:[^'\\]|\\.)*)'", q["q"])
            hits = [f for f in self.files.values() if parent[1] in f.get("parents", []) and not f.get("trashed")
                    and (not name or f["name"] == re.sub(r"\\(.)", r"\1", name[1]))
                    and ("mimeType" not in q["q"] or f["mimeType"] == FOLDER)]
            return h.reply(200, {"files": hits})
        if path == "/drive/v3/files" and method == "POST":
            self.ids += 1
            new = {"parents": ["root"]} | json.loads(body) | {"id": f"dir{self.ids}"}
            self.files[new["id"]] = new
            return h.reply(200, new)
        if path == "/upload/drive/v3/files":
            meta = json.loads(body)
            if "no-session" in self.fail:
                return self.error(h, 403, "storageQuotaExceeded")
            if meta["id"] in self.files:
                return self.error(h, 409)
            if meta["parents"][0] not in self.files:
                return self.error(h, 404)
            self.sessions[meta["id"]] = meta
            return h.reply(200, {}, Location=f"{self.url}/session/{meta['id']}")
        if path.startswith("/session/"):
            if "upload" in self.fail:
                return self.error(h, 500)
            data = body[:-1] if "damage" in self.fail else body
            self.fail.discard("damage")
            f = self.sessions[path.split("/")[-1]] | {
                "md5Checksum": hashlib.md5(data).hexdigest(), "size": str(len(data)), "content": data.decode("latin1"),
                "webViewLink": "https://drive.example/x"}
            self.files[f["id"]] = f
            if "lost-reply" in self.fail:
                self.fail.discard("lost-reply")
                return self.error(h, 500)
            return h.reply(200, {"id": f["id"]})
        fid = path.split("/")[-1]
        if fid not in self.files:
            return self.error(h, 404)
        if method == "DELETE":
            del self.files[fid]
        if method == "PATCH":
            self.files[fid] |= json.loads(body)
        f = self.files.get(fid, {})
        return h.reply(200, {"capabilities": {"canAddChildren": "read-only" not in self.fail}} | f)

    def pdfs(self):
        return [f for f in self.files.values() if f["mimeType"] == "application/pdf"]


class Scanner:
    info = None
    ip = "127.0.0.1"

    def __init__(self):
        self.paper: bool | None = True
        self.scanned = 0
        self.sheets: list = [Sheet(jpeg(), jpeg("white"), None)] * 2

    connected = False
    ident = None

    def connect(self): ...
    def disconnect(self): ...

    def paper_loaded(self):
        return self.paper

    def scan(self, settings, *, whiten=False):
        self.scanned += 1
        for s in self.sheets:
            if isinstance(s, Exception):
                raise s
            yield s


@pytest.fixture
def world(tmp_path, monkeypatch):
    google = Google()
    monkeypatch.setattr(drive_mod, "API", google.url)
    monkeypatch.setattr(drive_mod, "TOKEN_URL", google.url + "/token")
    store = Store(tmp_path)
    store.update(client_id="c.apps.googleusercontent.com", client_secret="s", refresh_token="R",
                 folder_id="F", folder_name="Scans", save_path="{year}/{month}/Scan's {date}")
    scans = Scans(store, Drive(store, "https://scanner.example/oauth/callback"), Scanner())
    scans.google = google
    yield scans
    google.server.shutdown()


def press(scans):
    scans.escl._busy.acquire()
    scans._button()
    scans.upload_all()
    return scans.store.history()[0]


def test_the_button_saves_a_pdf(world):
    entry = press(world)
    assert (entry["state"], entry["pages"]) == ("saved", 4), entry
    [f] = world.google.pdfs()
    assert entry["path"].startswith("Scans/20") and f["name"].startswith("Scan's 20")
    assert world.google.files[world.google.files[f["parents"][0]]["parents"][0]]["parents"] == ["F"]
    assert f["content"].startswith("%PDF") and f["content"].count("/Type /Page ") == 4
    assert world.pending() == 0 and not world.escl.busy and not list(world.store.spool.iterdir())


def test_a_second_scan_gets_its_own_name_and_the_same_folder(world):
    press(world), press(world)
    a, b = (f for f in world.google.pdfs())
    assert a["parents"] == b["parents"] and b["name"] == a["name"][:-4] + " (2).pdf"


@pytest.mark.parametrize("fail, say", [
    ("revoked", "Connect Google Drive again"), ("read-only", "can't add files"), ("no-session", "is full"),
    ("trash", "in the trash"), ("gone", "is gone"), ("quota", "almost full"), ("offline", "can't be reached"),
    ("no-folder", "No Google Drive folder"), ("not-connected", "not connected"),
])
def test_nothing_is_scanned_when_it_could_not_be_saved(world, monkeypatch, fail, say):
    g = world.google
    g.fail.add(fail)
    if fail == "trash":
        g.files["F"]["trashed"] = True
    elif fail == "gone":
        del g.files["F"]
    elif fail == "quota":
        g.free = 100 << 20
    elif fail == "offline":
        monkeypatch.setattr(drive_mod, "API", "http://127.0.0.1:1")
    elif fail == "no-folder":
        world.store.update(folder_id="")
    elif fail == "not-connected":
        world.store.update(refresh_token="")
    entry = press(world)
    assert entry["state"] == "refused" and say in entry["text"], entry
    assert world.device.scanned == 0 and not world.drive_ok and not world.escl.busy


def test_no_paper_makes_no_folders(world):
    world.device.paper = False
    assert press(world)["state"] == "refused"
    assert world.device.scanned == 0 and len(world.google.files) == 1


def test_an_upload_that_fails_is_tried_again_until_it_works(world):
    world.google.fail.add("upload")
    assert press(world)["state"] == "waiting" and world.pending() == 1
    world.google.fail.clear()
    again = Scans(world.store, world.drive, world.device)  # also after a restart
    again.upload_all()
    assert world.store.history()[0]["state"] == "saved" and world.pending() == 0 and len(world.google.pdfs()) == 1


@pytest.mark.parametrize("fail", ["lost-reply", "damage"])
def test_one_whole_pdf_in_the_end(world, fail):
    world.google.fail.add(fail)
    assert press(world)["state"] == "waiting"
    world.upload_all()
    assert world.store.history()[0]["state"] == "saved" and len(world.google.pdfs()) == 1


def test_a_folder_deleted_during_the_scan(world):
    scan = world.device.scan

    def deleting(settings, **k):
        yield from scan(settings)
        for i in [i for i in world.google.files if i.startswith("dir")]:
            del world.google.files[i]
        world.google.sessions.clear()
        world.google.fail.add("upload")

    world.device.scan = deleting
    assert press(world)["state"] == "waiting"
    world.google.fail.clear()
    world.upload_all()
    assert world.store.history()[0]["state"] == "saved" and len(world.google.pdfs()) == 1


def test_a_jam_keeps_the_pages_before_it(world):
    world.device.sheets = [Sheet(jpeg(), None, None), FeedError("paper jam")]
    entry = press(world)
    assert entry["state"] == "incomplete" and "paper jam" in entry["text"] and entry["pages"] == 1
    assert world.google.pdfs()[0]["name"].endswith(" (incomplete).pdf")


def test_blank_pages_are_left_out_if_wanted(world):
    ink = Image.new("RGB", (300, 400), "white")
    ink.paste("black", (100, 100, 200, 200))
    b = io.BytesIO()
    ink.save(b, "JPEG")
    world.device.sheets = [Sheet(b.getvalue(), jpeg("white"), None)]
    world.store.update(skip_blank=True)
    assert press(world)["pages"] == 1


def test_save_paths():
    assert file_path("a/{year}-{month}/Scan {time}", NOW) == ["a", "2026-12", "Scan 09.05.07.pdf"]
    for bad in ("", "/", "a//b", "../x", "{nope}", "x}", "a\\b", ".pdf"):
        with pytest.raises(ValueError):
            file_path(bad, NOW)


def test_lan_addresses():
    assert all(map(is_lan, ("192.168.1.7", "10.1.2.3", "::ffff:192.168.1.7", "fd00::1", "fe80::1%eth0")))
    assert not any(map(is_lan, ("8.8.8.8", "100.64.0.1", "172.32.0.1", "2001:db8::1", "::ffff:8.8.8.8", "", "x")))


@pytest.fixture
def page(world):
    server = serve(App(world, "scanner.example.com"), port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    def ask(method, path, ip="192.168.1.7", data=None, **headers):
        return requests.request(method, base + path, json=data, headers={"X-Client-Ip": ip} | headers,
                                allow_redirects=False, timeout=5)

    yield ask
    server.shutdown()


def test_who_may_open_the_page(world, page):
    basic = {"Authorization": "Basic " + base64.b64encode(b"x:long enough").decode()}
    wrong = {"Authorization": "Basic " + base64.b64encode(b"x:wrong").decode()}
    assert page("GET", "/").status_code == 200
    assert page("GET", "/", "8.8.8.8", **basic).status_code == 403  # no password is set
    assert page("GET", "/", "").status_code == 403
    world.store.update(password=hash_password("long enough"))
    assert page("GET", "/", "8.8.8.8").status_code == 401
    assert page("GET", "/", "8.8.8.8", **wrong).status_code == 401
    assert page("GET", "/api/state", "8.8.8.8", **basic).status_code == 200
    assert page("GET", "/", **{"X-Was-Forwarded": "8.8.8.8"}).status_code == 401  # through another proxy in the LAN
    assert page("POST", "/api/scan", "8.8.8.8", {}, **{"X-Scanner": "1"}).status_code == 401


def test_settings_and_secrets(world, page):
    ok = {"X-Scanner": "1"}
    assert page("POST", "/api/scan", data={}).status_code == 403  # another website
    assert page("POST", "/api/settings", data={"dpi": 1}, **ok).status_code == 400
    assert page("POST", "/api/settings", data={"save_path": "../x"}, **ok).status_code == 400
    page("POST", "/api/settings", data={"folder_id": "nope"}, **ok)
    assert world.store["folder_id"] == "F"  # only Google's page and "Create folder" change it
    world.store.update(client_secret="VERYSECRET", refresh_token="ALSOSECRET", password=hash_password("long enough"))
    r = page("POST", "/api/settings", data={"dpi": 600, "duplex": False}, **ok)
    assert r.json()["settings"]["dpi"] == 600 and world.store["duplex"] is False
    assert not re.search("SECRET|" + world.store["password"], r.text)
    r = page("POST", "/api/new-folder", data={"name": "Post"}, **ok).json()
    assert r["settings"]["folder_name"] == "Post" and r["drive"]["ok"]
    assert not world.google.pdfs()  # the check leaves nothing behind
    assert (world.store.folder / "settings.json").stat().st_mode & 0o777 == 0o600


def test_signing_in(world, page):
    ok = {"X-Scanner": "1"}
    world.store.update(refresh_token="")
    url = page("POST", "/api/login", data={}, **ok).json()["url"]
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
    assert q["redirect_uri"] == "https://scanner.example/oauth/callback"
    assert q["scope"] == "https://www.googleapis.com/auth/drive.file" and "include_granted_scopes" not in q
    world.google.fail.add("wide")
    wide = page("POST", "/api/login", data={}, **ok).json()["url"]
    state = dict(urllib.parse.parse_qsl(wide))["state"]
    assert page("GET", f"/oauth/callback?state={state}&code=x").status_code == 400 and not world.store["refresh_token"]
    world.google.fail.clear()
    assert page("GET", "/oauth/callback?state=forged&code=x").status_code == 400 and not world.store["refresh_token"]
    assert page("GET", f"/oauth/callback?state={q['state']}&code=x").status_code == 303
    assert world.store["refresh_token"] == "R" and world.store["account"] == "someone@example.com"
    assert page("GET", f"/oauth/callback?state={q['state']}&code=x").status_code == 400  # only once


def test_choosing_a_folder_on_googles_page(world, page):
    ok = {"X-Scanner": "1"}

    def pick(file):
        url = page("POST", "/api/pick", data={}, **ok).json()["url"]
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        assert (q["trigger_onepick"], q["allow_folder_selection"], q["scope"]) == ("true", "true", SCOPE)
        return page("GET", f"/oauth/callback?state={q['state']}&code=x&picked_file_ids={file}").status_code

    world.google.files["N"] = {"id": "N", "name": "Post", "mimeType": FOLDER, "parents": ["root"]}
    world.google.files["T"] = {"id": "T", "name": "Text", "mimeType": "text/plain", "parents": ["root"]}
    world.store.update(refresh_token="", folder_id="", folder_name="")  # the first time, all in one go
    assert pick("N") == 303 and world.store["folder_name"] == "Post" and world.drive_ok
    assert world.store["refresh_token"] == "R" and press(world)["state"] == "saved"
    assert pick("T") == 400 and pick("gone") == 400 and pick("") == 303 and world.store["folder_id"] == "N"
    world.google.fail.add("no-session")  # the folder can be seen, but Google takes no file for it
    world.check_drive()
    assert not world.drive_ok


def test_scanner_that_is_off_and_busy(world, page):
    ok = {"X-Scanner": "1"}
    assert page("POST", "/api/scan", data={}, **ok).status_code == 400  # not connected yet
    world.escl._busy.acquire()
    world.button()  # a computer is scanning
    time.sleep(0.05)
    assert world.device.scanned == 0 and not world.store.history()


def test_names_of_the_bridge():
    for good in ("192.168.1.5", "192.168.1.5:8000", "[fd00::1]:80", "scanner", "scanner.local", "Scan.example.com:443"):
        assert is_local_name(good, "scan.example.com"), good
    for bad in ("", "evil.example", "scan.example.com.evil.example", "192.168.1.5.evil.example"):
        assert not is_local_name(bad, "scan.example.com"), bad
    assert not is_local_name("evil.example", "")


def test_another_name_is_refused(page):
    assert page("GET", "/", Host="evil.example").status_code == 403
    assert page("GET", "/healthz", Host="x", ip="").status_code == 200


def test_without_a_domain(world):
    world.drive.redirect = "http://localhost:8199/oauth/callback"
    world.store.update(refresh_token="", password=hash_password("long enough"))
    app = App(world)
    basic = "Basic " + base64.b64encode(b"x:long enough").decode()
    assert app.allowed("192.168.1.7", False, "") and not app.allowed("8.8.8.8", False, basic)  # it is not encrypted
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(app.post("/api/pick", {})["url"]).query))
    assert q["redirect_uri"] == world.drive.redirect
    pasted = f" http://localhost:8199/oauth/callback?picked_file_ids=F&state={q['state']}&code=x\n"
    assert app.post("/api/callback", {"address": pasted})["drive"]["ok"]


def test_the_scanner_is_found_and_followed(world, monkeypatch):
    class Found:
        def __init__(self, ip):
            self.ip = ip

    there = []
    monkeypatch.setattr(scans_mod, "discover", lambda _mac, timeout: [Found(ip) for ip in there])
    world.device.ip = ""
    with pytest.raises(ConnectionError, match="No ScanSnap iX500 found"):
        world._find()
    there[:] = ["192.0.2.5"]
    world._find()
    assert world.device.ip == "192.0.2.5"
    there[:] = []  # it may only have missed the question
    world._find()
    assert world.device.ip == "192.0.2.5"
    there[:] = ["192.0.2.9"]
    world._find()
    assert world.device.ip == "192.0.2.9"


def test_caddyfile():
    plain = caddyfile("", 80, 443, "127.0.0.1:1", "/w", None)
    assert "http://:80 {" in plain and "tls" not in plain
    own = caddyfile("a.example", 8080, 8443, "127.0.0.1:1", "/w", None)
    assert "tls internal" in own and "redir https://a.example:8443{uri}" in own and "https://a.example:8443 {" in own
    assert "tls /c /k" in caddyfile("a.example", 80, 443, "127.0.0.1:1", "/w", ("/c", "/k"))
