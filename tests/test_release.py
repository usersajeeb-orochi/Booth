"""Release files and the Booth.exe first-run download (run from source; PyInstaller itself only runs in CI)."""
import hashlib
import importlib
import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "launcher"))
from app import updater as U  # noqa: E402
from test_updater import Fake  # noqa: E402,F401


@pytest.fixture(scope="module")
def dist(tmp_path_factory):
    out = tmp_path_factory.mktemp("dist")
    r = subprocess.run([sys.executable, str(ROOT / "tools" / "make_release.py"), "--out", str(out)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return out


def test_release_files(dist):
    man = json.loads((dist / "manifest.json").read_text())
    assert man["version"] == U.read_version(ROOT)
    assert man["sha256"] == hashlib.sha256((dist / "Booth-app.zip").read_bytes()).hexdigest()
    names = zipfile.ZipFile(dist / "Booth-app.zip").namelist()
    assert all(n.split("/")[0] in U.MANAGED for n in names)
    assert not any("api_key" in n or n.endswith(".pyc") for n in names)
    full = zipfile.ZipFile(dist / f"Booth-{man['version']}.zip").namelist()
    assert "Booth/Start Booth.bat" in full and "Booth/Install.bat" in full
    assert not any(n.startswith(("Booth/data/", "Booth/runtime/", "Booth/models/")) for n in full)
    assert man["version"] in (dist / "notes.md").read_text() or "Booth" in (dist / "notes.md").read_text()


def test_version_mismatch_refused(tmp_path):
    r = subprocess.run([sys.executable, str(ROOT / "tools" / "make_release.py"), "--out", str(tmp_path), "--version", "v0.0.1"], capture_output=True, text=True)
    assert r.returncode == 1


def test_launcher_version():
    r = subprocess.run([sys.executable, str(ROOT / "launcher" / "booth_launcher.py"), "--version"], capture_output=True, text=True)
    assert r.returncode == 0 and "Booth launcher" in r.stdout


def test_launcher_first_run_download(dist, tmp_path, monkeypatch):
    f = Fake()
    try:
        f.zip = (dist / "Booth-app.zip").read_bytes()
        f.sha = hashlib.sha256(f.zip).hexdigest()
        f.version = U.read_version(ROOT)
        monkeypatch.setenv("BOOTH_UPDATE_API", f"http://127.0.0.1:{f.port}")
        L = importlib.import_module("booth_launcher")
        monkeypatch.setattr(L, "REPO", "o/r")
        home = tmp_path / "Booth"
        home.mkdir()
        assert not L.installed(home)
        L.fetch_app(home)
        assert L.installed(home)
        assert (home / "Start Booth.bat").is_file() and (home / "Connect Claude.bat").is_file()
        assert U.read_version(home) == f.version
        assert not (home / "updates" / "download" / "Booth-app.zip").exists()
    finally:
        f.close()
