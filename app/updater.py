"""Automatic updates. Pure standard library: setup/bootstrap.py and the Booth.exe launcher use it too.

How it works
  1. Booth asks GitHub for the newest release of UPDATE_REPO and reads its manifest.json.
  2. If it is newer, Booth downloads the app zip, checks its SHA-256 against the manifest, unpacks it into
     updates/pending/ and says "ready". Nothing running is touched.
  3. On the next start (or when you press "Restart and update") setup/bootstrap.py swaps the new files in, keeping
     the old ones in updates/backup/. If the new version fails to start, it puts the old files back by itself.
Only code and docs are replaced. Your data, models, voices, outputs and the Python runtime are never touched.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Callable, Optional

DEFAULT_REPO = "usersajeeb-orochi/Booth"
API_BASE = "https://api.github.com"
# The only top-level names an update may write. Launcher .bat files are not here on purpose: a running .bat
# must never be replaced under cmd.exe's feet.
MANAGED = ("app", "setup", "requirements", "README.md", "API.md", "LICENSE", "THIRD-PARTY-NOTICES.md", "UPDATES.md", "CHANGELOG.md")
REQUIRED = ("app/__main__.py", "app/config.py", "app/server.py", "setup/bootstrap.py")
MAX_ZIP = 400 * 1024 * 1024
UA = "Booth-updater"


class UpdateError(Exception):
    """Something to show the person as-is."""


# --------------------------------------------------------------------------- small helpers
def parse_version(v: str) -> tuple:
    m = re.match(r"^v?(\d+)\.(\d+)\.(\d+)", (v or "").strip())
    return tuple(int(x) for x in m.groups()) if m else ()


def is_newer(candidate: str, current: str) -> bool:
    a, b = parse_version(candidate), parse_version(current)
    return bool(a) and a > (b or (0, 0, 0))


def read_version(root: Path) -> str:
    try:
        m = re.search(r'^VERSION\s*=\s*"([^"]+)"', (Path(root) / "app" / "config.py").read_text(encoding="utf-8"), re.M)
        return m.group(1) if m else "0.0.0"
    except OSError:
        return "0.0.0"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def updates_dir(root: Path) -> Path:
    return Path(root) / "updates"


def read_json(path: Path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path: Path, data) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def _request(url: str, timeout: float = 20) -> urllib.request.Request:
    return urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/vnd.github+json"})


def http_json(url: str, timeout: float = 20):
    try:
        with urllib.request.urlopen(_request(url), timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise UpdateError("No release was found. The GitHub repository may be private or have no releases yet.")
        if e.code in (403, 429):
            raise UpdateError("GitHub is limiting requests from this network right now. Try again later.")
        raise UpdateError(f"GitHub answered with an error ({e.code}).")
    except (urllib.error.URLError, OSError, ValueError):
        raise UpdateError("Could not reach GitHub. Check the internet connection.")


def http_download(url: str, dest: Path, progress: Optional[Callable[[float], None]] = None,
                  cancel: Optional[Callable[[], bool]] = None, limit: int = MAX_ZIP) -> None:
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    try:
        with urllib.request.urlopen(_request(url), timeout=30) as r, open(part, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            if total > limit:
                raise UpdateError("The update file is larger than expected, so it was not downloaded.")
            got = 0
            while True:
                chunk = r.read(1 << 20)
                if not chunk:
                    break
                got += len(chunk)
                if got > limit:
                    raise UpdateError("The update file is larger than expected, so it was not downloaded.")
                f.write(chunk)
                if progress and total:
                    progress(min(1.0, got / total))
                if cancel and cancel():
                    raise UpdateError("Cancelled.")
        os.replace(part, dest)
    except UpdateError:
        part.unlink(missing_ok=True)
        raise
    except (urllib.error.URLError, OSError):
        part.unlink(missing_ok=True)
        raise UpdateError("The download was interrupted. Check the internet connection and try again.")


# --------------------------------------------------------------------------- releases
def latest_release(repo: str, api_base: Optional[str] = None) -> Optional[dict]:
    """The newest published release, as {version, notes, page, zip_url, sha256, size, name} (or None)."""
    base = (api_base or os.environ.get("BOOTH_UPDATE_API") or API_BASE).rstrip("/")
    if not re.fullmatch(r"[\w.\-]+/[\w.\-]+", repo or ""):
        raise UpdateError("The update source is not set up correctly.")
    rel = http_json(f"{base}/repos/{repo}/releases/latest")
    if not isinstance(rel, dict) or rel.get("draft") or rel.get("prerelease"):
        return None
    assets = {a.get("name"): a for a in rel.get("assets") or [] if isinstance(a, dict)}
    man_asset = assets.get("manifest.json")
    if not man_asset or not man_asset.get("browser_download_url"):
        raise UpdateError("The newest release has no update information (manifest.json).")
    man = http_json(man_asset["browser_download_url"])
    name = man.get("app_zip") if isinstance(man, dict) else None
    sha = (man or {}).get("sha256", "")
    ver = (man or {}).get("version") or rel.get("tag_name", "")
    if not (name and name in assets and re.fullmatch(r"[0-9a-f]{64}", sha or "") and parse_version(ver)):
        raise UpdateError("The update information in the newest release is incomplete.")
    return {"version": ".".join(map(str, parse_version(ver))), "notes": (rel.get("body") or "").strip()[:4000],
            "page": rel.get("html_url", ""), "zip_url": assets[name]["browser_download_url"], "sha256": sha,
            "size": int(man.get("size") or assets[name].get("size") or 0), "name": name}


# --------------------------------------------------------------------------- unpacking
def safe_extract(zip_path: Path, dest: Path) -> list[str]:
    """Unpack an app zip into dest. Only MANAGED top-level names, no absolute paths or '..', no links."""
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    root = dest.resolve()
    names: set[str] = set()
    with zipfile.ZipFile(zip_path) as z:
        if sum(i.file_size for i in z.infolist()) > 2 * MAX_ZIP:
            raise UpdateError("The update unpacks to an unexpected size, so it was rejected.")
        for info in z.infolist():
            n = info.filename.replace("\\", "/")
            if not n or n.endswith("/") and not n.strip("/"):
                continue
            parts = [p for p in n.split("/") if p]
            if n.startswith("/") or ":" in parts[0] or ".." in parts or parts[0] not in MANAGED:
                raise UpdateError(f"The update contains an unexpected file ({n}) and was rejected.")
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                raise UpdateError("The update contains a link and was rejected.")
            target = (root / Path(*parts)).resolve()
            if root not in target.parents and target != root:
                raise UpdateError("The update contains an unsafe path and was rejected.")
            names.add(parts[0])
            if n.endswith("/"):
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)
    return sorted(names)


def stage(root: Path, rel: dict, progress: Optional[Callable[[float], None]] = None,
          cancel: Optional[Callable[[], bool]] = None) -> dict:
    """Download, verify and unpack a release into updates/pending/. Returns the pending manifest."""
    up = updates_dir(root)
    dl = up / "download"
    dl.mkdir(parents=True, exist_ok=True)
    zpath = dl / rel["name"]
    http_download(rel["zip_url"], zpath, progress, cancel)
    try:
        if sha256_file(zpath) != rel["sha256"]:
            raise UpdateError("The downloaded update did not match its checksum, so it was discarded.")
        tmp = up / "pending.tmp"
        shutil.rmtree(tmp, ignore_errors=True)
        names = safe_extract(zpath, tmp / "files")
        for req in REQUIRED:
            if not (tmp / "files" / req).is_file():
                raise UpdateError("The update is missing required files and was discarded.")
        got = read_version(tmp / "files")
        if got != rel["version"]:
            raise UpdateError(f"The update says it is {rel['version']} but contains {got}. It was discarded.")
        man = {"version": rel["version"], "notes": rel.get("notes", ""), "page": rel.get("page", ""), "names": names,
               "staged": time.time()}
        write_json(tmp / "manifest.json", man)
        final = up / "pending"
        shutil.rmtree(final, ignore_errors=True)
        os.replace(tmp, final)
        return man
    finally:
        zpath.unlink(missing_ok=True)
        shutil.rmtree(up / "pending.tmp", ignore_errors=True)


def pending(root: Path) -> Optional[dict]:
    """The update waiting to be applied, if it is still newer than what is installed."""
    man = read_json(updates_dir(root) / "pending" / "manifest.json")
    if isinstance(man, dict) and (updates_dir(root) / "pending" / "files").is_dir() \
            and is_newer(str(man.get("version", "")), read_version(root)):
        return man
    return None


def failed_versions(root: Path) -> dict:
    d = read_json(updates_dir(root) / "failed.json", {})
    return d if isinstance(d, dict) else {}


# --------------------------------------------------------------------------- the in-app updater
class Updater:
    """Holds update state for the running app. check() and download() are safe to call from request threads."""

    def __init__(self, root: Path, current: str, repo: str, auto: Callable[[], bool], managed: bool) -> None:
        self.root, self.current, self.repo, self.auto, self.managed = Path(root), current, repo, auto, managed
        self._lock = threading.Lock()
        self._cancel = False
        self.s = {"phase": "idle", "progress": 0.0, "latest": None, "notes": "", "page": "", "error": "",
                  "checked": None, "rel": None}

    # -- state
    def status(self) -> dict:
        with self._lock:
            s = dict(self.s)
        rel = s.pop("rel")
        pend = pending(self.root)
        failed = failed_versions(self.root)
        latest = s["latest"]
        s.update({
            "current": self.current, "repo": self.repo, "auto": bool(self.auto()), "can_restart": self.managed,
            "available": bool(latest and is_newer(latest, self.current)),
            "ready": pend["version"] if pend else None,
            "ready_notes": pend.get("notes", "") if pend else "",
            "failed": failed,
            "latest_failed_before": bool(latest and latest in failed),
        })
        if pend:
            s["phase"] = "ready" if s["phase"] != "downloading" else s["phase"]
        return s

    def _set(self, **kw) -> None:
        with self._lock:
            self.s.update(kw)

    # -- actions
    def check(self) -> dict:
        with self._lock:
            if self.s["phase"] in ("checking", "downloading"):
                return self.status_unlocked()
            self.s.update(phase="checking", error="")
        try:
            rel = latest_release(self.repo)
            if rel is None:
                self._set(phase="idle", latest=None, rel=None, checked=time.time())
            else:
                self._set(phase="idle", latest=rel["version"], notes=rel["notes"], page=rel["page"], rel=rel,
                          checked=time.time())
        except UpdateError as e:
            self._set(phase="idle", error=str(e), checked=time.time())
        return self.status()

    def status_unlocked(self) -> dict:
        return self.status()

    def download(self) -> dict:
        with self._lock:
            rel = self.s.get("rel")
            if self.s["phase"] == "downloading":
                pass
            elif not rel or not is_newer(rel["version"], self.current):
                raise UpdateError("There is no newer version to download. Check for updates first.")
            else:
                self._cancel = False
                self.s.update(phase="downloading", progress=0.0, error="")
                threading.Thread(target=self._run_download, args=(rel,), daemon=True, name="booth-update").start()
        return self.status()

    def _run_download(self, rel: dict) -> None:
        try:
            stage(self.root, rel, lambda p: self._set(progress=p), lambda: self._cancel)
            self._set(phase="idle", progress=1.0)
        except UpdateError as e:
            self._set(phase="idle", error=str(e))
        except Exception as e:              # never let a thread die silently
            self._set(phase="idle", error=f"The update could not be prepared ({e}).")

    def auto_tick(self) -> None:
        """Called now and then: check, and if the person allows it, download in the background."""
        if not self.auto():
            return
        st = self.check()
        if st["available"] and not st["ready"] and not st["latest_failed_before"] and not st["error"]:
            try:
                self.download()
            except UpdateError:
                pass


def start_background(updater: Updater, first_delay: float = 25.0, every: float = 12 * 3600.0) -> threading.Thread:
    def loop() -> None:
        time.sleep(first_delay)
        while True:
            try:
                updater.auto_tick()
            except Exception:
                pass
            time.sleep(every)
    t = threading.Thread(target=loop, daemon=True, name="booth-update-check")
    t.start()
    return t
