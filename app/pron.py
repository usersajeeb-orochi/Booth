"""The user's pronunciation list (find -> say instead), stored as JSON."""
from __future__ import annotations

import threading

from .config import DATA, read_json, write_json
from .textproc import DEFAULT_PRONUNCIATIONS

FILE = DATA / "pronunciations.json"
_lock = threading.Lock()


def load() -> list[dict]:
    with _lock:
        data = read_json(FILE, None)
        if data is None:
            data = [dict(e, ci=False, on=True) for e in DEFAULT_PRONUNCIATIONS]
            write_json(FILE, data)
        return data


def save(entries: list[dict]) -> list[dict]:
    clean = []
    seen = set()
    for e in entries:
        src = (e.get("from") or "").strip()
        if not src or (src, bool(e.get("ci"))) in seen:
            continue
        seen.add((src, bool(e.get("ci"))))
        clean.append({"from": src, "to": str(e.get("to", "")), "ci": bool(e.get("ci")), "on": e.get("on") is not False})
    with _lock:
        write_json(FILE, clean)
    return clean
