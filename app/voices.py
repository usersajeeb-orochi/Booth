"""Voice catalogue: built-in Kokoro voices, saved blends and cloned voices.

Voice ids look like  kokoro:af_heart   blend:night-desk   clone:my-voice
Scripts may also use friendly names in [voice ...] directives: "Adam", "Heart", "kokoro:am_adam", "Night Desk".
"""
from __future__ import annotations

import io
import json
import re
import shutil
import threading
from dataclasses import dataclass, field
from typing import Optional

import numpy as np

from . import audio
from .config import SLUG_RE, VOICES, read_json, slugify, write_json

BLENDS_FILE = VOICES / "blends.json"
CLONES_DIR = VOICES / "clones"
CLONES_DIR.mkdir(parents=True, exist_ok=True)
_lock = threading.Lock()


@dataclass
class VoiceSpec:
    id: str
    engine: str                              # kokoro | chatterbox | mock
    label: str
    parts: dict = field(default_factory=dict)   # kokoro: {"af_heart": 0.6, ...}
    lang: str = "a"                          # kokoro pipeline: a = US English, b = UK English
    ref_path: str = ""                       # chatterbox reference clip
    exaggeration: float = 0.5
    cfg: float = 0.5

    def signature(self) -> str:
        if self.engine == "chatterbox":
            ref = self.ref_path
            try:
                import hashlib
                with open(ref, "rb") as f:
                    ref = hashlib.sha1(f.read()).hexdigest()
            except OSError:
                pass
            return f"cb:{ref}:{self.exaggeration:.2f}:{self.cfg:.2f}"
        return "k:" + ",".join(f"{k}={v:.3f}" for k, v in sorted(self.parts.items())) + f":{self.lang}"


# (id, label, gender, accent, character)
KOKORO_VOICES = [
    ("af_heart", "Heart", "female", "US", "Warm, expressive. The best all-rounder."),
    ("af_bella", "Bella", "female", "US", "Bright and energetic."),
    ("af_nicole", "Nicole", "female", "US", "Soft, close-mic, ASMR-like."),
    ("af_sarah", "Sarah", "female", "US", "Friendly and clear."),
    ("af_sky", "Sky", "female", "US", "Light and young."),
    ("af_nova", "Nova", "female", "US", "Smooth, modern."),
    ("af_jessica", "Jessica", "female", "US", "Casual and conversational."),
    ("af_river", "River", "female", "US", "Calm and even."),
    ("af_aoede", "Aoede", "female", "US", "Melodic, storyteller."),
    ("af_kore", "Kore", "female", "US", "Confident, direct."),
    ("af_alloy", "Alloy", "female", "US", "Neutral, informative."),
    ("am_adam", "Adam", "male", "US", "Steady, documentary."),
    ("am_michael", "Michael", "male", "US", "Friendly, mid-range."),
    ("am_eric", "Eric", "male", "US", "Clear, matter-of-fact."),
    ("am_fenrir", "Fenrir", "male", "US", "Strong, authoritative."),
    ("am_liam", "Liam", "male", "US", "Young and relaxed."),
    ("am_onyx", "Onyx", "male", "US", "Deep and resonant."),
    ("am_puck", "Puck", "male", "US", "Lively, playful."),
    ("am_echo", "Echo", "male", "US", "Neutral, newsy."),
    ("bf_emma", "Emma", "female", "UK", "Polished British."),
    ("bf_isabella", "Isabella", "female", "UK", "Warm British."),
    ("bf_alice", "Alice", "female", "UK", "Crisp British."),
    ("bf_lily", "Lily", "female", "UK", "Gentle British."),
    ("bm_george", "George", "male", "UK", "Classic British narrator."),
    ("bm_daniel", "Daniel", "male", "UK", "Friendly British."),
    ("bm_lewis", "Lewis", "male", "UK", "Measured British."),
    ("bm_fable", "Fable", "male", "UK", "Story-time British."),
]
KOKORO_IDS = {v[0] for v in KOKORO_VOICES}
_BY_LABEL = {v[1].lower(): v[0] for v in KOKORO_VOICES}

