"""Audio -> subtitles. Speech recognition with faster-whisper (MIT, runs offline after a one-time model download).

A "transcript" is a folder in data/transcripts holding the listening copy of the audio, the recognised words with
timing, and the subtitle cues (which the user edits). Cues can carry a reaction (event + style) chosen by
reactions.annotate; export writes them as [tags] in SRT/VTT or as a ready-to-render Booth script.
"""
from __future__ import annotations

import os
import re
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Callable, Optional

import numpy as np

from . import audio, captions, reactions
from .config import MODELS, TRANSCRIPTS, read_json, settings, write_json
from .render import Cancelled, RenderError

ID_RE = re.compile(r"^[0-9a-f]{12}$")
WHISPER_DIR = MODELS / "whisper"
FEAT_SR = 16000

ASR_MODELS = [
    {"id": "base.en", "label": "Fast", "size": "145 MB", "languages": "English",
     "hint": "Quick draft, good on clear speech"},
    {"id": "small.en", "label": "Balanced", "size": "480 MB", "languages": "English",
     "hint": "Recommended for most voiceover and interviews"},
    {"id": "medium.en", "label": "Accurate", "size": "1.5 GB", "languages": "English",
     "hint": "Best English accuracy, slower on a CPU"},
    {"id": "small", "label": "Multilingual", "size": "480 MB", "languages": "99 languages",
     "hint": "Other languages, including Bangla (accuracy varies)"},
    {"id": "large-v3-turbo", "label": "Multilingual, best", "size": "1.6 GB", "languages": "99 languages",
     "hint": "Highest quality for other languages, needs a fast computer"},
]
MODEL_IDS = {m["id"] for m in ASR_MODELS}


class TranscribeError(RenderError):
    """A problem the user can act on."""


# --------------------------------------------------------------------------- engine
def installed() -> bool:
    if os.environ.get("BOOTH_ENGINE") == "mock":
        return True
    try:
        import faster_whisper  # noqa: F401
        return True
    except Exception:
        return False


def is_downloaded(name: str) -> bool:
    if os.environ.get("BOOTH_ENGINE") == "mock":
        return True
    try:
        from faster_whisper.utils import download_model
        download_model(name, local_files_only=True, cache_dir=str(WHISPER_DIR))
        return True
    except Exception:
        return False


def status() -> dict:
    ok = installed()
    return {"installed": ok, "models": [{**m, "downloaded": ok and is_downloaded(m["id"])} for m in ASR_MODELS]}


_lock = threading.Lock()
_model = {"name": None, "obj": None}


def unload() -> None:
    with _lock:
        _model["name"], _model["obj"] = None, None


def _get_model(name: str, progress: Callable):
    with _lock:
        if _model["name"] == name and _model["obj"] is not None:
            return _model["obj"]
    try:
        from faster_whisper import WhisperModel
        from faster_whisper.utils import download_model
    except Exception as e:
        raise TranscribeError("Transcription is not installed. Run Install.bat again to add it.") from e
    WHISPER_DIR.mkdir(parents=True, exist_ok=True)
    if not is_downloaded(name):
        progress("Downloading the speech model", 0.02, "One time only. It stays on this computer.")
        try:
            download_model(name, cache_dir=str(WHISPER_DIR))
        except Exception as e:
            raise TranscribeError("Could not download the speech model. Connect to the internet once, then try again.") from e
    progress("Loading the speech model", 0.06, "")
    want_gpu = settings.all().get("device") == "cuda"
    obj = None
    if want_gpu:
        try:
            import ctranslate2
            if ctranslate2.get_cuda_device_count() > 0:
                obj = WhisperModel(name, device="cuda", compute_type="float16", download_root=str(WHISPER_DIR))
        except Exception:
            obj = None
    if obj is None:
        threads = max(2, (os.cpu_count() or 4) - 1)
        obj = WhisperModel(name, device="cpu", compute_type="int8", cpu_threads=threads, download_root=str(WHISPER_DIR))
    with _lock:
        _model["name"], _model["obj"] = name, obj
    return obj


_MOCK_LINES = [
    "Welcome to the show!", "Today we are talking about something quite important.", "Unfortunately, we lost the game.",
    "Ha ha ha, that was funny.", "It is a secret, so do not tell anyone.", "WOW THIS IS AMAZING!",
    "The weather is mild and the roads are clear.", "Let me think about that for a moment.",
]


