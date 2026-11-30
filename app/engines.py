"""Speech engines.

    KokoroEngine      default voices + blends, real per-word timestamps (Apache-2.0, 82M parameters)
    ChatterboxEngine  optional voice cloning from a short recording (MIT; output carries an inaudible watermark)
    MockEngine        deterministic synthetic "speech" for tests and UI development (BOOTH_ENGINE=mock)

An engine turns ONE already-normalised sentence into audio plus word timings. Everything else (pauses, caching,
captions, mastering) lives in render.py, so engines stay small.
"""
from __future__ import annotations

import hashlib
import math
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Optional

import numpy as np

from . import audio
from .config import MODELS, settings
from .voices import KOKORO_IDS, VoiceSpec

SR = audio.SR
ENGINE_VERSION = "1"
KOKORO_REPO = "hexgrad/Kokoro-82M"


class EngineError(RuntimeError):
    """A problem the user can act on (message is shown in the UI as-is)."""


@dataclass
class Synth:
    audio: np.ndarray                                   # float32 mono at SR
    words: list = field(default_factory=list)           # [(text, start, end)] of the spoken (normalised) words


# --------------------------------------------------------------------------- helpers
def _models_ready() -> bool:
    """True when the Kokoro model and every voice are already on disk (then we never touch the network)."""
    snaps = MODELS / "hub" / "models--hexgrad--Kokoro-82M" / "snapshots"
    if not snaps.is_dir():
        return False
    for snap in snaps.iterdir():
        if (snap / "kokoro-v1_0.pth").exists() and (snap / "config.json").exists():
            vdir = snap / "voices"
            if vdir.is_dir() and all((vdir / f"{v}.pt").exists() for v in KOKORO_IDS):
                return True
    return False


def pick_device(pref: str = "auto") -> str:
    try:
        import torch
        if pref in ("auto", "cuda") and torch.cuda.is_available():
            return "cuda"
    except Exception:
        pass
    return "cpu"


# --------------------------------------------------------------------------- Mock
class MockEngine:
    name = "mock"
    label = "Mock"
    device = "cpu"

    def available(self) -> bool:
        return True

    def load(self) -> None:
        pass

    def unload(self) -> None:
        pass

    def can_speak(self, spec: VoiceSpec) -> bool:
        return True

    def synth(self, text: str, spec: VoiceSpec, speed: float = 1.0) -> Synth:
        seed = int(hashlib.sha1(spec.signature().encode()).hexdigest()[:6], 16)
        f0 = 95 + (seed % 120)
        words = text.split()
        rng = np.random.default_rng(seed)
        chunks, timing, t = [], [], 0.0
        for w in words:
            dur = max(0.14, (0.065 * len(w) + 0.06) / max(0.3, speed))
            n = int(dur * SR)
            tt = np.arange(n) / SR
            f = f0 * (1 + 0.15 * math.sin(len(w)))
            sig = sum(np.sin(2 * math.pi * f * k * tt) / k for k in (1, 2, 3, 4))
            sig *= (0.5 + 0.5 * np.sin(2 * math.pi * (3 + len(w) % 3) * tt)) ** 0.5
            sig += 0.02 * rng.standard_normal(n)
            env = np.hanning(n) ** 0.5
            chunks.append((0.22 * sig * env).astype(np.float32))
            timing.append((w, round(t, 3), round(t + dur, 3)))
            t += dur + 0.03
            chunks.append(np.zeros(int(0.03 * SR), np.float32))
        return Synth(np.concatenate(chunks) if chunks else np.zeros(0, np.float32), timing)


# --------------------------------------------------------------------------- Kokoro
class KokoroEngine:
    name = "kokoro"
    label = "Kokoro"

    def __init__(self) -> None:
        self._model = None
        self._pipes: dict = {}
        self._voice_cache: dict = {}
        self.device = "cpu"
        self._lock = threading.Lock()

    def available(self) -> bool:
        import importlib.util
        return importlib.util.find_spec("kokoro") is not None

    def can_speak(self, spec: VoiceSpec) -> bool:
        return spec.engine == "kokoro"

    def load(self) -> None:
        with self._lock:
            if self._model is not None:
                return
            if _models_ready():
                os.environ["HF_HUB_OFFLINE"] = "1"
            try:
                import torch
                from kokoro import KModel
            except Exception as e:                                          # pragma: no cover - env specific
                raise EngineError("The speech engine is not installed. Run Install.bat first.") from e
            self.device = pick_device(settings.all().get("device", "auto"))
            try:
                model = KModel(repo_id=KOKORO_REPO).eval()
                self._model = model.to(self.device)
            except Exception as e:                                          # pragma: no cover - env specific
                raise EngineError("Could not load the Kokoro model. If this is the first run, connect to the internet "
                                  "once so it can download (about 330 MB), or run Install.bat again. "
                                  f"Details: {e}") from e

    def unload(self) -> None:
        with self._lock:
            self._model = None
            self._pipes.clear()
            self._voice_cache.clear()
        try:
            import torch
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except Exception:
            pass

    def _pipe(self, lang: str):
        if lang not in self._pipes:
            from kokoro import KPipeline
            self._pipes[lang] = KPipeline(lang_code=lang, model=self._model, repo_id=KOKORO_REPO)
        return self._pipes[lang]

    def _voice_tensor(self, spec: VoiceSpec):
        key = spec.signature()
        if key in self._voice_cache:
            return self._voice_cache[key]
        import torch
        pipe = self._pipe(spec.lang)
        try:
            if len(spec.parts) == 1:
                vt = pipe.load_voice(next(iter(spec.parts)))
            else:
                vt = sum(float(w) * pipe.load_voice(v) for v, w in spec.parts.items())
                vt = vt.to(torch.float32)
        except Exception as e:                                              # pragma: no cover - env specific
            raise EngineError(f"Could not load voice “{spec.label}”. Run Install.bat to download all voices. "
                              f"Details: {e}") from e
        if len(self._voice_cache) > 24:
            self._voice_cache.clear()
        self._voice_cache[key] = vt
        return vt

    def synth(self, text: str, spec: VoiceSpec, speed: float = 1.0) -> Synth:
        self.load()
        import torch
        pipe = self._pipe(spec.lang)
        vt = self._voice_tensor(spec)
        pcs, words, offset = [], [], 0.0
        with torch.inference_mode():
            for r in pipe(text, voice=vt, speed=float(speed), split_pattern=None):
                if r.audio is None:
                    continue
                a = r.audio.detach().cpu().numpy().astype(np.float32).reshape(-1)
                pcs.append(a)
                for t in (r.tokens or []):
                    s, e = getattr(t, "start_ts", None), getattr(t, "end_ts", None)
                    if s is None or e is None or not str(t.text).strip():
                        continue
                    words.append((str(t.text), offset + float(s), offset + float(e)))
                offset += len(a) / SR
        a = np.concatenate(pcs) if pcs else np.zeros(0, np.float32)
        return Synth(a, words)


