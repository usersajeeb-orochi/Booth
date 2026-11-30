"""Update engine: version rules, checksum and zip safety, staging, applying, rollback. A fake GitHub runs locally."""
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "setup"))
from app import updater as U  # noqa: E402


def make_zip(version="9.9.9", extra=None, drop=None, evil=None):
    files = {
        "app/__init__.py": "",
        "app/__main__.py": "print('hi')\n",
        "app/config.py": f'VERSION = "{version}"\n',
        "app/server.py": "x = 1\n",
        "setup/bootstrap.py": "y = 2\n",
        "README.md": f"v{version}\n",
    }
    files.update(extra or {})
    for d in drop or []:
        files.pop(d, None)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n, c in files.items():
            z.writestr(n, c)
        if evil:
            z.writestr(evil, "bad")
    return buf.getvalue()


class Fake:
    """A tiny stand-in for GitHub's API plus the download host."""
    def __init__(self):
        self.zip = make_zip()
        self.sha = hashlib.sha256(self.zip).hexdigest()
        self.version = "9.9.9"
        self.draft = False
        self.hits = []
        me = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a): pass

            def _send(self, code, body, ctype="application/json"):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                me.hits.append(self.path)
                base = f"http://127.0.0.1:{me.port}"
                if self.path == "/repos/o/r/releases/latest":
                    rel = {"tag_name": f"v{me.version}", "draft": me.draft, "prerelease": False, "body": "Notes here",
                           "html_url": base + "/rel", "assets": [
                               {"name": "manifest.json", "browser_download_url": base + "/manifest.json"},
                               {"name": "Booth-app.zip", "browser_download_url": base + "/Booth-app.zip", "size": len(me.zip)}]}
                    return self._send(200, json.dumps(rel).encode())
                if self.path == "/manifest.json":
                    return self._send(200, json.dumps({"version": me.version, "app_zip": "Booth-app.zip",
                                                       "sha256": me.sha, "size": len(me.zip)}).encode())
                if self.path == "/Booth-app.zip":
                    return self._send(200, me.zip, "application/zip")
                self._send(404, b"{}")

        self.srv = HTTPServer(("127.0.0.1", 0), H)
        self.port = self.srv.server_port
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()


@pytest.fixture()
def fake(monkeypatch):
    f = Fake()
    monkeypatch.setenv("BOOTH_UPDATE_API", f"http://127.0.0.1:{f.port}")
    yield f
    f.close()


@pytest.fixture()
def home(tmp_path):
    """An installed Booth at 2.0.0."""
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "config.py").write_text('VERSION = "2.0.0"\n')
    (tmp_path / "app" / "old_only.py").write_text("old\n")
    (tmp_path / "setup").mkdir()
    (tmp_path / "README.md").write_text("v2.0.0\n")
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "mine.txt").write_text("keep me")
    return tmp_path


def test_versions():
    assert U.parse_version("v2.10.3") == (2, 10, 3)
    assert U.parse_version("garbage") == ()
    assert U.is_newer("2.10.0", "2.9.9")
    assert not U.is_newer("2.1.0", "2.1.0")
    assert not U.is_newer("2.0.9", "2.1.0")
    assert not U.is_newer("nonsense", "2.1.0")


def test_latest_release_and_stage(fake, home):
    rel = U.latest_release("o/r")
    assert rel["version"] == "9.9.9" and rel["notes"] == "Notes here" and rel["sha256"] == fake.sha
    man = U.stage(home, rel)
    assert man["version"] == "9.9.9" and "app" in man["names"]
    assert (home / "updates" / "pending" / "files" / "app" / "config.py").is_file()
    assert U.pending(home)["version"] == "9.9.9"
    assert not (home / "updates" / "download" / "Booth-app.zip").exists()      # the zip is removed after unpacking


def test_draft_and_missing_manifest(fake):
    fake.draft = True
    assert U.latest_release("o/r") is None
    with pytest.raises(U.UpdateError):
        U.latest_release("bad repo!")


def test_unreachable_is_friendly(monkeypatch):
    monkeypatch.setenv("BOOTH_UPDATE_API", "http://127.0.0.1:9")
    with pytest.raises(U.UpdateError, match="Could not reach GitHub"):
        U.latest_release("o/r")