def _mock_words(duration: float) -> tuple[list, list]:
    words, segs, t, i = [], [], 0.4, 0
    while t < duration - 0.8:
        toks = _MOCK_LINES[i % len(_MOCK_LINES)].split()
        s0 = t
        for w in toks:
            d = 0.28 + 0.03 * (len(w) % 5)
            if t + d > duration:
                break
            words.append([w, round(t, 3), round(t + d, 3)])
            t += d
        segs.append({"s": s0, "e": t, "text": " ".join(toks)})
        t += 0.9
        i += 1
    return words, segs


def recognise(x16: np.ndarray, duration: float, model: str, language: Optional[str],
              progress: Callable, cancel: threading.Event) -> dict:
    """x16: mono float32 at 16 kHz. Returns {"language", "words": [[w, s, e]]}."""
    if os.environ.get("BOOTH_ENGINE") == "mock":
        words, _ = _mock_words(duration)
        for k in range(10):
            if cancel.is_set():
                raise Cancelled()
            progress("Listening", 0.1 + 0.8 * (k + 1) / 10, "")
            time.sleep(0.02)
        return {"language": language or "en", "words": words}
    wm = _get_model(model, progress)
    if model.endswith(".en"):
        language = "en"
    progress("Listening", 0.08, "")
    try:
        segs, info = wm.transcribe(x16, language=language, word_timestamps=True, vad_filter=True, beam_size=5,
                                   condition_on_previous_text=False, vad_parameters={"min_silence_duration_ms": 500})
        words: list = []
        for seg in segs:
            if cancel.is_set():
                raise Cancelled()
            for w in (seg.words or []):
                t = (w.word or "").strip()
                if t:
                    words.append([t, round(float(w.start), 3), round(float(w.end), 3)])
            frac = min(1.0, float(seg.end) / max(duration, 1e-3))
            progress("Listening", 0.1 + 0.85 * frac, f"{_clock(seg.end)} of {_clock(duration)}")
    except Cancelled:
        raise
    except TranscribeError:
        raise
    except Exception as e:
        raise TranscribeError(f"Speech recognition failed: {e}") from e
    return {"language": getattr(info, "language", language or "en"), "words": words}


def _clock(sec: float) -> str:
    sec = int(max(0, sec))
    return f"{sec // 60}:{sec % 60:02d}"


# --------------------------------------------------------------------------- sessions
def session_dir(tid: str) -> Path:
    if not ID_RE.match(tid):
        raise TranscribeError("That transcript does not exist.")
    d = (TRANSCRIPTS / tid).resolve()
    if d.parent != TRANSCRIPTS.resolve() or not d.is_dir():
        raise TranscribeError("That transcript does not exist.")
    return d


def new_session_dir() -> tuple[str, Path]:
    tid = uuid.uuid4().hex[:12]
    d = TRANSCRIPTS / tid
    d.mkdir(parents=True)
    return tid, d


def load(tid: str) -> dict:
    d = session_dir(tid)
    t = read_json(d / "transcript.json", None)
    if not t:
        raise TranscribeError("That transcript is not ready yet.")
    return t


def _save(tid: str, t: dict) -> None:
    write_json(session_dir(tid) / "transcript.json", t)


def public(t: dict) -> dict:
    return {k: t[k] for k in ("id", "title", "created", "language", "model", "duration", "has_audio", "opts", "cues") if k in t}


def cues_from_words(words: list, style: str, max_chars: int, max_lines: int) -> list[dict]:
    cs = captions.build_cues([(w, s, e) for w, s, e in words], style, max_chars, max_lines)
    return [{"start": c.start, "end": c.end, "text": c.text, "event": None, "style": None, "reason": ""} for c in cs]