# --------------------------------------------------------------------------- Chatterbox (optional)
class ChatterboxEngine:
    name = "chatterbox"
    label = "Chatterbox (voice cloning)"

    def __init__(self) -> None:
        self._model = None
        self.device = "cpu"
        self._lock = threading.Lock()

    def available(self) -> bool:
        import importlib.util
        return importlib.util.find_spec("chatterbox") is not None

    def can_speak(self, spec: VoiceSpec) -> bool:
        return spec.engine == "chatterbox"

    def load(self) -> None:
        with self._lock:
            if self._model is not None:
                return
            if not self.available():
                raise EngineError("Voice cloning is not installed. Run “Install Voice Clone (optional).bat”.")
            from chatterbox.tts import ChatterboxTTS
            self.device = pick_device(settings.all().get("device", "auto"))
            try:
                self._model = ChatterboxTTS.from_pretrained(device=self.device)
            except Exception as e:                                          # pragma: no cover - env specific
                raise EngineError("Could not load the voice-cloning model. It downloads about 3 GB on first use, so "
                                  f"connect to the internet once. Details: {e}") from e

    def unload(self) -> None:
        with self._lock:
            self._model = None
        try:
            import torch
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except Exception:
            pass

    def synth(self, text: str, spec: VoiceSpec, speed: float = 1.0) -> Synth:
        self.load()
        import torch
        with torch.inference_mode():
            wav = self._model.generate(text, audio_prompt_path=spec.ref_path,
                                       exaggeration=float(spec.exaggeration), cfg_weight=float(spec.cfg))
        a = wav.detach().cpu().numpy().astype(np.float32).reshape(-1)
        sr = int(getattr(self._model, "sr", SR))
        a = audio.resample(a, sr, SR)
        a = audio.trim_silence(a, SR, -50, 40)
        # No native timestamps: spread the words across the clip by length (captions stay close to the speech).
        words, total = text.split(), 0.0
        wts = [max(1, len(w)) for w in words]
        s = float(sum(wts)) or 1.0
        dur = len(a) / SR
        timing = []
        for w, wt in zip(words, wts):
            timing.append((w, round(total / s * dur, 3), round((total + wt) / s * dur, 3)))
            total += wt
        return Synth(a, timing)


# --------------------------------------------------------------------------- registry
_engines: dict = {}
_reg_lock = threading.Lock()
LOCK = threading.RLock()                 # one synthesis at a time: models are not thread-safe and the GPU is shared


def forced_kind() -> Optional[str]:
    return os.environ.get("BOOTH_ENGINE") or None


def get_engine(kind: str):
    if forced_kind() == "mock":
        kind = "mock"
    with _reg_lock:
        if kind not in _engines:
            _engines[kind] = {"kokoro": KokoroEngine, "chatterbox": ChatterboxEngine, "mock": MockEngine}[kind]()
        return _engines[kind]


def engine_for(spec: VoiceSpec):
    return get_engine("mock" if forced_kind() == "mock" else spec.engine)


def status() -> dict:
    k, c = get_engine("kokoro"), get_engine("chatterbox")
    mock = forced_kind() == "mock"
    try:
        import torch
        cuda = bool(torch.cuda.is_available())
        gpu = torch.cuda.get_device_name(0) if cuda else ""
    except Exception:
        cuda, gpu = False, ""
    return {
        "mock": mock,
        "kokoro_installed": mock or k.available(),
        "kokoro_loaded": bool(getattr(k, "_model", None)) or mock,
        "models_downloaded": _models_ready(),
        "clone_installed": c.available(),
        "clone_loaded": bool(getattr(c, "_model", None)),
        "device": "cpu (demo)" if mock else (getattr(k, "device", None) if getattr(k, "_model", None) else pick_device(settings.all().get("device", "auto"))),
        "cuda": cuda,
        "gpu": gpu,
    }


def unload_all() -> None:
    for e in list(_engines.values()):
        try:
            e.unload()
        except Exception:
            pass