# Starting points; they are real blends (weights are summed), editable in the Voices page.
PRESET_BLENDS = [
    ("narrator", "Narrator", "male", "US", "Deep, steady documentary voice.", {"am_onyx": 0.5, "am_adam": 0.3, "am_eric": 0.2}),
    ("storyteller", "Storyteller", "female", "US", "Warm and unhurried, good for long reads.", {"af_heart": 0.6, "af_nicole": 0.4}),
    ("documentary-uk", "Documentary UK", "male", "UK", "Measured British narrator.", {"bm_george": 0.6, "bm_daniel": 0.4}),
    ("desk-us", "Desk US", "male", "US", "News-desk delivery.", {"am_echo": 0.5, "am_michael": 0.3, "am_eric": 0.2}),
    ("desk-uk", "Desk UK", "female", "UK", "Clear British newsreader.", {"bf_emma": 0.6, "bf_alice": 0.4}),
]


def _lang_of(parts: dict) -> str:
    if not parts:
        return "a"
    main = max(parts.items(), key=lambda kv: kv[1])[0]
    return "b" if main.startswith("b") else "a"


def _normalize_parts(parts: dict) -> dict:
    clean = {k: float(v) for k, v in parts.items() if k in KOKORO_IDS and float(v) > 0}
    total = sum(clean.values())
    if not clean or total <= 0:
        raise ValueError("A blend needs at least one voice with a weight above zero.")
    if len(clean) > 6:
        raise ValueError("A blend can mix at most 6 voices.")
    return {k: round(v / total, 4) for k, v in clean.items()}


# --------------------------------------------------------------------------- user data
def _load_blends() -> dict:
    data = read_json(BLENDS_FILE, None)
    if data is None:
        data = {s[0]: {"label": s[1], "gender": s[2], "accent": s[3], "note": s[4], "parts": s[5], "preset": True}
                for s in PRESET_BLENDS}
        write_json(BLENDS_FILE, data)
    return data


def _clone_meta(slug: str) -> Optional[dict]:
    return read_json(CLONES_DIR / slug / "meta.json", None)


def clone_available() -> bool:
    try:
        import importlib.util
        return importlib.util.find_spec("chatterbox") is not None
    except Exception:
        return False


def list_voices() -> list[dict]:
    out = [{"id": f"kokoro:{i}", "kind": "kokoro", "name": n, "gender": g, "accent": a, "note": c}
           for i, n, g, a, c in KOKORO_VOICES]
    with _lock:
        blends = _load_blends()
    for slug, b in blends.items():
        out.append({"id": f"blend:{slug}", "kind": "blend", "name": b["label"], "gender": b.get("gender", ""),
                    "accent": b.get("accent", ""), "note": b.get("note", ""), "parts": b["parts"],
                    "preset": bool(b.get("preset"))})
    if CLONES_DIR.exists():
        for d in sorted(CLONES_DIR.iterdir()):
            m = _clone_meta(d.name) if d.is_dir() else None
            if m:
                out.append({"id": f"clone:{d.name}", "kind": "clone", "name": m["label"], "gender": "", "accent": "",
                            "note": f"Cloned from a {m.get('seconds', 0):.0f}-second recording.",
                            "exaggeration": m.get("exaggeration", 0.5), "cfg": m.get("cfg", 0.5)})
    return out


def resolve(voice: str, engine_kind: str = "kokoro") -> Optional[VoiceSpec]:
    """Turn a voice id or friendly name into a VoiceSpec (None if unknown)."""
    v = (voice or "").strip()
    if not v:
        return None
    low = v.lower()
    kind, sep, name = low.partition(":")
    if not sep:
        kind, name = "", low
    if kind in ("kokoro", ""):
        vid = name if name in KOKORO_IDS else _BY_LABEL.get(name)
        if vid:
            label = next(x[1] for x in KOKORO_VOICES if x[0] == vid)
            return VoiceSpec(f"kokoro:{vid}", "kokoro", label, {vid: 1.0}, "b" if vid.startswith("b") else "a")
        if kind == "kokoro":
            return None
    if kind == "blend" or not kind:
        with _lock:
            blends = _load_blends()
        slug = name if name in blends else slugify(name, "")
        if slug in blends:
            b = blends[slug]
            return VoiceSpec(f"blend:{slug}", "kokoro", b["label"], dict(b["parts"]), _lang_of(b["parts"]))
        for s, b in blends.items():
            if b["label"].lower() == name:
                return VoiceSpec(f"blend:{s}", "kokoro", b["label"], dict(b["parts"]), _lang_of(b["parts"]))
    if kind == "clone" or not kind:
        slug = name if SLUG_RE.match(name or "") else slugify(name, "")
        m = _clone_meta(slug) if slug else None
        if m is None and not kind:
            for d in CLONES_DIR.iterdir() if CLONES_DIR.exists() else []:
                mm = _clone_meta(d.name)
                if mm and mm["label"].lower() == name:
                    slug, m = d.name, mm
                    break
        if m:
            return VoiceSpec(f"clone:{slug}", "chatterbox", m["label"], ref_path=str(CLONES_DIR / slug / "ref.wav"),
                             exaggeration=float(m.get("exaggeration", 0.5)), cfg=float(m.get("cfg", 0.5)))
    return None


