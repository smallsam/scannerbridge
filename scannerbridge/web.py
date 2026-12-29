"""The web page. Caddy stands in front of it (front.py) and passes on the visitor's address."""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import ipaddress
import json
import secrets
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .drive import DriveError, file_path
from .scans import Scans, log, now

LAN = [ipaddress.ip_network(n) for n in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8", "169.254.0.0/16", "fc00::/7", "fe80::/10", "::1/128"
)]
PAGE = Path(__file__).with_name("page.html")
CSP = "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; img-src data:; " \
      "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"


def is_lan(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address.split("%")[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return any(ip in net for net in LAN)


def is_local_name(host: str, domain: str) -> bool:
    """Whether the browser asked for the bridge by a name that can only be the bridge's. Otherwise any website could
    have its own name lead to the bridge, and use the page through a visitor's browser (DNS rebinding)."""
    name = host.lower().rsplit(":", 1)[0] if not host.endswith("]") else host
    name = name.strip("[]").rstrip(".")
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        return bool(name) and (name == domain.lower() or "." not in name or name.endswith(
            (".local", ".lan", ".home.arpa", ".internal")
        ))


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    return salt.hex() + ":" + hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1).hex()


class Problem(Exception):
    """A mistake in what was entered."""


class App:
    def __init__(self, scans: Scans, domain: str = ""):
        """Without a ``domain`` there is no https, and then nobody from outside gets in, as anyone could read along."""
        self.domain = domain
        self.scans, self.store, self.drive = scans, scans.store, scans.drive
        self._password_lock = threading.Lock()  # one guess at a time

    def allowed(self, client: str, forwarded: bool, authorization: str) -> bool:
        """``forwarded``: another proxy sent it, so the address is not the visitor's."""
        if is_lan(client) and not forwarded:
            return True
        saved = self.store["password"]
        if not self.domain or not saved or not authorization.startswith("Basic "):
            return False
        try:
            password = base64.b64decode(authorization[6:]).decode().split(":", 1)[1]
        except (ValueError, IndexError):
            return False
        with self._password_lock:
            if hmac.compare_digest(hash_password(password, bytes.fromhex(saved.split(":")[0])), saved):
                return True
            time.sleep(1)
            return False

    def state(self) -> dict[str, Any]:
        s, store = self.scans, self.store
        settings = {k: store[k] for k in (
            "client_id", "account", "folder_id", "folder_name", "save_path", "mode", "dpi", "duplex", "skip_blank"
        )}
        return {
            "scanner": {"ok": not s.scanner_error, "text": s.scanner_error, "paper": s.device.paper_loaded(),
                        "busy": s.escl.busy, "activity": s.activity},
            "drive": {"ok": s.drive_ok, "text": s.drive_text, "checked": s.drive_checked,
                      "connected": bool(store["refresh_token"]), "redirect": self.drive.redirect},
            "settings": settings,
            "has_secret": bool(store["client_secret"]), "has_password": bool(store["password"]),
            "https": bool(self.domain), "pending": s.pending(), "history": store.history(),
        }

    def preview(self, data: dict[str, Any]) -> dict[str, Any]:
        try:
            return {"path": "/".join(file_path(str(data.get("save_path", "")), now()))}
        except ValueError as e:
            raise Problem(str(e)) from e

    def save(self, data: dict[str, Any]) -> dict[str, Any]:
        new: dict[str, Any] = {}
        if "save_path" in data:
            self.preview(data)
            new["save_path"] = str(data["save_path"]).strip()
        for key, choices in (("mode", ("color", "gray")), ("dpi", (150, 200, 300, 600)),
                             ("duplex", (True, False)), ("skip_blank", (True, False))):
            if key in data:
                if data[key] not in choices:
                    raise Problem(f"{key}: not possible")
                new[key] = data[key]
        if "password" in data:
            password = str(data["password"])
            if password and len(password) < 10:
                raise Problem("The password needs at least 10 characters")
            new["password"] = hash_password(password) if password else ""
        if "client_id" in data:
            client, secret = str(data["client_id"]).strip(), str(data.get("client_secret") or "").strip()
            if not client.endswith(".apps.googleusercontent.com"):
                raise Problem("The client ID ends in .apps.googleusercontent.com")
            if not secret and (client != self.store["client_id"] or not self.store["client_secret"]):
                raise Problem("Enter the client secret as well")
            if client != self.store["client_id"]:
                self.drive.disconnect()  # that access belongs to the old client ID
            new |= {"client_id": client} | ({"client_secret": secret} if secret else {})
        self.store.update(**new)
        if "client_id" in new:
            self.scans.check_drive()
        return self.state()

    def finish_login(self, query: dict[str, str]) -> None:
        if "error" in query:
            raise DriveError("Google Drive was not connected: " + query["error"])
        self.drive.finish_login(*(query.get(k, "") for k in ("state", "code", "picked_file_ids")))
        self.scans.check_drive()

    def post(self, path: str, data: dict[str, Any]) -> dict[str, Any]:
        match path:
            case "/api/settings":
                return self.save(data)
            case "/api/preview":
                return self.preview(data)
            case "/api/check":
                self.scans.check_drive()
                self.scans._wake_upload.set()  # pyright: ignore[reportPrivateUsage]
            case "/api/scan":
                if self.scans.scanner_error:
                    raise Problem("The scanner is not connected")
                self.scans.button()
            case "/api/login":
                return {"url": self.drive.login_url()}
            case "/api/callback":  # without a domain, Google leads to an address that nobody answers. It is pasted here
                url = urllib.parse.urlsplit(str(data.get("address", "")).strip())
                self.finish_login(dict(urllib.parse.parse_qsl(url.query)))
            case "/api/disconnect":
                self.drive.disconnect()
                self.scans.check_drive()
            case "/api/pick":
                return {"url": self.drive.login_url(pick=True)}
            case "/api/new-folder":
                name = str(data.get("name", "")).strip()
                if not name:
                    raise Problem("The folder needs a name")
                folder = self.drive.new_folder(name)
                self.store.update(folder_id=folder["id"], folder_name=folder["name"])
                self.scans.check_drive()
            case _:
                raise KeyError(path)
        return self.state()


def make_handler(app: App) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = 60

        def log_message(self, format: str, *args: object) -> None:
            pass  # its lines would hold Google's sign-in codes

        def _send(self, status: int, body: bytes, kind: str, **headers: str) -> None:
            self.send_response(status)
            for name, value in {
                "Content-Type": kind, "Content-Length": str(len(body)), "Cache-Control": "no-store",
                "Content-Security-Policy": CSP, "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
            }.items():
                self.send_header(name, value)
            for name, value in headers.items():
                self.send_header(name.replace("_", "-"), value)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, data: dict[str, Any]) -> None:
            self._send(status, json.dumps(data).encode(), "application/json")

        def _text(self, status: int, text: str, **headers: str) -> None:
            self._send(status, text.encode(), "text/plain; charset=utf-8", **headers)

        def _allowed(self) -> bool:
            if not is_local_name(self.headers.get("Host", ""), app.domain):
                self.close_connection = True
                self._text(403, "The bridge is not known by this name. Use its IP address, or set DOMAIN")
                return False
            client = self.headers.get("X-Client-Ip", "")
            if app.allowed(client, bool(self.headers.get("X-Was-Forwarded")), self.headers.get("Authorization", "")):
                return True
            self.close_connection = True  # there may be a body that nobody reads
            if app.domain and app.store["password"]:
                self._text(401, "Password needed", WWW_Authenticate='Basic realm="Scanner"')
            else:
                self._text(403, "Only from the LAN" + (", as no password is set" if app.domain else ""))
            return False

        def do_GET(self) -> None:
            if self.path == "/healthz":
                return self._text(200, "ok")
            if not self._allowed():
                return
            url = urllib.parse.urlsplit(self.path)
            if url.path == "/":
                self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
            elif url.path == "/api/state":
                self._json(200, app.state())
            elif url.path == "/oauth/callback":
                query = dict(urllib.parse.parse_qsl(url.query))
                try:
                    app.finish_login(query)
                except DriveError as e:
                    page = f'<!doctype html><meta charset="utf-8"><title>Scanner</title><p>{html.escape(str(e))}</p>' \
                           '<p><a href="/">Back</a></p>'
                    self._send(400, page.encode(), "text/html; charset=utf-8")
                else:
                    self._send(303, b"", "text/plain", Location="/")
            else:
                self._text(404, "Not found")

        def do_POST(self) -> None:
            if not self._allowed():
                return
            length = int(self.headers.get("Content-Length") or 0)
            # Without a password, another website could post here from a browser in the house. It can't send this header
            if self.headers.get("X-Scanner") != "1" or length > 65536:
                self.close_connection = True
                return self._text(403, "Not from this page")
            try:
                data = json.loads(self.rfile.read(length) or b"{}")
                self._json(200, app.post(self.path, data if isinstance(data, dict) else {}))
            except (Problem, DriveError, FileExistsError) as e:
                self._json(400, {"error": str(e)})
            except KeyError:
                self._json(404, {"error": "Not found"})
            except json.JSONDecodeError:
                self._json(400, {"error": "Not readable"})
            except Exception as e:  # noqa: BLE001
                log(f"{self.path}: {type(e).__name__}: {e}")
                self._json(500, {"error": "Something went wrong. The service's log has more"})

    return Handler


def serve(app: App, host: str = "127.0.0.1", port: int = 8080) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer((host, port), make_handler(app))
    server.daemon_threads = True
    return server
