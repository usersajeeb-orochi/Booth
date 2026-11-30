"""Basic audio editor: versioned, undoable edits on an imported file.

Every edit writes a new version file next to the old ones, so undo / redo are just a cursor move and the original is
never touched. All operations work on float32 arrays shaped (samples, channels) at the file's own sample rate.
"""
from __future__ import annotations

import json
import re
import shutil
import time
import uuid
from pathlib import Path
from typing import Literal, Optional

import numpy as np
from pydantic import BaseModel, Field
from scipy import signal
from scipy.ndimage import uniform_filter1d

from . import audio
from .config import EDITS, read_json, write_json

ID_RE = re.compile(r"^[0-9a-f]{12}$")
MAX_VERSIONS = 40
EQ_PRESETS = ("neutral", "warm", "broadcast", "clarity", "bright", "deess", "phone")


class EditError(Exception):
    """A problem the user can fix; shown as-is."""


class EditOp(BaseModel):
    op: Literal["trim", "cut", "silence", "fade", "gain", "normalize", "eq", "denoise", "speed",
                "remove_silence", "insert_silence", "reverse", "mono"]
    start: Optional[float] = Field(None, ge=0)
    end: Optional[float] = Field(None, ge=0)
    kind: Optional[Literal["in", "out"]] = None
    db: Optional[float] = Field(None, ge=-36, le=36)
    lufs: Optional[float] = Field(None, ge=-36, le=-6)
    peak_db: Optional[float] = Field(None, ge=-24, le=0)
    preset: Optional[str] = None
    amount: Optional[float] = Field(None, ge=0, le=1)
    factor: Optional[float] = Field(None, ge=0.5, le=2.0)
    threshold_db: Optional[float] = Field(None, ge=-70, le=-20)
    min_ms: Optional[float] = Field(None, ge=100, le=5000)
    keep_ms: Optional[float] = Field(None, ge=20, le=1000)
    at: Optional[float] = Field(None, ge=0)
    seconds: Optional[float] = Field(None, ge=0.05, le=60)


# --------------------------------------------------------------------------- operations
def _range(x: np.ndarray, sr: int, op: EditOp, whole_if_missing: bool = True) -> tuple[int, int]:
    n = len(x)
    a = int(round((op.start or 0.0) * sr))
    b = int(round(op.end * sr)) if op.end is not None else (n if whole_if_missing else a)
    a, b = max(0, min(n, a)), max(0, min(n, b))
    if b < a:
        a, b = b, a
    return a, b


def _xfade(left: np.ndarray, right: np.ndarray, sr: int, ms: float = 10.0) -> np.ndarray:
    """Join two pieces with a short crossfade so the cut never clicks."""
    n = min(int(sr * ms / 1000.0), len(left), len(right))
    if n < 2:
        return np.concatenate([left, right], axis=0)
    w = np.linspace(0.0, 1.0, n, dtype=np.float32)[:, None]
    mid = left[-n:] * (1.0 - w) + right[:n] * w
    return np.concatenate([left[:-n], mid, right[n:]], axis=0)


def _per_channel(x: np.ndarray, fn) -> np.ndarray:
    return np.stack([fn(np.ascontiguousarray(x[:, c])) for c in range(x.shape[1])], axis=1).astype(np.float32)


def _mono(x: np.ndarray) -> np.ndarray:
    return x.mean(axis=1) if x.shape[1] > 1 else x[:, 0]


