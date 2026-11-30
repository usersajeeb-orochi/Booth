"""Start Booth.

    python -m app                      open the app (what Start Booth.bat does)
    python -m app serve --no-browser   run without opening a browser window
    python -m app key [--new|--off]    show, create, replace or remove the API key
    python -m app connect              show how to connect Claude (add --claude-desktop to set it up)
    python -m app mcp                  tool server over stdin/stdout for Claude Desktop / Claude Code
"""
from __future__ import annotations

import argparse
import json
import logging
import logging.handlers
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

from .config import APP_DIR, APP_NAME, DEFAULT_PORT, LOGS, ROOT, VERSION, settings


def _setup_logging() -> None:
    fh = logging.handlers.RotatingFileHandler(LOGS / "booth.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(fh)
    sh = logging.StreamHandler(sys.stderr)
    sh.setFormatter(logging.Formatter("%(message)s"))
    sh.setLevel(logging.WARNING)
    root.addHandler(sh)


def _port_free(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 0)
        return s.connect_ex(("127.0.0.1", port)) != 0


def _is_booth(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=1.5) as r:
            return json.loads(r.read().decode()).get("app") == APP_NAME
    except Exception:
        return False


def _find_running() -> int | None:
    for p in range(DEFAULT_PORT, DEFAULT_PORT + 10):
        if _is_booth(p):
            return p
    return None


def _is_loopback(host: str) -> bool:
    return host in ("127.0.0.1", "localhost", "::1")


def _mark_healthy() -> None:
    """Tell setup/bootstrap.py this version started properly (it rolls an update back if this never appears)."""
    try:
        d = ROOT / "updates"
        d.mkdir(exist_ok=True)
        (d / "healthy.json").write_text(json.dumps({"version": VERSION, "at": time.time()}), encoding="utf-8")
    except OSError:
        pass


# --------------------------------------------------------------------------- serve
def serve(host: str, port0: int, open_browser: bool) -> int:
    _setup_logging()
    import uvicorn
    from . import access
    from .server import app

    port = port0
    for candidate in range(port0, port0 + 10):
        if _is_booth(candidate):
            print(f"{APP_NAME} is already running at http://127.0.0.1:{candidate}.")
            if open_browser:
                webbrowser.open(f"http://127.0.0.1:{candidate}")
            return 0
        if _port_free(candidate):
            port = candidate
            break
    else:
        print(f"No free port between {port0} and {port0 + 9}. Close other programs and try again.")
        return 1

    if not _is_loopback(host) and not access.current():
        key = access.create()
        print(f"\n  Listening beyond this computer needs an API key. One was created:\n  {key}\n")

    app.state.port = port
    config = uvicorn.Config(app, host=host, port=port, log_level="warning", access_log=False, timeout_keep_alive=30)
    server = uvicorn.Server(config)
    app.state.shutdown = lambda: setattr(server, "should_exit", True)
    url = f"http://127.0.0.1:{port}"
    print(f"\n  {APP_NAME} {VERSION} is running at {url}\n  Keep this window open while you work. Close it to quit.\n")
    if access.current():
        print(f"  API access is on. Claude can connect at {url}/mcp (see Settings, or run: python -m app connect)\n")

    def open_when_ready() -> None:
        for _ in range(80):
            if getattr(server, "started", False):
                break
            time.sleep(0.1)
        if getattr(server, "started", False):
            _mark_healthy()
        if open_browser and settings.all().get("open_browser", True):
            webbrowser.open(url)

    threading.Thread(target=open_when_ready, daemon=True).start()
    server.run()
    return int(getattr(app.state, "exit_code", 0) or 0)


# --------------------------------------------------------------------------- key / connect
def _snippets(key: str, port: int) -> dict:
    py = sys.executable
    spec = {"command": py, "args": ["-m", "app", "mcp"],
            "env": {"BOOTH_HOME": str(ROOT), "PYTHONPATH": str(APP_DIR.parent)}}
    url = f"http://127.0.0.1:{port}/mcp"
    q = lambda s: '"' + s.replace('"', '\\"') + '"'
    return {
        "spec": spec,
        "desktop": json.dumps({"mcpServers": {"booth": spec}}, indent=2),
        "code_stdio": f'claude mcp add booth -e BOOTH_HOME={q(str(ROOT))} -e PYTHONPATH={q(str(APP_DIR.parent))} -- {q(py)} -m app mcp',
        "code_http": f'claude mcp add --transport http booth {url} --header "Authorization: Bearer {key}"',
        "curl": f'curl -H "Authorization: Bearer {key}" http://127.0.0.1:{port}/api/voices',
    }


def claude_desktop_config_path() -> Path:
    override = os.environ.get("BOOTH_CLAUDE_CONFIG")
    if override:
        return Path(override)
    if sys.platform.startswith("win"):
        std = Path(os.environ.get("APPDATA", str(Path.home() / "AppData" / "Roaming"))) / "Claude" / "claude_desktop_config.json"
        if not std.exists():                                   # the Microsoft Store build keeps it elsewhere
            local = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
            for c in sorted(local.glob("Packages/Claude_*/LocalCache/Roaming/Claude/claude_desktop_config.json")):
                return c
        return std
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
    return Path.home() / ".config" / "Claude" / "claude_desktop_config.json"


def install_into_claude_desktop(spec: dict) -> str:
    """Add Booth to Claude Desktop's config, keeping a backup and every other setting."""
    path = claude_desktop_config_path()
    data: dict = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig") or "{}")
        except ValueError:
            raise SystemExit(f"Claude Desktop's config file is not valid JSON, so I left it alone:\n  {path}")
        if not isinstance(data, dict):
            raise SystemExit(f"Unexpected content in {path}; I left it alone.")
        backup = path.with_name(path.name + ".booth-backup")
        if not backup.exists():
            backup.write_bytes(path.read_bytes())
    servers = data.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        raise SystemExit(f"'mcpServers' in {path} is not an object; I left it alone.")
    servers["booth"] = spec
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return str(path)


def cmd_key(new: bool, off: bool) -> int:
    from . import access
    if off:
        if access.source() == "environment":
            print("The key comes from the BOOTH_API_KEY environment variable. Remove it there.")
            return 1
        access.revoke()
        print("API access is off. The old key no longer works.")
        return 0
    if access.source() == "environment" and new:
        print("The key comes from the BOOTH_API_KEY environment variable. Change it there.")
        return 1
    key = access.create(replace=new)
    print(key)
    return 0


def cmd_connect(desktop: bool) -> int:
    from . import access
    key = access.create()
    port = _find_running() or DEFAULT_PORT
    sn = _snippets(key, port)
    print(f"\nYour Booth API key:\n  {key}\n  (keep it private; it is stored in {ROOT / 'data' / 'api_key.json'})\n")
    if desktop:
        where = install_into_claude_desktop(sn["spec"])
        print(f"Added Booth to Claude Desktop ({where}).\nQuit Claude Desktop completely and open it again. Booth's tools then appear in the chat's tools menu.\n"
              "Booth starts itself when Claude first uses it.\n")
    else:
        print("Claude Desktop: run this again with --claude-desktop to set it up automatically, or paste this into\n"
              f"  {claude_desktop_config_path()}\n\n{sn['desktop']}\n")
    print("Claude Code, tools run by Claude on this computer (Booth starts itself):\n  " + sn["code_stdio"] + "\n")
    print("Claude Code, to a Booth that is already running:\n  " + sn["code_http"] + "\n")
    print("Any program (curl, Python...):\n  " + sn["curl"] + "\n")
    return 0


# --------------------------------------------------------------------------- stdio relay
def _start_server_detached() -> None:
    cmd = [sys.executable, "-m", "app", "serve", "--no-browser"]
    env = dict(os.environ, BOOTH_HOME=str(ROOT), PYTHONPATH=str(APP_DIR.parent))
    kw: dict = dict(cwd=str(APP_DIR.parent), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL)
    if sys.platform.startswith("win"):
        kw["creationflags"] = 0x00000008 | 0x00000200 | 0x08000000       # detached, new group, no window
    else:
        kw["start_new_session"] = True
    subprocess.Popen(cmd, **kw)


def cmd_mcp() -> int:
    """Relay JSON-RPC lines from stdin to Booth's /mcp endpoint (starting Booth if needed)."""
    from . import access
    key = access.create()
    state = {"port": None}
    lock = threading.Lock()
    out_lock = threading.Lock()

    def base() -> str:
        with lock:
            p = state["port"] or _find_running()
            if not p:
                _start_server_detached()
                for _ in range(300):
                    time.sleep(0.3)
                    p = _find_running()
                    if p:
                        break
            if not p:
                raise RuntimeError("Booth did not start. Open Start Booth.bat once to see what is wrong.")
            state["port"] = p
            return f"http://127.0.0.1:{p}"

    def emit(obj) -> None:
        with out_lock:
            sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
            sys.stdout.flush()

    def handle(line: str) -> None:
        rid = None
        try:
            msg = json.loads(line)
            rid = msg.get("id") if isinstance(msg, dict) else None
            for attempt in (0, 1):
                try:
                    req = urllib.request.Request(base() + "/mcp", data=line.encode("utf-8"), method="POST",
                                                 headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
                    with urllib.request.urlopen(req, timeout=1500) as r:
                        body = r.read()
                        if r.status == 202 or not body:
                            return
                        emit(json.loads(body))
                        return
                except urllib.error.HTTPError as e:
                    detail = e.read().decode("utf-8", "replace")[:300]
                    raise RuntimeError(f"Booth refused the request ({e.code}): {detail}")
                except (urllib.error.URLError, ConnectionError, socket.timeout):
                    state["port"] = None                      # Booth was closed meanwhile; start it again once
                    if attempt:
                        raise
        except Exception as e:
            if rid is not None:
                emit({"jsonrpc": "2.0", "id": rid, "error": {"code": -32000, "message": str(e)}})

    for line in sys.stdin:
        line = line.strip()
        if line:
            threading.Thread(target=handle, args=(line,), daemon=True).start()
    time.sleep(0.2)
    return 0


# --------------------------------------------------------------------------- entry
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd")
    sv = sub.add_parser("serve", help="run Booth")
    sv.add_argument("--host", default=os.environ.get("BOOTH_HOST", "127.0.0.1"))
    sv.add_argument("--port", type=int, default=DEFAULT_PORT)
    sv.add_argument("--no-browser", action="store_true")
    k = sub.add_parser("key", help="show or manage the API key")
    k.add_argument("--new", action="store_true", help="replace the key with a new one")
    k.add_argument("--off", action="store_true", help="turn API access off")
    c = sub.add_parser("connect", help="how to connect Claude")
    c.add_argument("--claude-desktop", action="store_true", help="add Booth to Claude Desktop's config")
    sub.add_parser("mcp", help="tool server on stdin/stdout")
    a = ap.parse_args(argv)
    if a.cmd == "key":
        return cmd_key(a.new, a.off)
    if a.cmd == "connect":
        return cmd_connect(a.claude_desktop)
    if a.cmd == "mcp":
        return cmd_mcp()
    if a.cmd == "serve":
        return serve(a.host, a.port, not a.no_browser)
    return serve(os.environ.get("BOOTH_HOST", "127.0.0.1"), DEFAULT_PORT, True)


if __name__ == "__main__":
    raise SystemExit(main())
