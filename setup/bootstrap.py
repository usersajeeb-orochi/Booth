"""Starts Booth and keeps it updated. Standard library only; run it with the private Python in runtime\\venv.

    python setup/bootstrap.py run        apply a waiting update (if any), start Booth, restart it when it asks to
    python setup/bootstrap.py apply      only apply a waiting update
    python setup/bootstrap.py rollback   put the previous version back

Safety: before an update is swapped in, the old files are copied to updates/backup/. The new version must report
"healthy" (the app writes updates/healthy.json once its server is listening) within HEALTH_SECONDS. If it exits or
stays silent, the old files are put back, the version is recorded in updates/failed.json (it is not retried
automatically) and the old version starts instead.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(os.environ.get("BOOTH_HOME") or Path(__file__).resolve().parent.parent).resolve()
sys.path.insert(0, str(ROOT))
from app import updater as U                      # noqa: E402  (stdlib-only module)

UP = U.updates_dir(ROOT)
RESTART_CODE = 75
HEALTH_SECONDS = int(os.environ.get("BOOTH_HEALTH_SECONDS", "90"))
KEEP_BACKUPS = 2


def say(msg: str) -> None:
    print(msg, flush=True)


def venv_python() -> Path:
    win = ROOT / "runtime" / "venv" / "Scripts" / "python.exe"
    return win if win.exists() else ROOT / "runtime" / "venv" / "bin" / "python"


# --------------------------------------------------------------------------- swap files
def _move(src: Path, dst: Path) -> None:
    if dst.exists():
        shutil.rmtree(dst, ignore_errors=True) if dst.is_dir() else dst.unlink()
    dst.parent.mkdir(parents=True, exist_ok=True)
    os.replace(src, dst)


def apply_pending() -> str | None:
    """Swap a staged update in. Returns the new version, or None if nothing was applied."""
    man = U.pending(ROOT)
    if not man:
        return None
    old = U.read_version(ROOT)
    new = man["version"]
    files = UP / "pending" / "files"
    backup = UP / "backup" / old
    shutil.rmtree(backup, ignore_errors=True)
    backup.mkdir(parents=True)
    names = [n for n in man.get("names", []) if n in U.MANAGED]
    say(f"Updating Booth {old} -> {new} ...")
    done: list[str] = []
    try:
        for n in names:                                   # keep the old copy first
            cur = ROOT / n
            if cur.exists():
                (shutil.copytree(cur, backup / n) if cur.is_dir() else shutil.copy2(cur, backup / n))
        for n in names:
            src = files / n
            dst = ROOT / n
            if dst.is_dir() and not dst.is_symlink():
                shutil.rmtree(dst)
            elif dst.exists():
                dst.unlink()
            shutil.copytree(src, dst) if src.is_dir() else shutil.copy2(src, dst)
            done.append(n)
    except Exception as e:
        say(f"The update could not be applied ({e}). Putting the old version back.")
        _restore(backup, names)
        return None
    U.write_json(UP / "applied.json", {"from": old, "to": new, "at": time.time(), "names": names})
    (UP / "healthy.json").unlink(missing_ok=True)
    shutil.rmtree(UP / "pending", ignore_errors=True)
    _prune_backups(keep=old)
    return new


def _restore(backup: Path, names: list[str]) -> None:
    for n in names:
        b = backup / n
        dst = ROOT / n
        if dst.is_dir() and not dst.is_symlink():
            shutil.rmtree(dst, ignore_errors=True)
        elif dst.exists():
            dst.unlink()
        if b.exists():
            shutil.copytree(b, dst) if b.is_dir() else shutil.copy2(b, dst)


def _prune_backups(keep: str) -> None:
    base = UP / "backup"
    if not base.is_dir():
        return
    dirs = sorted((d for d in base.iterdir() if d.is_dir()), key=lambda d: d.stat().st_mtime, reverse=True)
    for d in dirs[KEEP_BACKUPS:]:
        if d.name != keep:
            shutil.rmtree(d, ignore_errors=True)


def rollback(reason: str = "") -> bool:
    """Put the last applied update's backup back. Records the bad version so it is not retried on its own."""
    ap = U.read_json(UP / "applied.json")
    if not isinstance(ap, dict):
        say("There is no earlier version to go back to.")
        return False
    backup = UP / "backup" / ap["from"]
    if not backup.is_dir():
        say("The backup of the earlier version is missing.")
        return False
    say(f"Going back to Booth {ap['from']}" + (f" ({reason})" if reason else "") + " ...")
    _restore(backup, ap.get("names", []))
    failed = U.failed_versions(ROOT)
    failed[ap["to"]] = {"at": time.time(), "reason": reason or "rolled back"}
    U.write_json(UP / "failed.json", failed)
    (UP / "applied.json").unlink(missing_ok=True)
    (UP / "healthy.json").unlink(missing_ok=True)
    return True


