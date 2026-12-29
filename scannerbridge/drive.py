"""Google Drive: signing in, the check before a scan, and the upload."""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import re
import secrets
import threading
import time
import urllib.parse
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import requests

from .store import Store

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com"
# Only what the bridge has made, and the folder that was picked for it on Google's page. It can't see anything else.
# That page takes no other scope next to this one
SCOPE = "https://www.googleapis.com/auth/drive.file"
FOLDER = "application/vnd.google-apps.folder"
TIMEOUT = 10  # seconds, for all but the upload itself
MIN_FREE = 500 << 20  # a full feeder, both sides, at 600 dpi
FIELDS = "id,name,md5Checksum,size,webViewLink"


class DriveError(Exception):
    """The message is for the web page."""


class Missing(DriveError):
    pass


def file_path(template: str, now: dt.datetime) -> list[str]:
    """The folders and the file name that a save path stands for."""
    values = {
        "year": now.strftime("%Y"),
        "month": now.strftime("%m"),
        "day": now.strftime("%d"),
        "hour": now.strftime("%H"),
        "minute": now.strftime("%M"),
        "second": now.strftime("%S"),
        "date": now.strftime("%Y-%m-%d"),
        "time": now.strftime("%H.%M.%S"),
    }

    def value(match: re.Match[str]) -> str:
        if match[1] not in values:
            raise ValueError(f"{{{match[1]}}} is not known. Use {', '.join('{' + v + '}' for v in values)}")
        return values[match[1]]

    text = re.sub(r"\{([^{}]*)\}", value, template)
    if re.search(r"[{}\\\x00-\x1f]", text):
        raise ValueError("The save path has a bracket too many, or a character that a file name can't have")
    parts = [p.strip() for p in text.strip().strip("/").split("/")]
    if any(p in ("", ".", "..") for p in parts):
        raise ValueError("Every folder in the save path, and the file, needs a name")
    if not parts[-1].lower().endswith(".pdf"):
        parts[-1] += ".pdf"
    if parts[-1].lower() == ".pdf" or any(len(p) > 200 for p in parts):
        raise ValueError("The file needs a name, and no name can be longer than 200 characters")
    return parts


def _quote(text: str) -> str:
    return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"


@dataclass
class Target:
    """A place in Google Drive that is ready to take the PDF."""

    file_id: str  # chosen beforehand, so that trying again can't save the PDF twice
    parent: str
    name: str
    path: str  # for people
    session: str = ""

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


