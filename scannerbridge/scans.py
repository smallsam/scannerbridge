"""The scanner: its button scans to Google Drive, and Windows, macOS and others scan over eSCL."""

from __future__ import annotations

import datetime as dt
import json
import shutil
import sys
import threading
import uuid
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

from scansnap.adapters.escl.bonjour import Advertisement
from scansnap.adapters.escl.server import EsclService, make_server
from scansnap.adapters.ix500.control import RegistrationError
from scansnap.adapters.ix500.discovery import discover, local_ip_for
from scansnap.adapters.ix500.identity import local_mac
from scansnap.core.errors import FeedError, NoPaper
from scansnap.core.images import is_blank
from scansnap.core.model import ScanSettings

from .drive import MIN_FREE, Drive, Missing, Target
from .pdf import PdfWriter
from .store import Store, write_private

CONNECT_EVERY = 5.0  # seconds between attempts to reach the scanner; the same call notices a lost session
RETRY_UPLOAD = 60.0
CHECK_DRIVE = 600.0
UNKNOWN_HOST = -7  # the scanner does not know the host ID that the bridge uses


def log(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


class Service(EsclService):
    """The eSCL server's job management, with the paper sensor's word instead of a guess."""

    def status(self) -> str:
        loaded = self.scanner.paper_loaded()  # pyright: ignore
        if loaded is not None:
            self.adf_empty = not loaded
        return super().status()


class Refused(Exception):
    pass


class Scans:
    def __init__(self, store: Store, drive: Drive, device: Any, *, port: int = 8090, bonjour: bool = True):
        """If the ``device`` has no address yet, the bridge looks for the scanner, also when it gets a new one."""
        self.store, self.drive, self.device = store, drive, device
        self.port, self.bonjour = port, bonjour
        self.search = not device.ip
        self.scanner_error = "Looking for the scanner"
        self.drive_ok, self.drive_text, self.drive_checked = False, "Not checked yet", ""
        self.activity = ""  # what is going on, for the page
        self.escl = Service(device, make_and_model="ScanSnap iX500")
        self.server: ThreadingHTTPServer | None = None
        self.stop = threading.Event()
        self._uploading = threading.Lock()
        self._wake_upload = threading.Event()
        for part in store.spool.glob("*.part"):  # the power went off during that scan, and its PDF has no end
            log(f"Removing the unfinished {part.name}")
            part.unlink()

    def start(self) -> None:
        for work in (self._keep_connected, self._keep_checking, self._keep_uploading):
            threading.Thread(target=work, daemon=True).start()

    # The scanner

    def _find(self) -> None:
        found = [s.ip for s in discover(local_mac(), timeout=3.0)]
        if self.device.ip in found or (self.device.ip and not found):
            return
        if not found:
            raise ConnectionError("No ScanSnap iX500 found in this network. Is it switched on, and on the Wi-Fi?")
        if self.device.ip:
            self.device.disconnect()
        log(f"Found a scanner at {found[0]}")
        self.device.ip = found[0]

    def _forget_host(self) -> None:
        """The host ID comes from the scanner, which tells the one that it was last used with."""
        self.device.ident = None
        self.device.identity_path.unlink(missing_ok=True)

    def _keep_connected(self) -> None:
        while not self.stop.is_set():
            if not self.escl.busy:
                try:
                    if self.search and not self.device.connected:
                        self._find()
                    self.device.connect()
                    if self.scanner_error:
                        log("Connected to the scanner")
                    self.scanner_error = ""
                    if self.server is None:
                        self._share()
                except Exception as e:  # noqa: BLE001 – whatever it is, the scanner may be back later
                    if isinstance(e, RegistrationError) and e.status == UNKNOWN_HOST:
                        self._forget_host()
                    if str(e) != self.scanner_error:
                        log(f"Scanner: {e}")
                    self.scanner_error = str(e) or type(e).__name__
            self.stop.wait(CONNECT_EVERY)

    def _share(self) -> None:
        """Starts the eSCL server, once the scanner has told its serial number."""
        info = self.device.info
        self.escl.make_and_model, self.escl.serial = info.model, info.serial
        # From the serial number alone, so that Windows takes it for the scanner it already knows
        self.escl.uuid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"scansnap-bridge:{info.serial}"))
        self.server = make_server(self.escl, port=self.port)
        from .web import is_lan

        self.server.verify_request = lambda _request, client: is_lan(client[0])  # type: ignore[method-assign]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        if self.bonjour:
            Advertisement(info.model, local_ip_for(self.device.ip), self.port, self.escl.uuid).__enter__()
        log(f"Shared over eSCL on port {self.port}")

    # Google Drive

    def check_drive(self) -> None:
        try:
            self.drive_text, self.drive_ok = self.drive.check(), True
        except Exception as e:  # noqa: BLE001
            self.drive_text, self.drive_ok = str(e) or type(e).__name__, False
        self.drive_checked = now().isoformat(timespec="seconds")

    def _keep_checking(self) -> None:
        while not self.stop.is_set():
            self.check_drive()
            self.stop.wait(CHECK_DRIVE)

    # The button

    def button(self) -> None:
        """Also called by the scanner's listener, which must not wait."""
        if not self.escl._busy.acquire(blocking=False):  # pyright: ignore[reportPrivateUsage]
            log("Button: already scanning")
            return
        threading.Thread(target=self._button, daemon=True).start()

    def _button(self) -> None:
        when = now()
        entry: dict[str, Any] = {"id": uuid.uuid4().hex, "time": when.isoformat(timespec="seconds")}
        try:
            self._scan(when, entry)
        except Refused as e:
            entry |= {"state": "refused", "text": str(e)}
        except Exception as e:  # noqa: BLE001 – the button must keep working
            entry |= {"state": "failed", "text": str(e) or type(e).__name__}
        finally:
            self.activity = ""
            self.escl._busy.release()  # pyright: ignore[reportPrivateUsage]
        log(f"Button: {entry['state']}: {entry.get('text') or entry.get('path', '')}")
        self.store.record(entry)
        self._wake_upload.set()

    def _scan(self, when: dt.datetime, entry: dict[str, Any]) -> None:
        self.activity = "Checking Google Drive"
        if self.device.paper_loaded() is False:
            raise Refused("There is no paper in the feeder")
        if shutil.disk_usage(self.store.spool).free < MIN_FREE:
            raise Refused("The bridge's own disk is full")
        try:
            target = self.drive.prepare(when)
        except Exception as e:  # noqa: BLE001 – if it is not certain that the PDF can be saved, nothing is scanned
            self.drive_ok, self.drive_text = False, str(e) or type(e).__name__
            raise Refused(f"Not scanned, because the PDF could not be saved: {self.drive_text}") from e
        self.drive_ok, self.drive_text = True, "Ready"
        self.drive_checked = now().isoformat(timespec="seconds")

        settings = ScanSettings(self.store["mode"], self.store["dpi"], self.store["duplex"])
        part = self.store.spool / f"{entry['id']}.part"
        pdf, pages, problem = PdfWriter(part), 0, ""
        self.activity = "Scanning"
        try:
            for sheet in self.device.scan(settings):
                for side in (sheet.front, sheet.back):
                    if side is None or (self.store["skip_blank"] and is_blank(side)):
                        continue
                    pdf.add(side, settings.dpi)
                    pages += 1
                    self.activity = f"Scanning, {pages} {'page' if pages == 1 else 'pages'} so far"
        except NoPaper:
            problem = "There is no paper in the feeder"
        except FeedError as e:
            problem = f"The scan stopped early: {e}"
        except Exception as e:  # noqa: BLE001 – the pages so far are worth keeping
            problem = f"The scan stopped early: {e or type(e).__name__}"
        if not pages:
            pdf.file.close()
            part.unlink()
            raise Refused(problem or "All pages were blank")
        pdf.finish()
        if problem:
            for name in ("name", "path"):
                setattr(target, name, getattr(target, name)[:-4] + " (incomplete).pdf")
        entry |= {"state": "uploading", "pages": pages, "path": target.path, "text": problem, "problem": problem}
        # The note goes first: a PDF without one would never be uploaded
        write_private(self.store.spool / f"{entry['id']}.json", {"target": target.as_dict(), "entry": entry})
        part.rename(part.with_suffix(".pdf"))

    # Uploads, which go on until Google has every PDF

    def pending(self) -> int:
        return len(list(self.store.spool.glob("*.pdf")))

    def _keep_uploading(self) -> None:
        while not self.stop.is_set():
            self.upload_all()
            self._wake_upload.wait(RETRY_UPLOAD)
            self._wake_upload.clear()

    def upload_all(self) -> None:
        with self._uploading:
            for pdf in sorted(self.store.spool.glob("*.pdf"), key=lambda p: p.stat().st_mtime):
                try:
                    self._upload(pdf)
                except Exception as e:  # noqa: BLE001 – the next PDF, and the next round
                    log(f"Upload of {pdf.name}: {e}")

    def _upload(self, pdf: Path) -> None:
        note = pdf.with_suffix(".json")
        saved = json.loads(note.read_text())
        target, entry = Target(**saved["target"]), saved["entry"]
        try:
            try:
                link = self.drive.upload(target, pdf)
            except Missing:  # the folder is gone since: use the one that is chosen now
                incomplete = " (incomplete).pdf" if entry["problem"] else ".pdf"
                target = self.drive.prepare(dt.datetime.fromisoformat(entry["time"]))
                target.name = target.name[:-4] + incomplete
                target.path = target.path[:-4] + incomplete
                entry["path"] = target.path
                link = self.drive.upload(target, pdf)
        except Exception as e:
            entry |= {"state": "waiting", "text": f"Kept on the bridge, will try again: {e or type(e).__name__}"}
            write_private(note, {"target": target.as_dict(), "entry": entry})
            self.store.record(entry)
            raise
        entry |= {"state": "incomplete" if entry["problem"] else "saved", "text": entry["problem"], "link": link}
        self.store.record(entry)
        log(f"Saved: {target.path}")
        pdf.unlink()  # Google has it, and its checksum is right
        note.unlink()


def now() -> dt.datetime:
    return dt.datetime.now().astimezone()