# --------------------------------------------------------------------------- dependencies
def _lock_path() -> Path:
    site = ROOT / "runtime" / "venv" / "Lib" / "site-packages"
    clone = site.is_dir() and any(site.glob("chatterbox*"))
    return ROOT / "requirements" / ("clone.lock.txt" if clone else "base.lock.txt")


def ensure_deps() -> None:
    """If an update changed the pinned packages, install them (ready-made wheels only, hashes required)."""
    lock = _lock_path()
    if not lock.is_file() or not venv_python().exists():
        return
    sha = hashlib.sha256(lock.read_bytes()).hexdigest()
    mark = ROOT / "runtime" / "deps.json"
    cur = U.read_json(mark, {})
    if cur.get("sha") == sha:
        return
    if not cur:                                   # first run of the updater: what is installed matches this lock
        U.write_json(mark, {"lock": lock.name, "sha": sha})
        return
    uv = ROOT / "runtime" / "uv" / ("uv.exe" if os.name == "nt" else "uv")
    if not uv.exists():
        say("This update needs new components, but the installer tool is missing. Run Install.bat once.")
        return
    say("This update needs new components. Installing them (this can take a few minutes) ...")
    env = dict(os.environ, UV_CACHE_DIR=str(ROOT / "runtime" / "cache"), UV_PYTHON_INSTALL_DIR=str(ROOT / "runtime" / "python"))
    r = subprocess.run([str(uv), "pip", "install", "--python", str(venv_python()), "--no-deps", "--require-hashes",
                        "--only-binary", ":all:", "-r", str(lock)], env=env)
    if r.returncode == 0:
        wheels = ROOT / "setup" / "wheels"
        for w in sorted(wheels.glob("*.whl")) if wheels.is_dir() else []:
            subprocess.run([str(uv), "pip", "install", "--python", str(venv_python()), "--no-deps", str(w)], env=env)
        U.write_json(mark, {"lock": lock.name, "sha": sha})
    else:
        raise RuntimeError("The new components could not be installed.")


# --------------------------------------------------------------------------- run
def _healthy(version: str) -> bool:
    d = U.read_json(UP / "healthy.json")
    return isinstance(d, dict) and d.get("version") == version


def start(argv: list[str]) -> subprocess.Popen:
    env = dict(os.environ, BOOTH_HOME=str(ROOT), BOOTH_MANAGED="1", HF_HUB_DISABLE_TELEMETRY="1", PYTHONPATH=str(ROOT))
    return subprocess.Popen([str(venv_python()), "-m", "app", *argv], cwd=str(ROOT), env=env)


def run(argv: list[str]) -> int:
    if not venv_python().exists():
        say("Booth is not installed yet. Run Install.bat first.")
        return 1
    fresh_failures = 0
    first = True
    while True:
        applied = None
        try:
            applied = apply_pending()
            ensure_deps()
        except Exception as e:
            say(f"Update step failed: {e}")
            if applied and rollback(str(e)):
                applied = None
        version = U.read_version(ROOT)
        proc = start(argv if first else (["serve", "--no-browser"] if not argv else argv))   # the open page reloads itself
        first = False
        deadline = time.time() + HEALTH_SECONDS
        verdict = None
        while verdict is None:
            code = proc.poll()
            if _healthy(version):
                verdict = "ok"                              # it reported healthy (even if it has already finished)
            elif code is not None:
                verdict = "exit"
            elif applied and time.time() > deadline:
                verdict = "silent"
            else:
                time.sleep(0.5)
        if verdict == "ok":
            code = proc.wait()
        elif verdict == "silent":
            proc.terminate()
            try:
                proc.wait(15)
            except subprocess.TimeoutExpired:
                proc.kill()
            code = 1
        if applied and verdict != "ok":
            # the new version never became healthy: go back to the old one and start it
            if rollback(f"{applied} did not start"):
                fresh_failures += 1
                if fresh_failures < 3:
                    continue
            return 1
        if code == RESTART_CODE:
            continue
        return code


def main() -> int:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    if cmd == "run":
        return run(sys.argv[2:])
    if cmd == "apply":
        v = apply_pending()
        say(f"Now on Booth {v}." if v else "No update is waiting.")
        return 0
    if cmd == "rollback":
        return 0 if rollback("asked to") else 1
    say(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