def run(tid: str, source: Path, title: str, model: str, language: Optional[str], style: str, max_chars: int,
        max_lines: int, progress: Callable, cancel: threading.Event) -> dict:
    """The transcription job body. Writes transcript.json and returns {"id": tid}."""
    d = session_dir(tid)
    if model not in MODEL_IDS:
        raise TranscribeError("Choose one of the listed speech models.")
    progress("Reading the audio", 0.01, "")
    try:
        data, sr = audio.load_any(source)
    except audio.DecodeError as e:
        raise TranscribeError(str(e)) from e
    mono = data.mean(axis=1) if data.shape[1] > 1 else data[:, 0]
    duration = len(mono) / sr
    if duration < 0.5:
        raise TranscribeError("That audio is too short to transcribe.")
    from scipy import signal
    from math import gcd
    g = gcd(FEAT_SR, sr)
    x16 = signal.resample_poly(mono, FEAT_SR // g, sr // g).astype(np.float32)
    if cancel.is_set():
        raise Cancelled()
    res = recognise(x16, duration, model, language, progress, cancel)
    if not res["words"]:
        raise TranscribeError("No speech was found in that audio.")
    progress("Writing subtitles", 0.97, "")
    # listening copy (always playable in a browser) and a small analysis copy for the reaction pass
    play = mono if sr <= 48000 else signal.resample_poly(mono, 1, 2)
    (d / "play.mp3").write_bytes(audio.mp3_bytes(np.clip(play, -1, 1), sr if sr <= 48000 else sr // 2, 128))
    np.savez_compressed(d / "feat.npz", x=x16.astype(np.float16))
    t = {"id": tid, "title": title[:80] or "Untitled", "created": time.time(), "language": res["language"], "model": model,
         "duration": round(duration, 2), "has_audio": True, "words": res["words"],
         "opts": {"style": style, "max_chars": max_chars, "max_lines": max_lines},
         "cues": cues_from_words(res["words"], style, max_chars, max_lines)}
    _save(tid, t)
    try:
        source.unlink()                                  # the big original is not needed any more
    except OSError:
        pass
    return {"id": tid}


def import_cues(title: str, cues: list[dict]) -> dict:
    if not cues:
        raise TranscribeError("No subtitles were found in that file. Use an SRT or VTT file.")
    tid, d = new_session_dir()
    out = [{"start": round(c["start"], 3), "end": round(c["end"], 3), "text": c["text"], "event": None, "style": None, "reason": ""}
           for c in cues]
    for c in out:                                        # reactions already written in the file become real reactions
        m = re.match(r"^((?:\[[a-zA-Z ]{2,20}\]\s*)+)(.*)$", c["text"], re.S)
        if m:
            ev, st, rest = None, None, m.group(2)
            for tag in re.findall(r"\[([a-zA-Z ]{2,20})\]", m.group(1)):
                hit = reactions.lookup(tag)
                if hit and hit[0] == "event":
                    ev = hit[1]
                elif hit and hit[0] == "style":
                    st = hit[1]
                elif not hit:
                    rest = m.group(0)
                    ev = st = None
                    break
            c["event"], c["style"], c["text"] = ev, st, rest.strip()
    words = []
    for c in out:
        toks = c["text"].split()
        step = (c["end"] - c["start"]) / max(1, len(toks))
        words += [[w, round(c["start"] + i * step, 3), round(c["start"] + (i + 1) * step, 3)] for i, w in enumerate(toks)]
    t = {"id": tid, "title": title[:80] or "Imported subtitles", "created": time.time(), "language": "", "model": "",
         "duration": out[-1]["end"], "has_audio": False, "words": words,
         "opts": {"style": "standard", "max_chars": 42, "max_lines": 2}, "cues": out}
    _save(tid, t)
    return public(t)


def save_cues(tid: str, cues: list[dict]) -> dict:
    t = load(tid)
    clean = []
    for c in cues[:5000]:
        s, e = float(c.get("start", 0)), float(c.get("end", 0))
        if e < s:
            s, e = e, s
        ev = c.get("event") if c.get("event") in reactions.EVENTS else None
        st = c.get("style") if c.get("style") in reactions.STYLES else None
        clean.append({"start": round(max(0.0, s), 3), "end": round(max(e, s + 0.05), 3), "text": str(c.get("text", ""))[:600],
                      "event": ev, "style": st, "reason": str(c.get("reason", ""))[:120]})
    t["cues"] = clean
    _save(tid, t)
    return public(t)


def resegment(tid: str, style: str, max_chars: int, max_lines: int) -> dict:
    t = load(tid)
    if not t.get("has_audio") and not t.get("words"):
        raise TranscribeError("There is nothing to re-split.")
    t["opts"] = {"style": style, "max_chars": max_chars, "max_lines": max_lines}
    t["cues"] = cues_from_words(t["words"], style, max_chars, max_lines)
    _save(tid, t)
    return public(t)


def _features(tid: str, cues: list[dict]) -> Optional[list[dict]]:
    f = session_dir(tid) / "feat.npz"
    if not f.exists():
        return None
    x = np.load(f)["x"].astype(np.float32)
    out = []
    for c in cues:
        a, b = int(c["start"] * FEAT_SR), int(c["end"] * FEAT_SR)
        seg = x[max(0, a):max(a + 1, b)]
        dur = max(0.2, c["end"] - c["start"])
        out.append({"rms_db": float(audio.rms_db(seg)) if len(seg) > 160 else None, "wps": len(c["text"].split()) / dur})
    return out


def react(tid: str, density: str, use_audio: bool = True, keep_existing: bool = False) -> dict:
    t = load(tid)
    cues = t["cues"]
    feats = _features(tid, cues) if use_audio else None
    marks = reactions.annotate([{"text": c["text"]} for c in cues], feats, density)
    for c, m in zip(cues, marks):
        if keep_existing and (c.get("event") or c.get("style")):
            continue
        c["event"], c["style"], c["reason"] = m["event"], m["style"], m["reason"]
    t["react"] = {"density": density, "audio": bool(feats)}
    _save(tid, t)
    out = public(t)
    out["used_audio"] = bool(feats)
    return out


def clear_reactions(tid: str) -> dict:
    t = load(tid)
    for c in t["cues"]:
        c["event"] = c["style"] = None
        c["reason"] = ""
    _save(tid, t)
    return public(t)


# --------------------------------------------------------------------------- export
def _cue_text(c: dict, tags: bool) -> str:
    return (reactions.tag_text(c.get("event"), c.get("style")) if tags else "") + c["text"]


def export(tid: str, fmt: str, tags: bool = True, gaps: bool = True) -> tuple[str, str, str]:
    """(text, filename, mime) for srt | vtt | txt | json | script."""
    t = load(tid)
    cues = t["cues"]
    base = re.sub(r"[^A-Za-z0-9_-]+", "-", t["title"]).strip("-").lower() or "subtitles"
    if fmt in ("srt", "vtt"):
        cs = [captions.Cue(c["start"], c["end"], _cue_text(c, tags).split("\n")) for c in cues]
        body = captions.to_srt(cs) if fmt == "srt" else captions.to_vtt(cs)
        return body, f"{base}.{fmt}", "text/plain; charset=utf-8"
    if fmt == "txt":
        return "\n".join(" ".join(_cue_text(c, tags).split()) for c in cues) + "\n", f"{base}.txt", "text/plain; charset=utf-8"
    if fmt == "json":
        import json
        return json.dumps({"title": t["title"], "language": t.get("language"), "cues": cues, "words": t.get("words", [])},
                          ensure_ascii=False, indent=1), f"{base}.json", "application/json"
    if fmt == "script":
        return to_script(cues, gaps), f"{base}-script.txt", "text/plain; charset=utf-8"
    raise TranscribeError("Choose SRT, VTT, TXT, JSON or script.")


def to_script(cues: list[dict], gaps: bool = True, min_gap: float = 0.8) -> str:
    """A Booth script: one line per cue, reactions as tags, long gaps as [pause]."""
    lines: list[str] = []
    prev_end: Optional[float] = None
    prev_style: Optional[str] = None
    for c in cues:
        text = " ".join(c["text"].split())
        if not text:
            continue
        if gaps and prev_end is not None and c["start"] - prev_end >= min_gap:
            lines.append(f"[pause {c['start'] - prev_end:.1f}s]")
        lead = "[normal] " if (prev_style and not c.get("style")) else ""
        lines.append(lead + reactions.tag_text(c.get("event"), c.get("style")) + text)
        prev_end, prev_style = c["end"], c.get("style")
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- housekeeping
def list_sessions() -> list[dict]:
    out = []
    for d in TRANSCRIPTS.iterdir():
        t = read_json(d / "transcript.json", None) if d.is_dir() else None
        if t:
            out.append({"id": t["id"], "title": t["title"], "created": t["created"], "duration": t.get("duration", 0),
                        "cues": len(t["cues"]), "has_audio": t.get("has_audio", False)})
    return sorted(out, key=lambda r: -r["created"])


def delete(tid: str) -> None:
    shutil.rmtree(session_dir(tid), ignore_errors=True)


def prune(days: int = 30) -> None:
    cutoff = time.time() - days * 86400
    for d in TRANSCRIPTS.iterdir():
        try:
            if d.is_dir() and d.stat().st_mtime < cutoff:
                shutil.rmtree(d, ignore_errors=True)
        except OSError:
            pass
