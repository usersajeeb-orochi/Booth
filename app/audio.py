"""Audio processing: EQ, leveler, loudness, look-ahead limiter, music ducking, encoders, waveform peaks.

Everything works on mono float32 numpy arrays and is vectorised (no per-sample Python loops), so a
10-minute script is post-processed in a couple of seconds.
"""
from __future__ import annotations

import io
import math
from pathlib import Path
from typing import Optional

import numpy as np
from scipy import signal
from scipy.ndimage import maximum_filter1d, minimum_filter1d, uniform_filter1d

SR = 24000
EPS = 1e-9


def db_to_lin(db: float) -> float:
    return 10.0 ** (db / 20.0)


def lin_to_db(x: float) -> float:
    return 20.0 * math.log10(max(x, EPS))


# --------------------------------------------------------------------------- basics
def mono(x: np.ndarray) -> np.ndarray:
    x = np.asarray(x, dtype=np.float32)
    if x.ndim == 2:
        x = x.mean(axis=1 if x.shape[1] <= 8 else 0)
    return np.ascontiguousarray(x)


def resample(x: np.ndarray, sr_in: int, sr_out: int) -> np.ndarray:
    if sr_in == sr_out:
        return x
    g = math.gcd(sr_in, sr_out)
    return signal.resample_poly(x, sr_out // g, sr_in // g).astype(np.float32)


def silence(seconds: float, sr: int = SR) -> np.ndarray:
    return np.zeros(int(round(max(0.0, seconds) * sr)), dtype=np.float32)


def fade_edges(x: np.ndarray, sr: int = SR, ms: float = 6.0) -> np.ndarray:
    n = min(int(sr * ms / 1000), len(x) // 2)
    if n < 2:
        return x
    x = x.copy()
    ramp = np.linspace(0.0, 1.0, n, dtype=np.float32)
    x[:n] *= ramp
    x[-n:] *= ramp[::-1]
    return x


def trim_bounds(x: np.ndarray, sr: int = SR, thresh_db: float = -50.0, keep_ms: float = 30.0) -> tuple[int, int]:
    """Sample range that excludes near-silent lead-in/out (keeping a small margin)."""
    if len(x) == 0:
        return 0, 0
    win = max(1, int(sr * 0.01))
    env = uniform_filter1d(np.abs(x), win)
    idx = np.flatnonzero(env > db_to_lin(thresh_db))
    if idx.size == 0:
        return 0, len(x)
    keep = int(sr * keep_ms / 1000)
    return max(0, int(idx[0]) - keep), min(len(x), int(idx[-1]) + keep)


def trim_silence(x: np.ndarray, sr: int = SR, thresh_db: float = -50.0, keep_ms: float = 30.0) -> np.ndarray:
    """Cut near-silent lead-in/out of a synthesised sentence so pauses are exactly what the script asks for."""
    a, b = trim_bounds(x, sr, thresh_db, keep_ms)
    return x[a:b]


def peak_db(x: np.ndarray) -> float:
    return lin_to_db(float(np.max(np.abs(x)))) if len(x) else -120.0


def true_peak_db(x: np.ndarray, sr: int = SR) -> float:
    """Inter-sample peak estimate (4x oversampled), in dBTP."""
    if len(x) == 0:
        return -120.0
    up = signal.resample_poly(x, 4, 1)
    return lin_to_db(float(np.max(np.abs(up))))


def rms_db(x: np.ndarray) -> float:
    return lin_to_db(float(np.sqrt(np.mean(np.square(x))))) if len(x) else -120.0


# --------------------------------------------------------------------------- EQ (RBJ biquads)
def _sos(b0, b1, b2, a0, a1, a2):
    return np.array([[b0 / a0, b1 / a0, b2 / a0, 1.0, a1 / a0, a2 / a0]])


def _peaking(sr, f0, gain_db, q):
    A = 10 ** (gain_db / 40); w = 2 * math.pi * f0 / sr; al = math.sin(w) / (2 * q); c = math.cos(w)
    return _sos(1 + al * A, -2 * c, 1 - al * A, 1 + al / A, -2 * c, 1 - al / A)


def _lowshelf(sr, f0, gain_db, s=0.8):
    A = 10 ** (gain_db / 40); w = 2 * math.pi * f0 / sr; c = math.cos(w)
    al = math.sin(w) / 2 * math.sqrt((A + 1 / A) * (1 / s - 1) + 2); t = 2 * math.sqrt(A) * al
    return _sos(A * ((A + 1) - (A - 1) * c + t), 2 * A * ((A - 1) - (A + 1) * c), A * ((A + 1) - (A - 1) * c - t),
                (A + 1) + (A - 1) * c + t, -2 * ((A - 1) + (A + 1) * c), (A + 1) + (A - 1) * c - t)


def _highshelf(sr, f0, gain_db, s=0.8):
    A = 10 ** (gain_db / 40); w = 2 * math.pi * f0 / sr; c = math.cos(w)
    al = math.sin(w) / 2 * math.sqrt((A + 1 / A) * (1 / s - 1) + 2); t = 2 * math.sqrt(A) * al
    return _sos(A * ((A + 1) + (A - 1) * c + t), -2 * A * ((A - 1) + (A + 1) * c), A * ((A + 1) + (A - 1) * c - t),
                (A + 1) - (A - 1) * c + t, 2 * ((A - 1) - (A + 1) * c), (A + 1) - (A - 1) * c - t)


def _highpass(sr, f0, q=0.707):
    w = 2 * math.pi * f0 / sr; al = math.sin(w) / (2 * q); c = math.cos(w)
    return _sos((1 + c) / 2, -(1 + c), (1 + c) / 2, 1 + al, -2 * c, 1 - al)


def _lowpass(sr, f0, q=0.707):
    w = 2 * math.pi * f0 / sr; al = math.sin(w) / (2 * q); c = math.cos(w)
    return _sos((1 - c) / 2, 1 - c, (1 - c) / 2, 1 + al, -2 * c, 1 - al)


EQ_PRESETS: dict[str, dict] = {
    "neutral": {"label": "Neutral", "note": "No tone shaping."},
    "warm": {"label": "Warm", "note": "Fuller low end, softer top."},
    "broadcast": {"label": "Broadcast", "note": "Radio-style body and presence."},
    "clarity": {"label": "Clarity", "note": "Less mud, more articulation."},
    "bright": {"label": "Bright", "note": "Extra air for dull voices."},
    "deess": {"label": "Soft sibilance", "note": "Tames harsh S sounds."},
    "phone": {"label": "Telephone", "note": "Band-limited, for effect."},
}


def eq_chain(preset: str, sr: int = SR) -> Optional[np.ndarray]:
    p = preset if preset in EQ_PRESETS else "neutral"
    if p == "neutral":
        return None
    if p == "warm":
        rows = [_highpass(sr, 55), _lowshelf(sr, 140, 2.5), _peaking(sr, 3500, -1.0, 1.0), _highshelf(sr, 8500, -2.0)]
    elif p == "broadcast":
        rows = [_highpass(sr, 70), _lowshelf(sr, 160, 2.0), _peaking(sr, 320, -1.5, 1.1),
                _peaking(sr, 4000, 2.5, 0.9), _highshelf(sr, 10000, 1.5)]
    elif p == "clarity":
        rows = [_highpass(sr, 80), _peaking(sr, 250, -2.5, 1.0), _peaking(sr, 3000, 2.0, 1.0), _highshelf(sr, 9000, 1.0)]
    elif p == "bright":
        rows = [_highpass(sr, 60), _peaking(sr, 5000, 1.5, 0.8), _highshelf(sr, 8000, 3.0)]
    elif p == "deess":
        rows = [_highpass(sr, 60), _peaking(sr, 6800, -4.0, 2.2), _peaking(sr, 9500, -2.0, 2.0)]
    else:  # phone
        rows = [_highpass(sr, 320, 0.9), _lowpass(sr, 3300, 0.9), _peaking(sr, 1500, 3.0, 0.8)]
    return np.vstack(rows)


def apply_eq(x: np.ndarray, preset: str, sr: int = SR) -> np.ndarray:
    sos = eq_chain(preset, sr)
    if sos is None or len(x) == 0:
        return x
    return signal.sosfilt(sos, x).astype(np.float32)


# --------------------------------------------------------------------------- dynamics
def level_voice(x: np.ndarray, sr: int = SR, amount: float = 0.35, target_db: float = -23.0) -> np.ndarray:
    """Gentle gain-riding: evens out loud and quiet sentences. amount 0 = off, 1 = strong."""
    if amount <= 0 or len(x) < sr // 2:
        return x
    win = max(3, int(sr * 0.4))
    rms = np.sqrt(uniform_filter1d(x.astype(np.float64) ** 2, win) + 1e-12)
    rms_db_ = 20 * np.log10(rms)
    gate = rms_db_ > -50.0
    gain_db = np.where(gate, (target_db - rms_db_) * float(amount), 0.0)
    gain_db = np.clip(gain_db, -6.0, 8.0)
    gain_db = uniform_filter1d(gain_db, max(3, int(sr * 0.25)))
    return (x * (10 ** (gain_db / 20))).astype(np.float32)


def measure_lufs(x: np.ndarray, sr: int = SR) -> Optional[float]:
    if len(x) < int(sr * 0.5):
        return None
    try:
        import pyloudnorm as pyln
        v = pyln.Meter(sr).integrated_loudness(x.astype(np.float64))
        return float(v) if np.isfinite(v) else None
    except Exception:
        return None


def normalize_lufs(x: np.ndarray, target: float, sr: int = SR, max_gain_db: float = 24.0) -> tuple[np.ndarray, Optional[float]]:
    cur = measure_lufs(x, sr)
    if cur is None:
        return x, None
    g = max(-max_gain_db, min(max_gain_db, target - cur))
    return (x * db_to_lin(g)).astype(np.float32), cur


def limit(x: np.ndarray, sr: int = SR, ceiling_db: float = -1.0, lookahead_ms: float = 6.0) -> np.ndarray:
    """Look-ahead peak limiter followed by a true-peak safety trim.

    The gain curve is a min-filter (looks `lookahead` ahead and behind) smoothed by a moving average no wider
    than the min-filter, which mathematically guarantees gain <= required gain at every sample.
    """
    if len(x) == 0:
        return x
    ceil = db_to_lin(ceiling_db)
    n = max(3, int(sr * lookahead_ms / 1000))
    env = np.abs(x).astype(np.float64)
    need = np.minimum(1.0, ceil / np.maximum(env, EPS))
    if need.min() < 1.0:
        g = minimum_filter1d(need, size=2 * n + 1, mode="nearest")
        g = uniform_filter1d(g, size=n + 1, mode="nearest")
        g = np.minimum(g, need)
        x = (x * g).astype(np.float32)
    for _ in range(4):                       # inter-sample peaks can still sit slightly above the ceiling
        tp = true_peak_db(x, sr)
        if tp <= ceiling_db + 0.02:
            break
        x = (x * db_to_lin(ceiling_db - tp - 0.05)).astype(np.float32)
    return x


def voice_activity(x: np.ndarray, sr: int = SR, thresh_db: float = -42.0) -> np.ndarray:
    env = uniform_filter1d(np.abs(x), max(1, int(sr * 0.05)))
    return (env > db_to_lin(thresh_db)).astype(np.float32)


def duck_curve(voice: np.ndarray, sr: int, duck_db: float, hold_ms: float = 350.0, ramp_ms: float = 300.0) -> np.ndarray:
    """Per-sample gain for the music bed: dips by `duck_db` while the voice speaks, glides back in the gaps."""
    act = voice_activity(voice, sr)
    act = maximum_filter1d(act, size=max(1, int(sr * hold_ms / 1000)))
    act = uniform_filter1d(act, size=max(1, int(sr * ramp_ms / 1000)))
    return (1.0 - act * (1.0 - db_to_lin(-abs(duck_db)))).astype(np.float32)


# --------------------------------------------------------------------------- music
def load_audio(path: Path, sr: int = SR) -> np.ndarray:
    import soundfile as sf
    data, file_sr = sf.read(str(path), dtype="float32", always_2d=True)
    return resample(mono(data), file_sr, sr)


class DecodeError(Exception):
    """The file could not be read as audio."""


def _decode_av(path: Path) -> tuple[np.ndarray, int]:
    """Decode with PyAV (bundles ffmpeg): handles m4a, aac, opus, webm, mp4 video, ... Returns (n, channels), sr."""
    import av
    chunks: list[np.ndarray] = []
    with av.open(str(path)) as c:
        if not c.streams.audio:
            raise DecodeError("That file has no audio track.")
        st = c.streams.audio[0]
        sr = int(st.rate or 44100)
        layout = "stereo" if (st.channels or 1) > 1 else "mono"
        rs = av.AudioResampler(format="fltp", layout=layout, rate=sr)
        for frame in c.decode(st):
            for f in rs.resample(frame):
                chunks.append(f.to_ndarray().T)
        for f in rs.resample(None):
            chunks.append(f.to_ndarray().T)
    if not chunks:
        raise DecodeError("That file has no audio in it.")
    return np.concatenate(chunks, axis=0).astype(np.float32), sr


def load_any(path: Path) -> tuple[np.ndarray, int]:
    """Read any common audio (or video) file. Returns float32 (samples, channels) and the sample rate."""
    try:
        import soundfile as sf
        data, sr = sf.read(str(path), dtype="float32", always_2d=True)
        if len(data):
            return data, int(sr)
    except Exception:
        pass
    try:
        return _decode_av(path)
    except DecodeError:
        raise
    except Exception as e:
        raise DecodeError("Could not read that file as audio. Try WAV, MP3, M4A, FLAC or OGG.") from e


def loop_to(x: np.ndarray, n: int, xfade_ms: float = 40.0, sr: int = SR) -> np.ndarray:
    """Repeat `x` to exactly `n` samples with short crossfades at the joins."""
    if len(x) == 0:
        return np.zeros(n, np.float32)
    if len(x) >= n:
        return x[:n].copy()
    xf = min(int(sr * xfade_ms / 1000), len(x) // 4)
    out = x.copy()
    fi = np.linspace(0, 1, xf, dtype=np.float32) if xf > 1 else None
    while len(out) < n:
        if fi is not None:
            out[-xf:] = out[-xf:] * fi[::-1] + x[:xf] * fi
            out = np.concatenate([out, x[xf:]])
        else:
            out = np.concatenate([out, x])
    return out[:n]


def mix_music(voice: np.ndarray, music: np.ndarray, sr: int = SR, level_db: float = -20.0, duck_db: float = 9.0,
              intro: float = 1.5, outro: float = 2.5, fade: float = 1.5) -> np.ndarray:
    """Voice on top of a music bed that starts `intro` s before the voice and rings out `outro` s after it."""
    i0, i1 = int(intro * sr), int(outro * sr)
    total = i0 + len(voice) + i1
    bed = loop_to(music, total, sr=sr)
    peak = float(np.percentile(np.abs(bed), 99.5)) or 1.0
    bed = bed / peak * db_to_lin(level_db) * 0.9           # relative to a ~full-scale voice; loudness is set later
    v = np.concatenate([np.zeros(i0, np.float32), voice, np.zeros(i1, np.float32)])
    if duck_db > 0:
        bed = bed * duck_curve(v, sr, duck_db)
    nf = min(int(fade * sr), total // 2)
    if nf > 1:
        ramp = np.linspace(0, 1, nf, dtype=np.float32)
        bed[:nf] *= ramp
        bed[-nf:] *= ramp[::-1]
    return (v + bed).astype(np.float32)


# --------------------------------------------------------------------------- encoders
def wav_bytes(x: np.ndarray, sr: int = SR, bits: int = 16) -> bytes:
    import soundfile as sf
    buf = io.BytesIO()
    sf.write(buf, np.clip(x, -1, 1), sr, format="WAV", subtype="PCM_24" if bits == 24 else "PCM_16")
    return buf.getvalue()


def flac_bytes(x: np.ndarray, sr: int = SR) -> bytes:
    import soundfile as sf
    buf = io.BytesIO()
    sf.write(buf, np.clip(x, -1, 1), sr, format="FLAC", subtype="PCM_24")
    return buf.getvalue()


def mp3_bytes(x: np.ndarray, sr: int = SR, kbps: int = 192) -> bytes:
    import lameenc
    enc = lameenc.Encoder()
    enc.set_bit_rate(int(kbps))
    enc.set_in_sample_rate(int(sr))
    ch = 2 if (x.ndim == 2 and x.shape[1] >= 2) else 1
    enc.set_channels(ch)
    enc.set_quality(2)
    if ch == 2:
        x = x[:, :2]                                   # (samples, 2) interleaves correctly when flattened
    elif x.ndim == 2:
        x = x[:, 0]
    pcm = (np.clip(x, -1, 1) * 32767.0).astype("<i2").tobytes()
    return bytes(enc.encode(pcm)) + bytes(enc.flush())


def encode(x: np.ndarray, fmt: str, sr: int = SR, mp3_kbps: int = 192, wav_bits: int = 16) -> bytes:
    if fmt == "mp3":
        return mp3_bytes(x, sr, mp3_kbps)
    if fmt == "wav":
        return wav_bytes(x, sr, wav_bits)
    if fmt == "flac":
        return flac_bytes(x, sr)
    raise ValueError(f"Unknown audio format: {fmt}")


# --------------------------------------------------------------------------- visualisation
def peaks(x: np.ndarray, buckets: int = 1600) -> list[int]:
    """Interleaved [min, max, min, max...] in -100..100 for drawing the waveform."""
    if len(x) == 0:
        return [0, 0]
    buckets = max(1, min(buckets, len(x)))
    edges = np.linspace(0, len(x), buckets + 1).astype(int)
    out: list[int] = []
    for a, b in zip(edges[:-1], edges[1:]):
        seg = x[a:max(b, a + 1)]
        out += [int(round(float(seg.min()) * 100)), int(round(float(seg.max()) * 100))]
    return out