def test_hash_mismatch_is_discarded(fake, home):
    rel = U.latest_release("o/r")
    rel["sha256"] = "0" * 64
    with pytest.raises(U.UpdateError, match="checksum"):
        U.stage(home, rel)
    assert U.pending(home) is None
    assert not list((home / "updates" / "download").glob("*"))


@pytest.mark.parametrize("evil", ["../evil.txt", "/abs.txt", "app/../../x.txt", "runtime/python.exe", "data/mine.txt", "C:/win.txt"])
def test_unsafe_zip_rejected(tmp_path, evil):
    z = tmp_path / "a.zip"
    z.write_bytes(make_zip(evil=evil))
    with pytest.raises(U.UpdateError):
        U.safe_extract(z, tmp_path / "out")
    assert not (tmp_path / "evil.txt").exists()


def test_symlink_rejected(tmp_path):
    z = tmp_path / "a.zip"
    with zipfile.ZipFile(z, "w") as zf:
        i = zipfile.ZipInfo("app/link")
        i.external_attr = (0o120777 << 16)
        zf.writestr(i, "/etc/passwd")
    with pytest.raises(U.UpdateError, match="link"):
        U.safe_extract(z, tmp_path / "out")


def test_incomplete_or_wrong_version_zip(fake, home):
    fake.zip = make_zip(drop=["app/server.py"]); fake.sha = hashlib.sha256(fake.zip).hexdigest()
    with pytest.raises(U.UpdateError, match="missing"):
        U.stage(home, U.latest_release("o/r"))
    fake.zip = make_zip(version="9.0.0"); fake.sha = hashlib.sha256(fake.zip).hexdigest()
    with pytest.raises(U.UpdateError, match="contains 9.0.0"):
        U.stage(home, U.latest_release("o/r"))


def test_older_staged_update_is_ignored(fake, home):
    U.stage(home, U.latest_release("o/r"))
    (home / "app" / "config.py").write_text('VERSION = "10.0.0"\n')
    assert U.pending(home) is None


def _bootstrap(home, monkeypatch):
    monkeypatch.setenv("BOOTH_HOME", str(home))
    import importlib
    import bootstrap
    return importlib.reload(bootstrap)


def test_apply_keeps_user_data_and_backs_up(fake, home, monkeypatch):
    U.stage(home, U.latest_release("o/r"))
    b = _bootstrap(home, monkeypatch)
    assert b.apply_pending() == "9.9.9"
    assert U.read_version(home) == "9.9.9"
    assert not (home / "app" / "old_only.py").exists()                         # whole folders are replaced
    assert (home / "data" / "mine.txt").read_text() == "keep me"
    assert (home / "updates" / "backup" / "2.0.0" / "app" / "old_only.py").is_file()
    assert not (home / "updates" / "pending").exists()
    assert b.apply_pending() is None


def test_rollback_restores_and_blocks_retry(fake, home, monkeypatch):
    U.stage(home, U.latest_release("o/r"))
    b = _bootstrap(home, monkeypatch)
    b.apply_pending()
    assert b.rollback("did not start")
    assert U.read_version(home) == "2.0.0" and (home / "app" / "old_only.py").is_file()
    assert (home / "README.md").read_text() == "v2.0.0\n"
    assert "9.9.9" in U.failed_versions(home)
    assert not b.rollback()                                                    # nothing left to undo


def test_updater_class_and_auto_skips_failed(fake, home):
    state = {"auto": False}
    up = U.Updater(home, "2.0.0", "o/r", lambda: state["auto"], True)
    up.auto_tick()
    assert fake.hits == []                                                     # auto off: no network at all
    st = up.check()
    assert st["available"] and st["latest"] == "9.9.9" and not st["ready"] and not st["error"]
    up.download()
    for _ in range(100):
        if up.status()["ready"]:
            break
        import time; time.sleep(0.05)
    st = up.status()
    assert st["ready"] == "9.9.9" and st["ready_notes"] == "Notes here"
    with pytest.raises(U.UpdateError):
        U.Updater(home, "9.9.9", "o/r", lambda: True, True).download()         # nothing newer than itself