def adhoc_blend(parts: dict) -> VoiceSpec:
    """An unsaved blend (for auditioning in the blend maker)."""
    parts = _normalize_parts(parts)
    return VoiceSpec("blend:adhoc", "kokoro", "Blend", dict(parts), _lang_of(parts))


def save_blend(label: str, parts: dict, gender: str = "", accent: str = "", note: str = "", slug: str = "") -> dict:
    label = (label or "").strip()[:48]
    if not label:
        raise ValueError("Give the blend a name.")
    parts = _normalize_parts(parts)
    with _lock:
        blends = _load_blends()
        slug = slug if slug in blends else slugify(label, "blend")
        base, n = slug, 2
        while slug in blends and blends[slug]["label"] != label:
            slug = f"{base}-{n}"
            n += 1
        accents = {("UK" if k.startswith("b") else "US") for k in parts}
        genders = {("female" if k[1] == "f" else "male") for k in parts}
        blends[slug] = {"label": label, "gender": gender or (genders.pop() if len(genders) == 1 else "mixed"),
                        "accent": accent or (accents.pop() if len(accents) == 1 else "mixed"),
                        "note": (note or "Custom blend.")[:120], "parts": parts, "preset": False}
        write_json(BLENDS_FILE, blends)
    return {"id": f"blend:{slug}", "name": label}


def delete_voice(voice_id: str) -> bool:
    kind, _, slug = voice_id.partition(":")
    if not SLUG_RE.match(slug or ""):
        return False
    if kind == "blend":
        with _lock:
            blends = _load_blends()
            if slug not in blends:
                return False
            del blends[slug]
            write_json(BLENDS_FILE, blends)
        return True
    if kind == "clone":
        d = CLONES_DIR / slug
        if d.is_dir():
            shutil.rmtree(d, ignore_errors=True)
            return True
    return False


def add_clone(label: str, wav_bytes: bytes, exaggeration: float = 0.5, cfg: float = 0.5) -> dict:
    """Store a reference recording for voice cloning. Accepts anything libsndfile reads (wav/flac/ogg/mp3)."""
    import soundfile as sf
    label = (label or "").strip()[:48]
    if not label:
        raise ValueError("Give the voice a name.")
    if len(wav_bytes) > 40 * 1024 * 1024:
        raise ValueError("That file is too large (limit 40 MB).")
    try:
        data, sr = sf.read(io.BytesIO(wav_bytes), dtype="float32", always_2d=True)
    except Exception:
        raise ValueError("Could not read that audio file. Use WAV, FLAC, OGG or MP3.") from None
    x = audio.resample(audio.mono(data), sr, audio.SR)
    x = audio.trim_silence(x, audio.SR, -45, 120)
    secs = len(x) / audio.SR
    if secs < 5:
        raise ValueError(f"The usable part of that recording is only {secs:.1f} seconds. Use 8 to 30 seconds of clean speech.")
    x = x[: 30 * audio.SR]
    peak = float(np.max(np.abs(x))) or 1.0
    x = (x / peak * 0.89).astype(np.float32)
    slug = slugify(label, "voice")
    with _lock:
        base, n = slug, 2
        while (CLONES_DIR / slug).exists():
            slug = f"{base}-{n}"
            n += 1
        d = CLONES_DIR / slug
        d.mkdir(parents=True)
        (d / "ref.wav").write_bytes(audio.wav_bytes(x, audio.SR, 16))
        write_json(d / "meta.json", {"label": label, "seconds": round(len(x) / audio.SR, 1),
                                     "exaggeration": max(0.25, min(2.0, float(exaggeration))),
                                     "cfg": max(0.0, min(1.0, float(cfg)))})
    return {"id": f"clone:{slug}", "name": label, "seconds": round(len(x) / audio.SR, 1)}
