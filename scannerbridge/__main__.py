"""``python -m scannerbridge``, with its settings in the environment (see the README)."""

from __future__ import annotations

import os
import signal
import sys
import threading
import urllib.request
from pathlib import Path

from scansnap.adapters.ix500.device import Device

from .drive import Drive
from .front import Front
from .scans import Scans, log
from .store import Store
from .web import App, serve

PORT_FILE = Path("/tmp/scannerbridge.port")
# Without a domain there is no address of the bridge that Google would accept. It takes localhost, and the address
# that the browser then can't open is pasted into the page
NO_DOMAIN = "http://localhost:8199/oauth/callback"


def number(name: str, default: int) -> int:
    value = os.environ.get(name) or str(default)
    if not value.isdigit() or not 0 < int(value) < 65536:
        raise SystemExit(f"{name} must be a port number")
    return int(value)


def main() -> None:
    env = os.environ
    folder = Path(env.get("DATA_DIR", "/data"))
    domain = env.get("DOMAIN", "").strip().lower()
    http, https = number("HTTP_PORT", 80), number("HTTPS_PORT", 443)
    store = Store(folder)
    redirect = f"https://{domain}{'' if https == 443 else f':{https}'}/oauth/callback" if domain else NO_DOMAIN
    device = Device(
        env.get("SCANNER_IP", "").strip(),
        folder / "ix500.json",
        password=env.get("SCANNER_PASSWORD") or None,
        on_button=lambda: scans.button(),
    )
    scans = Scans(store, Drive(store, redirect), device, port=number("ESCL_PORT", 8090))
    server = serve(App(scans, domain), port=0)
    port = server.server_address[1]
    front = Front(
        folder / "front", domain, http, https, f"127.0.0.1:{port}",
        env.get("CERTIFICATE") or "self-signed", (env.get("TLS_CERT", ""), env.get("TLS_KEY", "")),
        env.get("ACME_SERVER", ""), env.get("ACME_EMAIL", ""),
    )
    PORT_FILE.write_text(str(port))
    PORT_FILE.chmod(0o644)  # the health check may run as another user
    signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=server.shutdown).start())
    scans.start()
    front.start()
    log(f"The page is at {f'https://{domain}' if domain else 'http://<address of this computer>'}, port "
        f"{https if domain else http}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        scans.stop.set()
        front.close()
        device.disconnect()


def health() -> None:
    urllib.request.urlopen(f"http://127.0.0.1:{PORT_FILE.read_text()}/healthz", timeout=5).close()


if __name__ == "__main__":
    health() if sys.argv[1:] == ["health"] else main()
