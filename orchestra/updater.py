"""Automatic updates for the installed app, from the GitHub releases of this project.

Every few hours (and at start-up) the app asks GitHub for the latest release. If its tag
(v1.4.0) is newer than __version__, the release's setup .exe is downloaded in the background
into the data folder. The app then shows "Version x is ready" with a Restart-and-update
button, and if you just close the app it installs then, silently, so the next start is new.

The installer waits for the app to close (packaging/installer.iss), replaces the program
files and never touches the data in %APPDATA%. Only the installed app updates itself;
running from source (Start.bat) never does.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

log = logging.getLogger(__name__)

REPO = "JumpYbutSchooled/Orchestra-Personnel"
CHECK_EVERY = 6 * 3600          # seconds
USER_AGENT = "OrchestraPersonnel-Updater"


def parse_version(s: str) -> tuple[int, ...]:
    """'v1.4.0' -> (1, 4, 0); () if it isn't a version."""
    s = (s or "").strip().lstrip("vV")
    try:
        parts = tuple(int(p) for p in s.split("."))
    except ValueError:
        return ()
    return parts if parts else ()


def newer(tag: str, current: str) -> bool:
    a, b = parse_version(tag), parse_version(current)
    return bool(a) and bool(b) and a > b


def _get(url: str, timeout: float, accept: str = "application/vnd.github+json"):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
    return urllib.request.urlopen(req, timeout=timeout)       # noqa: S310 - https only


class Updater:
    def __init__(self, current: str, folder: Path, repo: str = REPO, opener=_get):
        self.current = current
        self.folder = Path(folder)
        self.repo = repo
        self._open = opener
        self._lock = threading.Lock()
        self.state = "idle"         # idle | checking | downloading | ready | current | error
        self.latest = ""            # e.g. "1.4.0"
        self.notes = ""
        self.error = ""
        self.checked_at: float | None = None
        self.installer: Path | None = None
        self.launched = False
        self._thread: threading.Thread | None = None
        self._wake = threading.Event()

    # ------------------------------------------------------------------ checking

    def status(self) -> dict:
        return {"state": self.state, "current": self.current, "latest": self.latest, "error": self.error,
                "ready": self.state == "ready", "checked_at": self.checked_at}

    def check(self) -> str:
        """Ask GitHub; download a newer installer if there is one. Returns the new state."""
        if not self._lock.acquire(blocking=False):
            return self.state       # a check is already running
        try:
            if self.state == "ready" and self.installer and self.installer.is_file():
                return self.state
            self.state, self.error = "checking", ""
            with self._open(f"https://api.github.com/repos/{self.repo}/releases/latest", 20) as r:
                rel = json.loads(r.read().decode("utf-8"))
            self.checked_at = time.time()
            tag = rel.get("tag_name", "")
            if not newer(tag, self.current):
                self.state, self.latest = "current", tag.lstrip("vV")
                return self.state
            asset = next((a for a in rel.get("assets", [])
                          if a.get("name", "").lower().endswith(".exe") and "setup" in a.get("name", "").lower()),
                         None)
            if asset is None:
                raise RuntimeError(f"release {tag} has no setup .exe")
            self.latest, self.notes = tag.lstrip("vV"), rel.get("body") or ""
            self.state = "downloading"
            self.installer = self._download(asset, self.latest)
            self.state = "ready"
            log.info("update %s downloaded to %s", self.latest, self.installer)
            return self.state
        except Exception as e:      # offline, GitHub down, rate-limited... try again later
            self.state, self.error = "error", f"{type(e).__name__}: {e}"
            log.warning("update check failed: %s", self.error)
            return self.state
        finally:
            self._lock.release()

    def _download(self, asset: dict, version: str) -> Path:
        self.folder.mkdir(parents=True, exist_ok=True)
        final = self.folder / f"Orchestra Personnel Setup {version}.exe"
        part = final.with_suffix(".part")
        sha = hashlib.sha256()
        size = 0
        with self._open(asset["browser_download_url"], 300, "application/octet-stream") as r, open(part, "wb") as f:
            while True:
                chunk = r.read(1 << 16)
                if not chunk:
                    break
                f.write(chunk)
                sha.update(chunk)
                size += len(chunk)
        try:
            if asset.get("size") and size != asset["size"]:
                raise RuntimeError(f"download was {size} bytes, expected {asset['size']}")
            digest = asset.get("digest") or ""
            if digest.startswith("sha256:") and digest[7:].lower() != sha.hexdigest():
                raise RuntimeError("download doesn't match the release's checksum")
            os.replace(part, final)
        finally:
            if part.exists():
                part.unlink()
        return final

    def clean_old(self) -> None:
        """Remove downloaded installers for this version or older."""
        if not self.folder.is_dir():
            return
        for p in self.folder.glob("Orchestra Personnel Setup *.*"):
            v = p.stem.rsplit(" ", 1)[-1]
            if p.suffix == ".part" or not newer(v, self.current):
                try:
                    p.unlink()
                except OSError:
                    pass

    def start(self, first_delay: float = 5.0) -> None:
        """Check now (after a short delay) and then every few hours, on a background thread."""
        def loop():
            self._wake.wait(first_delay)
            while True:
                self._wake.clear()
                self.check()
                self._wake.wait(CHECK_EVERY if self.state != "error" else 1800)
        self._thread = threading.Thread(target=loop, name="updater", daemon=True)
        self._thread.start()

    def check_soon(self) -> None:
        if self._thread:
            self._wake.set()
        else:
            threading.Thread(target=self.check, name="updater-once", daemon=True).start()

    # ------------------------------------------------------------------ installing

    def install(self, relaunch: bool) -> bool:
        """Start the downloaded installer, detached. It waits for this app to exit, installs
        silently, and (relaunch=True) opens the new version. The caller then quits the app."""
        if self.launched or self.state != "ready" or not self.installer or not self.installer.is_file():
            return False
        args = [str(self.installer), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART",
                f"/RELAUNCH={1 if relaunch else 0}"]
        flags = 0
        if sys.platform == "win32":
            flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        try:
            subprocess.Popen(args, creationflags=flags, close_fds=True, cwd=str(self.folder))  # noqa: S603
        except OSError as e:
            self.state, self.error = "error", f"couldn't start the installer: {e.strerror or e}"
            log.error("update install failed: %s", self.error)
            return False
        self.launched = True
        log.info("update %s: installer started (relaunch=%s)", self.latest, relaunch)
        return True