def test_auto_tick_downloads_unless_version_failed(fake, home):
    up = U.Updater(home, "2.0.0", "o/r", lambda: True, True)
    U.write_json(home / "updates" / "failed.json", {"9.9.9": {"reason": "x"}})
    up.auto_tick()
    assert not up.status()["ready"]                                            # a version that failed before is not retried
    U.write_json(home / "updates" / "failed.json", {})
    up.auto_tick()
    import time
    for _ in range(100):
        if up.status()["ready"]:
            break
        time.sleep(0.05)
    assert up.status()["ready"] == "9.9.9"


def test_bootstrap_run_end_to_end(fake, tmp_path):
    """Real subprocess: a new version that starts gets kept; one that crashes is rolled back."""
    def build(good: bool):
        h = tmp_path / ("good" if good else "bad")
        (h / "app").mkdir(parents=True); (h / "setup").mkdir()
        shutil.copy(ROOT / "setup" / "bootstrap.py", h / "setup" / "bootstrap.py")
        shutil.copy(ROOT / "app" / "updater.py", h / "app" / "updater.py")
        (h / "app" / "__init__.py").write_text("")
        (h / "app" / "config.py").write_text('VERSION = "2.0.0"\n')
        main_old = ("import json,sys,time,pathlib\nfrom app.config import VERSION\nd=pathlib.Path('updates');d.mkdir(exist_ok=True)\n"
                    "(d/'healthy.json').write_text(json.dumps({'version':VERSION}))\nsys.exit(75 if VERSION=='2.0.0' and pathlib.Path('want_restart').exists() and not pathlib.Path('did').exists() and not pathlib.Path('did').write_text('1') else 0)\n")
        (h / "app" / "__main__.py").write_text(main_old)
        (h / "app" / "server.py").write_text("")
        py = h / "runtime" / "venv" / "bin"; py.mkdir(parents=True)
        os.symlink(sys.executable, py / "python")
        return h

    def stage_into(h, good):
        z = make_zip(extra={"app/__main__.py": (build_main_new(good))})
        fake.zip = z; fake.sha = hashlib.sha256(z).hexdigest()
        U.stage(h, U.latest_release("o/r"))

    def build_main_new(good):
        if good:
            return "import json,pathlib\nfrom app.config import VERSION\nd=pathlib.Path('updates');d.mkdir(exist_ok=True)\n(d/'healthy.json').write_text(json.dumps({'version':VERSION}))\n"
        return "raise SystemExit(3)\n"

    env = dict(os.environ, BOOTH_HEALTH_SECONDS="5")
    env.pop("BOOTH_HOME", None)
    for good in (True, False):
        h = build(good)
        stage_into(h, good)
        r = subprocess.run([sys.executable, str(h / "setup" / "bootstrap.py"), "run"], cwd=h, env=dict(env, BOOTH_HOME=str(h)),
                           capture_output=True, text=True, timeout=60)
        if good:
            assert U.read_version(h) == "9.9.9", r.stdout + r.stderr
            assert r.returncode == 0
        else:
            assert U.read_version(h) == "2.0.0", r.stdout + r.stderr
            assert "9.9.9" in U.failed_versions(h)


# --------------------------------------------------------------------------- HTTP routes
def test_update_routes(client, headers, fake, monkeypatch):
    from app.server import updater
    monkeypatch.setattr(updater, "repo", "o/r")
    monkeypatch.setattr(updater, "current", "2.0.0")
    st = client.get("/api/update", headers=headers).json()
    assert st["current"] == "2.0.0" and st["ready"] is None and "auto" in st
    st = client.post("/api/update/check", headers=headers).json()
    assert st["available"] and st["latest"] == "9.9.9"
    assert client.post("/api/update/restart", headers=headers).status_code == 400    # nothing staged / not managed
    s = client.put("/api/settings", json={"auto_update": False}, headers=headers).json()
    assert s["auto_update"] is False
    client.put("/api/settings", json={"auto_update": True}, headers=headers)


def test_key_cannot_drive_updates(client, headers, monkeypatch):
    from app import access
    key = access.create()
    h = {"Authorization": f"Bearer {key}"}
    assert client.get("/api/update", headers=h).status_code == 200
    assert client.post("/api/update/check", headers=h).status_code == 403
    assert client.post("/api/update/download", headers=h).status_code == 403
    assert client.post("/api/update/restart", headers=h).status_code == 403