class Drive:
    def __init__(self, store: Store, redirect: str):
        self.store, self.redirect = store, redirect
        self._lock = threading.RLock()
        self._token, self._expires = "", 0.0
        self._logins: dict[str, tuple[str, float]] = {}

    # Signing in

    def login_url(self, pick: bool = False) -> str:
        """Google's page to sign in, and with ``pick`` to choose a folder there as well."""
        if not self.store["client_id"] or not self.store["client_secret"]:
            raise DriveError("Enter the client ID and the client secret first")
        state, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(48)
        now = time.monotonic()
        with self._lock:
            self._logins = {s: v for s, v in self._logins.items() if v[1] > now}
            self._logins[state] = (verifier, now + 900)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        query = {
            "client_id": self.store["client_id"],
            "redirect_uri": self.redirect,
            "response_type": "code",
            "scope": SCOPE,
            "access_type": "offline",
            "prompt": "consent",  # otherwise there is no refresh token the second time
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        if pick:
            query |= {"trigger_onepick": "true", "allow_folder_selection": "true", "mimetypes": FOLDER}
        return AUTH_URL + "?" + urllib.parse.urlencode(query)

    def finish_login(self, state: str, code: str, picked: str = "") -> None:
        with self._lock:
            verifier, expires = self._logins.pop(state, ("", 0.0))
        if not verifier or expires < time.monotonic():
            raise DriveError("This sign-in is too old, or did not start here. Try again")
        reply = self._ask_token(
            grant_type="authorization_code", code=code, redirect_uri=self.redirect, code_verifier=verifier
        )
        granted = reply.get("scope", "").split()
        if any(s.startswith("https://www.googleapis.com/auth/drive") and s != SCOPE for s in granted):
            raise DriveError("Google gave more access than the bridge asked for, so it was not kept")
        if SCOPE not in granted:
            raise DriveError("Google Drive access was not ticked on Google's page. Try again, and tick it")
        if not reply.get("refresh_token"):
            raise DriveError("Google did not give lasting access. Try again")
        with self._lock:
            self._token, self._expires = reply["access_token"], time.monotonic() + reply["expires_in"] - 60
            self.store.update(refresh_token=reply["refresh_token"], account="")
        about = self._call("GET", "/drive/v3/about", params={"fields": "user"})
        self.store.update(account=about["user"]["emailAddress"])
        if picked:
            folder = self._call("GET", f"/drive/v3/files/{urllib.parse.quote(picked.split(',')[0], safe='')}", params={
                "fields": "id,name,mimeType"
            })
            if folder["mimeType"] != FOLDER:
                raise DriveError(f"“{folder['name']}” is not a folder. Choose a folder")
            self.store.update(folder_id=folder["id"], folder_name=folder["name"])

    def disconnect(self) -> None:
        with self._lock:
            self._token, self._expires = "", 0.0
            self.store.update(refresh_token="", account="")

    def _ask_token(self, **data: str) -> dict[str, Any]:
        data |= {"client_id": self.store["client_id"], "client_secret": self.store["client_secret"]}
        try:
            r = requests.post(TOKEN_URL, data=data, timeout=TIMEOUT)
            reply = r.json()
        except (requests.RequestException, ValueError) as e:
            raise DriveError("Google can't be reached") from e
        if r.ok:
            return reply
        problem = reply.get("error", "")
        if problem == "invalid_grant":
            raise DriveError("Google Drive access has ended or was withdrawn. Connect Google Drive again")
        if problem in ("invalid_client", "unauthorized_client"):
            raise DriveError("Google does not accept the client ID and secret")
        raise DriveError(f"Google refused to sign in: {reply.get('error_description') or problem or r.status_code}")

    def _access(self) -> str:
        with self._lock:
            if not self.store["refresh_token"]:
                raise DriveError("Google Drive is not connected")
            if time.monotonic() >= self._expires:
                reply = self._ask_token(grant_type="refresh_token", refresh_token=self.store["refresh_token"])
                self._token, self._expires = reply["access_token"], time.monotonic() + reply["expires_in"] - 60
            return self._token

    # Requests

    def _send(self, method: str, url: str, **kwargs: Any) -> requests.Response:
        kwargs.setdefault("timeout", TIMEOUT)
        for attempt in (1, 2):
            if hasattr(kwargs.get("data"), "seek"):
                kwargs["data"].seek(0)
            headers = {"Authorization": f"Bearer {self._access()}"} | kwargs.get("headers", {})
            try:
                r = requests.request(method, url, **(kwargs | {"headers": headers}))
            except requests.RequestException as e:
                raise DriveError("Google Drive can't be reached") from e
            if r.status_code != 401 or attempt == 2:
                break
            with self._lock:
                self._expires = 0.0  # withdrawn before its time: the next try asks Google for a new one
        if r.ok:
            return r
        try:
            error = r.json()["error"]
            message, reason = error["message"], (error.get("errors") or [{}])[0].get("reason", "")
        except (ValueError, KeyError, TypeError):
            message, reason = f"error {r.status_code}", ""
        if reason == "accessNotConfigured":
            raise DriveError("The Google Drive API is not switched on in the Google Cloud project")
        if reason in ("storageQuotaExceeded", "teamDriveFileLimitExceeded"):
            raise DriveError("Google Drive is full")
        if r.status_code == 404:
            raise Missing("Google Drive does not have it (any more)")
        if r.status_code == 409:
            raise FileExistsError(message)
        raise DriveError(f"Google Drive refused: {message}")

    def _call(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        params = {"supportsAllDrives": "true"} | kwargs.pop("params", {})
        return self._send(method, API + path, params=params, **kwargs).json()

    def _find(self, query: str, fields: str = "id,name") -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        page = ""
        while True:
            params = {
                "q": query, "fields": f"nextPageToken,files({fields})", "pageSize": "1000", "orderBy": "name_natural",
                "includeItemsFromAllDrives": "true", "corpora": "allDrives",
            }
            if page:
                params["pageToken"] = page
            reply = self._call("GET", "/drive/v3/files", params=params)
            found += reply.get("files", [])
            page = reply.get("nextPageToken", "")
            if not page:
                return found

    # Folders

    def new_folder(self, name: str, parent: str = "") -> dict[str, Any]:
        """In "My Drive" if there is no ``parent``."""
        place = {"parents": [parent]} if parent else {}
        return self._call("POST", "/drive/v3/files", params={"fields": "id,name"}, json={
            "name": name, "mimeType": FOLDER
        } | place)

    # The check before a scan, and the upload

    def check(self, trial: bool = True) -> str:
        """Raises DriveError if a PDF could not be saved now. Returns what the page says otherwise.
        ``trial`` opens an upload to the folder and leaves it at that, which makes no file."""
        folder = self.store["folder_id"]
        if not self.store["refresh_token"]:
            raise DriveError("Google Drive is not connected")
        if not folder:
            raise DriveError("No Google Drive folder is chosen")
        try:
            info = self._call("GET", f"/drive/v3/files/{folder}", params={
                "fields": "name,trashed,mimeType,driveId,capabilities(canAddChildren)"
            })
        except Missing as e:
            raise DriveError("The Google Drive folder is gone. Choose or create another one") from e
        if info.get("trashed"):
            raise DriveError(f"The Google Drive folder “{info['name']}” is in the trash")
        if info["mimeType"] != FOLDER or not info.get("capabilities", {}).get("canAddChildren"):
            raise DriveError(f"This account can't add files to “{info['name']}”")
        if info["name"] != self.store["folder_name"]:
            self.store.update(folder_name=info["name"])
        if trial:
            self._open(Target(self._new_id(), folder, "Check.pdf", ""))
        if not info.get("driveId"):  # a shared drive does not count towards the account's storage
            quota = self._call("GET", "/drive/v3/about", params={"fields": "storageQuota"})["storageQuota"]
            if quota.get("limit"):
                free = int(quota["limit"]) - int(quota["usage"])
                if free < MIN_FREE:
                    raise DriveError(
                        f"Google Drive is almost full: {max(free, 0) >> 20} MB left, {MIN_FREE >> 20} needed"
                    )
                return f"{free / (1 << 30):.1f} GB free"
        return "Ready"

    def prepare(self, now: dt.datetime) -> Target:
        """Checks everything, makes the folders of the save path, and has Google open the upload of this very file."""
        self.check(trial=False)  # the upload itself is opened below
        *folders, name = file_path(self.store["save_path"], now)
        parent = self.store["folder_id"]
        for folder in folders:
            there = self._find(
                f"name = {_quote(folder)} and {_quote(parent)} in parents and mimeType = '{FOLDER}' and trashed = false"
            )
            parent = (there[0] if there else self.new_folder(folder, parent))["id"]
        stem, n = name[:-4], 1
        while self._find(f"name = {_quote(name)} and {_quote(parent)} in parents and trashed = false"):
            n += 1
            name = f"{stem} ({n}).pdf"
        target = Target(self._new_id(), parent, name, "/".join([self.store["folder_name"], *folders, name]))
        self._open(target)
        return target

    def _new_id(self) -> str:
        return self._call("GET", "/drive/v3/files/generateIds", params={"count": "1", "space": "drive"})["ids"][0]

    def _open(self, target: Target) -> None:
        r = self._send("POST", f"{API}/upload/drive/v3/files", params={
            "uploadType": "resumable", "supportsAllDrives": "true", "fields": FIELDS
        }, headers={"X-Upload-Content-Type": "application/pdf"}, json={
            "id": target.file_id, "name": target.name, "parents": [target.parent], "mimeType": "application/pdf"
        })
        target.session = r.headers.get("Location", "")
        if not target.session:
            raise DriveError("Google Drive did not open an upload")

    def upload(self, target: Target, path: Path) -> str:
        """Returns the link to the PDF once Google has all of it, by its checksum. After an error, call it again."""
        size, digest = path.stat().st_size, hashlib.md5()
        with path.open("rb") as f:
            while block := f.read(1 << 20):
                digest.update(block)
        session, target.session = target.session, ""  # good for one try
        try:
            if not session:
                self._open(target)
                session, target.session = target.session, ""
            with path.open("rb") as f:
                self._send("PUT", session, data=f, headers={"Content-Type": "application/pdf"}, timeout=(TIMEOUT, 120))
        except FileExistsError:
            pass  # an earlier try did arrive
        saved = self._call("GET", f"/drive/v3/files/{target.file_id}", params={"fields": FIELDS})
        if saved.get("md5Checksum") != digest.hexdigest() or int(saved.get("size", -1)) != size:
            self._send("DELETE", f"{API}/drive/v3/files/{target.file_id}", params={"supportsAllDrives": "true"})
            target.file_id = self._new_id()
            raise DriveError("Google Drive has a damaged copy of the PDF")
        if saved["name"] != target.name:
            self._call("PATCH", f"/drive/v3/files/{target.file_id}", json={"name": target.name})
        return saved.get("webViewLink", "")
