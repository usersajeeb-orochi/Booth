"""API access: one secret key lets programs (Claude, scripts) use Booth. Off until you create a key.

The key lives in data/api_key.json (or the BOOTH_API_KEY environment variable). The browser UI never needs it.
"""
from __future__ import annotations

import hmac
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Optional

from .config import DATA, read_json, write_json

KEY_FILE = DATA / "api_key.json"
PREFIX = "bth_"
_lock = threading.Lock()
_fails: dict[str, list[float]] = {}


def _from_env() -> Optional[str]:
    k = (os.environ.get("BOOTH_API_KEY") or "").strip()
    return k if len(k) >= 16 else None


def current() -> Optional[str]:
    """The active key, or None when API access is off."""
    env = _from_env()
    if env:
        return env
    d = read_json(KEY_FILE, None)
    k = d.get("key") if isinstance(d, dict) else None
    return k if isinstance(k, str) and len(k) >= 16 else None


def source() -> str:
    return "environment" if _from_env() else ("file" if current() else "none")


def create(replace: bool = False) -> str:
    """Make a key (or keep the existing one unless replace=True)."""
    with _lock:
        if not replace:
            have = current()
            if have:
                return have
        key = PREFIX + secrets.token_urlsafe(30)
        write_json(KEY_FILE, {"key": key, "created": time.time()})
        try:
            os.chmod(KEY_FILE, 0o600)
        except OSError:
            pass
        return key


def revoke() -> None:
    with _lock:
        try:
            Path(KEY_FILE).unlink()
        except FileNotFoundError:
            pass


def mask(key: Optional[str]) -> str:
    return "" if not key else key[:6] + "…" + key[-4:]


def _extract(headers: dict) -> Optional[str]:
    auth = headers.get("authorization", "")
    if auth[:7].lower() == "bearer ":
        return auth[7:].strip()
    return (headers.get("x-api-key") or "").strip() or None


def check(headers: dict, client: str = "") -> str:
    """'none' (no credentials sent), 'ok', or 'bad'. Wrong guesses are rate limited per client."""
    given = _extract(headers)
    if not given:
        return "none"
    now = time.time()
    with _lock:
        recent = [t for t in _fails.get(client, []) if now - t < 60]
        _fails[client] = recent
        if len(recent) >= 12:
            return "bad"
    key = current()
    ok = bool(key) and hmac.compare_digest(given.encode(), key.encode())
    if not ok:
        with _lock:
            _fails.setdefault(client, []).append(now)
        return "bad"
    return "ok"
