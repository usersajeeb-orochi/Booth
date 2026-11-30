"""Paths, version and persisted settings."""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
from pathlib import Path

APP_NAME = "Booth"
VERSION = "2.2.0"

APP_DIR = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("BOOTH_HOME") or APP_DIR.parent).resolve()
WEB_DIR = APP_DIR / "web"

DATA = ROOT / "data"
OUTPUT = ROOT / "output"
CACHE = DATA / "cache"
MUSIC = DATA / "music"
PREVIEWS = DATA / "previews"
EDITS = DATA / "edits"
TRANSCRIPTS = DATA / "transcripts"
LOGS = DATA / "logs"
VOICES = ROOT / "voices"
INBOX = ROOT / "inbox"          # files Claude (or any API client) may read by name
EXPORTS = ROOT / "exports"      # files produced for API clients
MODELS = ROOT / "models"

for _d in (DATA, OUTPUT, CACHE, MUSIC, PREVIEWS, EDITS, TRANSCRIPTS, LOGS, VOICES, INBOX, EXPORTS):
    _d.mkdir(parents=True, exist_ok=True)

# Model downloads live inside the app folder so "delete the folder" removes everything.
os.environ.setdefault("HF_HOME", str(MODELS))
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")

DEFAULT_PORT = int(os.environ.get("BOOTH_PORT", "7861"))

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


def slugify(text: str, fallback: str = "untitled", limit: int = 48) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "-", text or "").strip("-").lower()[:limit].strip("-")
    return s or fallback


def write_json(path: Path, obj) -> None:
    """Atomic JSON write: a crash can never leave a half-written file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


DEFAULT_SETTINGS = {
    "theme": "system",            # system | light | dark
    "device": "auto",             # auto | cpu | cuda
    "voice": "kokoro:af_heart",
    "speed": 1.0,
    "pause_scale": 1.0,
    "loudness": -16,              # LUFS target, or null for off
    "eq": "neutral",
    "leveler": 0.35,
    "reaction_strength": 1.0,
    "formats": ["mp3", "wav"],
    "mp3_kbps": 192,
    "caption_style": "standard",
    "caption_max_chars": 42,
    "cache_limit_mb": 2048,
    "open_browser": True,
    "auto_update": True,          # check GitHub for new versions and download them quietly
}


class Settings:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()
        self._data = dict(DEFAULT_SETTINGS)
        saved = read_json(path, {}) or {}
        for k, v in saved.items():
            if k in DEFAULT_SETTINGS:
                self._data[k] = v

    def all(self) -> dict:
        with self._lock:
            return dict(self._data)

    def update(self, patch: dict) -> dict:
        with self._lock:
            for k, v in patch.items():
                if k in DEFAULT_SETTINGS:
                    self._data[k] = v
            write_json(self.path, self._data)
            return dict(self._data)


settings = Settings(DATA / "settings.json")
