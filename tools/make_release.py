"""Build the release files into dist/.

    python tools/make_release.py            -> dist/Booth-app.zip, dist/Booth-<ver>.zip, dist/manifest.json, dist/notes.md

Booth-app.zip   what the in-app updater and Booth.exe download (program files only: see app/updater.py MANAGED)
Booth-<ver>.zip the whole folder, for people who prefer to unzip and run Install.bat
manifest.json   version + SHA-256 of Booth-app.zip, read by the updater before it downloads anything
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app import updater as U  # noqa: E402

SKIP_DIRS = {"runtime", "models", "logs", "updates", "dist", "build", ".git", ".github", "__pycache__", ".pytest_cache", "launcher", "tools", "assets"}
SKIP_UNDER = {"data", "output", "inbox", "exports", "voices"}          # keep the folder out; user content never ships
SKIP_FILES = {"api_key.json", ".DS_Store"}


def files(root: Path, only: tuple[str, ...] | None = None):
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root)
        parts = rel.parts
        if p.is_dir() or any(x in SKIP_DIRS for x in parts) or parts[0] in SKIP_UNDER or p.name in SKIP_FILES or p.suffix == ".pyc":
            continue
        if only is not None and parts[0] not in only:
            continue
        yield p, rel.as_posix()


def notes_for(version: str) -> str:
    log = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8") if (ROOT / "CHANGELOG.md").exists() else ""
    m = re.search(rf"^##\s+v?{re.escape(version)}\b[^\n]*\n(.*?)(?=^##\s|\Z)", log, re.M | re.S)
    return (m.group(1).strip() if m else f"Booth {version}") + "\n"


def write_zip(path: Path, items, prefix: str = "") -> None:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for p, rel in items:
            z.write(p, prefix + rel)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "dist"))
    ap.add_argument("--version", default=None, help="must match app/config.py; used to stop a tag/version mix-up")
    a = ap.parse_args()
    ver = U.read_version(ROOT)
    if a.version and a.version.lstrip("v") != ver:
        print(f"app/config.py says {ver} but {a.version} was asked for. Fix VERSION first.", file=sys.stderr)
        return 1
    if not U.parse_version(ver):
        print("VERSION is not a number like 2.2.0", file=sys.stderr)
        return 1
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    app_zip = out / "Booth-app.zip"
    write_zip(app_zip, files(ROOT, U.MANAGED))
    write_zip(out / f"Booth-{ver}.zip", files(ROOT), prefix="Booth/")
    # prove the updater accepts what we ship
    check = out / "_check"
    import shutil
    shutil.rmtree(check, ignore_errors=True)
    names = U.safe_extract(app_zip, check)
    for req in U.REQUIRED:
        if not (check / req).is_file():
            print(f"{req} is missing from the app zip", file=sys.stderr)
            return 1
    if U.read_version(check) != ver:
        print("version inside the zip differs", file=sys.stderr)
        return 1
    shutil.rmtree(check, ignore_errors=True)
    sha = U.sha256_file(app_zip)
    (out / "manifest.json").write_text(json.dumps({"version": ver, "app_zip": app_zip.name, "sha256": sha, "size": app_zip.stat().st_size,
                                                  "names": names}, indent=1), encoding="utf-8")
    (out / "notes.md").write_text(notes_for(ver), encoding="utf-8")
    print(f"Booth {ver}: {app_zip.name} {app_zip.stat().st_size // 1024} KB sha256 {sha[:12]}…")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
