"""Settings and history, as JSON files that only the service can read."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

DEFAULTS: dict[str, Any] = {
    "client_id": "",
    "client_secret": "",
    "refresh_token": "",
    "account": "",
    "folder_id": "",
    "folder_name": "",
    "save_path": "Scan {date} {time}.pdf",
    "mode": "color",
    "dpi": 300,
    "duplex": True,
    "skip_blank": False,
    "password": "",  # scrypt, for visitors from outside the LAN
}
HISTORY = 50


def write_private(path: Path, data: Any) -> None:
    """Replaces the file in one step, so that a power cut leaves the old or the new one."""
    tmp = path.with_name(path.name + ".tmp")
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        json.dump(data, f, indent=2)
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)


class Store:
    def __init__(self, folder: Path):
        self.folder = folder
        self.spool = folder / "spool"
        self.spool.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._settings = DEFAULTS | self._read("settings.json", {})
        self._history: list[dict[str, Any]] = self._read("history.json", [])

    def _read(self, name: str, default: Any) -> Any:
        path = self.folder / name
        return json.loads(path.read_text()) if path.exists() else default

    def __getitem__(self, key: str) -> Any:
        with self._lock:
            return self._settings[key]

    def update(self, **values: Any) -> None:
        with self._lock:
            new = self._settings | values
            write_private(self.folder / "settings.json", new)
            self._settings = new

    def history(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(e) for e in self._history]

    def record(self, entry: dict[str, Any]) -> None:
        """Adds an entry at the top, or replaces the one with the same ``id``."""
        with self._lock:
            for n, old in enumerate(self._history):
                if old["id"] == entry["id"]:
                    self._history[n] = entry
                    break
            else:
                self._history.insert(0, entry)
            del self._history[HISTORY:]
            write_private(self.folder / "history.json", self._history)