def denoise(x: np.ndarray, sr: int, amount: float) -> np.ndarray:
    """Spectral gate for steady background noise (hiss, fans, room tone).

    The noise profile is the quietest 10 % of frames. Reduction is capped so speech never turns watery."""
    nper = 1024 if sr <= 24000 else 2048
    over = nper * 3 // 4
    f, t, z = signal.stft(x, sr, nperseg=nper, noverlap=over)
    mag = np.abs(z)
    energy = mag.mean(axis=0)
    quiet = energy <= np.quantile(energy, 0.10) + 1e-12
    noise = np.sqrt((mag[:, quiet] ** 2).mean(axis=1, keepdims=True)) if quiet.any() else mag.min(axis=1, keepdims=True)
    strength = 1.0 + 2.0 * amount                                  # how far above the noise floor to gate
    floor = 10.0 ** (-(6.0 + 18.0 * amount) / 20.0)                # never remove more than 6 .. 24 dB
    gain = np.clip((mag - noise * strength * 0.8) / (mag + 1e-12), floor, 1.0)
    gain = uniform_filter1d(gain, size=3, axis=1)                  # smooth over time: no musical-noise flutter
    gain = uniform_filter1d(gain, size=3, axis=0)
    _, y = signal.istft(z * gain, sr, nperseg=nper, noverlap=over)
    y = y[: len(x)]
    if len(y) < len(x):
        y = np.pad(y, (0, len(x) - len(y)))
    return np.nan_to_num(y).astype(np.float32)


def wsola(x: np.ndarray, sr: int, factor: float) -> np.ndarray:
    """Change tempo without changing pitch. factor 1.25 = 25 % faster. Waveform-similarity overlap-add."""
    if abs(factor - 1.0) < 1e-3 or len(x) < sr // 4:
        return x
    win = int(sr * 0.04) // 2 * 2
    hop_out = win // 2
    hop_in = hop_out * factor
    seek = int(sr * 0.012)
    n_frames = int((len(x) - win - seek) / hop_in)
    if n_frames < 2:
        return x
    out = np.zeros(int(n_frames * hop_out + win), dtype=np.float32)
    norm = np.zeros_like(out)
    window = np.hanning(win).astype(np.float32)
    prev_tail = x[:win].copy()
    expect = x[hop_out:hop_out + win] if len(x) >= hop_out + win else prev_tail
    pos_out = 0
    for i in range(n_frames):
        c = int(round(i * hop_in))
        lo, hi = max(0, c - seek), min(len(x) - win, c + seek)
        if i == 0 or hi <= lo:
            best = max(0, min(len(x) - win, c))
        else:
            seg = x[lo:hi + win]
            target = expect                     # what the previous window would have continued as
            if len(target) < win:
                best = c
            else:
                corr = signal.fftconvolve(seg, target[::-1], mode="valid")
                best = lo + int(np.argmax(corr[: hi - lo + 1]))
        frame = x[best:best + win]
        if len(frame) < win:
            break
        out[pos_out:pos_out + win] += frame * window
        norm[pos_out:pos_out + win] += window
        expect = x[best + hop_out:best + hop_out + win]
        pos_out += hop_out
    norm[norm < 1e-3] = 1.0
    return (out / norm)[: pos_out + hop_out].astype(np.float32)


def remove_silences(x: np.ndarray, sr: int, thr_db: Optional[float], min_ms: float, keep_ms: float) -> tuple[np.ndarray, float]:
    """Shorten every pause longer than min_ms to keep_ms. Returns (audio, seconds removed)."""
    m = _mono(x)
    frame = max(1, int(sr * 0.010))
    n = len(m) // frame
    if n < 4:
        return x, 0.0
    rms = np.sqrt((m[: n * frame].reshape(n, frame) ** 2).mean(axis=1) + 1e-12)
    db = 20 * np.log10(rms)
    if thr_db is None:                                        # automatic: 9 dB above the room's noise floor
        thr_db = float(max(-60.0, min(-30.0, np.percentile(db, 10) + 9.0)))
    loud = (db >= thr_db).astype(np.float32)
    quiet = uniform_filter1d(loud, size=3) < 0.5              # a single loud frame (a click) does not end a pause
    min_f, keep_f = int(min_ms / 10), max(1, int(keep_ms / 10))
    pieces: list[np.ndarray] = []
    i, last, removed = 0, 0, 0
    while i < n:
        if quiet[i]:
            j = i
            while j < n and quiet[j]:
                j += 1
            if (j - i) > min_f and (j - i) > keep_f:
                half = keep_f // 2
                pieces.append(x[last * frame:(i + half) * frame])
                last = j - (keep_f - half)
                removed += (j - i) - keep_f
            i = j
        else:
            i += 1
    pieces.append(x[last * frame:])
    if len(pieces) == 1:
        return x, 0.0
    out = pieces[0]
    for p in pieces[1:]:
        out = _xfade(out, p, sr, 8.0)
    return out, removed * 0.010


