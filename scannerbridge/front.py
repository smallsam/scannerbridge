"""What stands in front of the page: Caddy for http and https, and lego for a certificate that browsers trust."""

from __future__ import annotations

import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from .scans import log

HOUR = 3600.0
PROXY = """	reverse_proxy {backend} {{
		header_up X-Client-Ip {{remote_host}}
		# Set if another proxy sent the request. Its address is then not the visitor's, and the password is needed
		header_up X-Was-Forwarded {{http.request.header.X-Forwarded-For}}{{http.request.header.Forwarded}}
	}}
"""


def caddyfile(
    domain: str, http: int, https: int, backend: str, webroot: str, certificate: tuple[str, str] | None
) -> str:
    proxy = PROXY.format(backend=backend)
    text = "{\n\tadmin off\n\tskip_install_trust\n\tauto_https disable_redirects\n\tlog {\n\t\tlevel ERROR\n\t}\n}\n\n"
    if not domain:
        return text + f"http://:{http} {{\n{proxy}}}\n"
    tls = " ".join(certificate) if certificate else "internal"
    port = "" if https == 443 else f":{https}"
    return text + (
        f"http://{domain}:{http} {{\n"
        f"\thandle /.well-known/acme-challenge/* {{\n\t\troot * {webroot}\n\t\tfile_server\n\t}}\n"
        f"\thandle {{\n\t\tredir https://{domain}{port}{{uri}}\n\t}}\n}}\n\n"
        f"https://{domain}:{https} {{\n\ttls {tls}\n{proxy}}}\n"
    )


@dataclass
class Front:
    folder: Path
    domain: str
    http: int
    https: int
    backend: str
    certificate: str = "self-signed"  # or "http" or "dns" (ACME), or "files"
    files: tuple[str, str] = ("", "")
    server: str = ""
    email: str = ""

    def __post_init__(self) -> None:
        if self.certificate not in ("self-signed", "http", "dns", "files"):
            raise SystemExit("CERTIFICATE must be self-signed, http, dns or files")
        if self.certificate == "files" and not all(Path(f).is_file() for f in self.files):
            raise SystemExit("CERTIFICATE=files needs TLS_CERT and TLS_KEY, the names of two files in the container")
        self.webroot = self.folder / "webroot"
        self.webroot.mkdir(parents=True, exist_ok=True)
        self.stop = threading.Event()
        self.caddy: subprocess.Popen[bytes] | None = None
        self._restart = threading.Event()

    def start(self) -> None:
        threading.Thread(target=self._keep_running, daemon=True).start()
        if self.domain and self.certificate in ("http", "dns"):
            threading.Thread(target=self._keep_certificate, daemon=True).start()

    def close(self) -> None:
        self.stop.set()
        if self.caddy:
            self.caddy.terminate()
            self.caddy.wait(10)

    def _certificate(self) -> tuple[str, str] | None:
        if self.certificate == "files":
            return self.files
        crt = self.folder / "lego" / "certificates" / f"{self.domain}.crt"
        return (str(crt), str(crt.with_suffix(".key"))) if self.certificate != "self-signed" and crt.exists() else None

    def _keep_running(self) -> None:
        config = self.folder / "Caddyfile"
        while not self.stop.is_set():
            self._restart.clear()
            config.write_text(caddyfile(
                self.domain, self.http, self.https, self.backend, str(self.webroot), self._certificate()
            ))
            self.caddy = subprocess.Popen(["caddy", "run", "--adapter", "caddyfile", "--config", str(config)])
            while self.caddy.poll() is None and not self._restart.wait(1):
                pass
            if self.stop.is_set():
                return
            if self.caddy.poll() is None:
                self.caddy.terminate()
                self.caddy.wait(10)
            else:
                log("Caddy has stopped. Is the port taken by another program? Trying again in 10 seconds")
                self.stop.wait(10)

    def _keep_certificate(self) -> None:
        time.sleep(3)  # Caddy has to answer first
        while not self.stop.is_set():
            before = self._stamp()
            ok = subprocess.run(self.command(), check=False).returncode == 0
            if self._stamp() != before:
                log("There is a new certificate")
                self._restart.set()
            if not ok:
                log("No new certificate. Trying again in an hour")
            self.stop.wait(12 * HOUR if ok else HOUR)

    def _stamp(self) -> float:
        files = self._certificate()
        return Path(files[0]).stat().st_mtime if files else 0.0

    def command(self) -> list[str]:
        """lego also takes its own settings (LEGO_*) and those of the DNS provider from the environment."""
        how = ["--http", "--http.webroot", str(self.webroot)] if self.certificate == "http" else []
        return [
            "lego", "run", "--accept-tos", "--no-random-sleep", "--path", str(self.folder / "lego"),
            "--domains", self.domain, "--http-timeout", "300", *how,
            *(["--server", self.server] if self.server else []), *(["--email", self.email] if self.email else []),
        ]