def apply_op(x: np.ndarray, sr: int, op: EditOp) -> tuple[np.ndarray, str]:
    """Apply one edit. Returns the new audio and a short label for the history."""
    n = len(x)
    if op.op in ("trim", "cut", "silence", "reverse") and op.op != "reverse" and (op.start is None or op.end is None):
        raise EditError("Select part of the waveform first (drag across it).")
    if op.op == "trim":
        a, b = _range(x, sr, op)
        if b - a < int(sr * 0.05):
            raise EditError("The selection is too short to keep.")
        return audio_fade(x[a:b], sr), f"Trim to {(b - a) / sr:.1f} s"
    if op.op == "cut":
        a, b = _range(x, sr, op)
        if b - a < 2:
            raise EditError("Select a longer section to delete.")
        if a == 0 and b == n:
            raise EditError("That would delete everything. Use Undo instead.")
        left, right = x[:a], x[b:]
        out = right if not len(left) else left if not len(right) else _xfade(left, right, sr)
        return out, f"Delete {(b - a) / sr:.1f} s"
    if op.op == "silence":
        a, b = _range(x, sr, op)
        y = x.copy()
        y[a:b] = 0.0
        f = min(int(sr * 0.005), (b - a) // 2)
        if f > 1:                                   # 5 ms ramps so the edges of the gap do not click
            ramp = np.linspace(1, 0, f, dtype=np.float32)[:, None]
            y[a:a + f] = x[a:a + f] * ramp
            y[b - f:b] = x[b - f:b] * ramp[::-1]
        return y, f"Silence {(b - a) / sr:.1f} s"
    if op.op == "fade":
        a, b = _range(x, sr, op)
        if op.kind not in ("in", "out"):
            raise EditError("Choose fade in or fade out.")
        if b - a < int(sr * 0.02):
            raise EditError("Select the stretch you want to fade (drag across the waveform).")
        ramp = (np.sin(np.linspace(0, np.pi / 2, b - a)) ** 2).astype(np.float32)   # smooth, no click at either end
        if op.kind == "out":
            ramp = ramp[::-1]
        y = x.copy()
        y[a:b] *= ramp[:, None]
        return y, f"Fade {op.kind} {(b - a) / sr:.1f} s"
    if op.op == "gain":
        if op.db is None:
            raise EditError("Enter a gain in dB.")
        a, b = _range(x, sr, op)
        y = x.copy()
        y[a:b] *= audio.db_to_lin(op.db)
        peak = float(np.abs(y).max())
        if peak > 1.0:
            y /= peak                                           # never clip silently
            return y, f"Gain {op.db:+.1f} dB (kept under 0 dBFS)"
        return y, f"Gain {op.db:+.1f} dB"
    if op.op == "normalize":
        if op.lufs is not None:
            m = _mono(x)
            cur = audio.measure_lufs(m, sr)
            if cur is None:
                raise EditError("That audio is too quiet to measure. Raise the gain first.")
            g = audio.db_to_lin(max(-24.0, min(24.0, op.lufs - cur)))
            y = x * g
            y = _per_channel(y, lambda c: audio.limit(c, sr, -1.0))
            return y, f"Loudness to {op.lufs:.0f} LUFS"
        peak = float(np.abs(x).max())
        if peak < 1e-5:
            raise EditError("That audio is silent.")
        target = audio.db_to_lin(op.peak_db if op.peak_db is not None else -1.0)
        return (x * (target / peak)).astype(np.float32), f"Peak to {op.peak_db if op.peak_db is not None else -1.0:.0f} dB"
    if op.op == "eq":
        if op.preset not in EQ_PRESETS:
            raise EditError("Unknown tone preset.")
        return _per_channel(x, lambda c: audio.apply_eq(c, op.preset, sr)), f"Tone: {op.preset}"
    if op.op == "denoise":
        amt = 0.5 if op.amount is None else op.amount
        return _per_channel(x, lambda c: denoise(c, sr, amt)), f"Reduce noise {int(amt * 100)}%"
    if op.op == "speed":
        if op.factor is None:
            raise EditError("Enter a speed factor.")
        y = _per_channel(x, lambda c: wsola(c, sr, op.factor))
        return y, f"Speed ×{op.factor:.2f}"
    if op.op == "remove_silence":
        y, gone = remove_silences(x, sr, op.threshold_db,
                                  op.min_ms if op.min_ms is not None else 500.0, op.keep_ms if op.keep_ms is not None else 200.0)
        if gone <= 0:
            raise EditError("No pauses that long were found. Try a shorter minimum pause or a higher threshold.")
        return y, f"Removed {gone:.1f} s of silence"
    if op.op == "insert_silence":
        at = int(round((op.at or 0.0) * sr))
        at = max(0, min(n, at))
        gap = np.zeros((int(round((op.seconds or 1.0) * sr)), x.shape[1]), dtype=np.float32)
        return np.concatenate([x[:at], gap, x[at:]], axis=0), f"Insert {op.seconds or 1.0:.1f} s of silence"
    if op.op == "reverse":
        a, b = _range(x, sr, op)
        y = x.copy()
        y[a:b] = y[a:b][::-1]
        return y, "Reverse"
    if op.op == "mono":
        if x.shape[1] == 1:
            raise EditError("This audio is already mono.")
        return _mono(x)[:, None].astype(np.float32), "Mix down to mono"
    raise EditError("Unknown edit.")


def audio_fade(x: np.ndarray, sr: int, ms: float = 5.0) -> np.ndarray:
    f = min(int(sr * ms / 1000.0), len(x) // 2)
    if f < 2:
        return x
    y = x.copy()
    ramp = np.linspace(0, 1, f, dtype=np.float32)[:, None]
    y[:f] *= ramp
    y[-f:] *= ramp[::-1]
    return y


# --------------------------------------------------------------------------- sessions on disk
def session_dir(sid: str) -> Path:
    if not ID_RE.match(sid):
        raise EditError("That editing session does not exist.")
    d = (EDITS / sid).resolve()
    if d.parent != EDITS.resolve() or not d.is_dir():
        raise EditError("That editing session does not exist.")
    return d


def _vpath(d: Path, k: int) -> Path:
    return d / f"v{k:03d}.wav"


def _write_version(path: Path, x: np.ndarray, sr: int) -> None:
    import soundfile as sf
    sf.write(str(path), x, sr, subtype="PCM_24")


def _read(path: Path) -> tuple[np.ndarray, int]:
    import soundfile as sf
    data, sr = sf.read(str(path), dtype="float32", always_2d=True)
    return data, int(sr)


def _stats(x: np.ndarray, sr: int) -> dict:
    m = _mono(x)
    return {"duration": round(len(x) / sr, 3), "lufs": audio.measure_lufs(m, sr) if len(m) > sr // 2 else None,
            "true_peak": round(audio.true_peak_db(m, sr), 1) if len(m) else None}


def create(title: str, x: np.ndarray, sr: int, source: str = "") -> dict:
    if len(x) < int(sr * 0.1):
        raise EditError("That audio is too short to edit.")
    sid = uuid.uuid4().hex[:12]
    d = EDITS / sid
    d.mkdir(parents=True)
    _write_version(_vpath(d, 0), x, sr)
    meta = {"id": sid, "title": title[:80] or "Untitled", "sr": sr, "channels": int(x.shape[1]), "source": source,
            "created": time.time(), "cursor": 0,
            "versions": [{"k": 0, "label": "Original", **_stats(x, sr)}]}
    write_json(d / "meta.json", meta)
    return summary(meta)


def summary(meta: dict) -> dict:
    cur = meta["cursor"]
    vs = meta["versions"]
    return {"id": meta["id"], "title": meta["title"], "sr": meta["sr"], "channels": meta["channels"], "cursor": cur,
            "version": vs[cur]["k"], "history": [{"label": v["label"], "k": v["k"]} for v in vs],
            "can_undo": cur > 0, "can_redo": cur < len(vs) - 1, "stats": {k: vs[cur].get(k) for k in ("duration", "lufs", "true_peak")},
            "created": meta["created"]}


def load_meta(sid: str) -> tuple[Path, dict]:
    d = session_dir(sid)
    meta = read_json(d / "meta.json", None)
    if not meta:
        raise EditError("That editing session does not exist.")
    return d, meta


def current_path(sid: str) -> tuple[Path, dict]:
    d, meta = load_meta(sid)
    return _vpath(d, meta["versions"][meta["cursor"]]["k"]), meta


def apply(sid: str, op: EditOp) -> dict:
    d, meta = load_meta(sid)
    cur = meta["cursor"]
    x, sr = _read(_vpath(d, meta["versions"][cur]["k"]))
    y, label = apply_op(x, sr, op)
    if len(y) < int(sr * 0.05):
        raise EditError("That edit would leave almost nothing.")
    for v in meta["versions"][cur + 1:]:                       # a new edit discards the redo branch
        _vpath(d, v["k"]).unlink(missing_ok=True)
    meta["versions"] = meta["versions"][: cur + 1]
    k = meta["versions"][-1]["k"] + 1
    _write_version(_vpath(d, k), y, sr)
    meta["versions"].append({"k": k, "label": label, **_stats(y, sr)})
    if len(meta["versions"]) > MAX_VERSIONS:                   # keep the original, drop the oldest edit
        drop = meta["versions"].pop(1)
        _vpath(d, drop["k"]).unlink(missing_ok=True)
    meta["cursor"] = len(meta["versions"]) - 1
    write_json(d / "meta.json", meta)
    return summary(meta)


def move(sid: str, where: str) -> dict:
    d, meta = load_meta(sid)
    if where == "undo":
        meta["cursor"] = max(0, meta["cursor"] - 1)
    elif where == "redo":
        meta["cursor"] = min(len(meta["versions"]) - 1, meta["cursor"] + 1)
    elif where == "revert":
        meta["cursor"] = 0
    else:
        raise EditError("Unknown action.")
    write_json(d / "meta.json", meta)
    return summary(meta)


def peaks(sid: str, start: float, end: float, n: int) -> dict:
    path, meta = current_path(sid)
    x, sr = _read(path)
    m = _mono(x)
    a, b = int(max(0, start) * sr), int(min(len(m) / sr, end) * sr) if end else len(m)
    a = min(a, max(0, len(m) - 1))
    seg = m[a:max(a + 1, b)]
    return {"peaks": audio.peaks(seg, max(50, min(4000, n))), "start": a / sr, "end": (a + len(seg)) / sr,
            "duration": len(m) / sr}


def export_bytes(sid: str, fmt: str, kbps: int = 192) -> tuple[bytes, str]:
    path, meta = current_path(sid)
    x, sr = _read(path)
    if fmt == "mp3":
        return audio.mp3_bytes(x if x.shape[1] == 1 else x, sr, kbps), "mp3"
    if fmt == "flac":
        return audio.flac_bytes(x, sr), "flac"
    if fmt == "wav":
        return audio.wav_bytes(x, sr, 16), "wav"
    raise EditError("Choose MP3, WAV or FLAC.")


def list_sessions() -> list[dict]:
    out = []
    for d in EDITS.iterdir():
        if d.is_dir() and ID_RE.match(d.name):
            meta = read_json(d / "meta.json", None)
            if meta:
                s = summary(meta)
                out.append({"id": s["id"], "title": s["title"], "duration": s["stats"]["duration"], "created": s["created"]})
    return sorted(out, key=lambda r: -r["created"])


def delete(sid: str) -> None:
    shutil.rmtree(session_dir(sid), ignore_errors=True)


def prune(days: int = 30) -> None:
    cutoff = time.time() - days * 86400
    for d in EDITS.iterdir():
        try:
            if d.is_dir() and d.stat().st_mtime < cutoff:
                shutil.rmtree(d, ignore_errors=True)
        except OSError:
            pass
