"""Reactions: ElevenLabs-style delivery tags for the built-in voices, plus an automatic tagger for SRT cues.

Two kinds of tag, both written in square brackets inside a script:

  style tags   [whispers] [excited] [sad] [angry] ...   change HOW the following text is spoken.
               They last until [normal], another style tag, or the end of the paragraph.
  event tags   [laughs] [sighs] [gasps] [applause] ...  insert a short sound between sentences.

Honest scope: Kokoro and the other engines have no emotion control. Style tags are produced by changing the delivery
(speed, pitch, level, tone, a noise-based whisper and light saturation for shouting) and event tags are either a
spoken vocalisation ("Ha ha ha") or a synthesised breath/applause sound. It is a convincing everyday effect, not an
actor. Strength 0 turns every reaction off.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional, Sequence

import numpy as np
from scipy import signal
from scipy.ndimage import uniform_filter1d

from . import audio


# --------------------------------------------------------------------------- catalogue
@dataclass(frozen=True)
class Style:
    label: str
    hint: str
    speed: float = 1.0          # tempo multiplier
    pitch: float = 0.0          # semitones
    gain: float = 0.0           # dB
    whisper: bool = False
    drive: float = 0.0          # 0..1 saturation (shouting)
    tone: str = "neutral"       # EQ preset blended in


STYLES: dict[str, Style] = {
    "whisper":   Style("Whisper", "Breathy and close to the microphone", speed=0.93, gain=-1.5, whisper=True),
    "excited":   Style("Excited", "Faster, brighter, a little louder", speed=1.10, pitch=1.2, gain=1.0, tone="bright"),
    "cheerful":  Style("Cheerful", "Warm and upbeat", speed=1.05, pitch=0.8, gain=0.5),
    "sad":       Style("Sad", "Slower, lower and softer", speed=0.88, pitch=-1.1, gain=-2.0, tone="warm"),
    "tired":     Style("Tired", "Slow and low on energy", speed=0.84, pitch=-1.3, gain=-2.5, tone="warm"),
    "calm":      Style("Calm", "Even and unhurried", speed=0.93, pitch=-0.4, gain=-1.0, tone="warm"),
    "serious":   Style("Serious", "Measured and lower", speed=0.95, pitch=-0.8, gain=0.0, tone="warm"),
    "dramatic":  Style("Dramatic", "Slow, weighty, a touch louder", speed=0.86, pitch=-0.7, gain=1.0, tone="warm"),
    "curious":   Style("Curious", "Lifted and light", speed=1.0, pitch=0.8, gain=0.0),
    "nervous":   Style("Nervous", "Quick and a little tight", speed=1.12, pitch=0.6, gain=-1.0),
    "sarcastic": Style("Sarcastic", "Dry, slightly slower", speed=0.92, pitch=-0.5, gain=0.0),
    "angry":     Style("Angry", "Hard, forward and louder", speed=1.06, pitch=0.3, gain=2.5, drive=0.35, tone="clarity"),
    "shout":     Style("Shout", "Loud and pushed", speed=1.04, pitch=0.8, gain=4.0, drive=0.6, tone="clarity"),
}


@dataclass(frozen=True)
class Event:
    label: str
    hint: str
    kind: str                                   # "vocal" (the voice says it) | "noise" (synthesised)
    text: str = ""                              # vocal: what the voice says
    speed: float = 1.0                          # vocal: engine speed
    pitch: float = 0.0                          # vocal: semitones
    gain: float = 0.0                           # vocal: dB


EVENTS: dict[str, Event] = {
    "laugh":    Event("Laugh", "The voice laughs", "vocal", "Ha ha ha ha!", 1.22, 0.6, 0.0),
    "chuckle":  Event("Chuckle", "A short, quiet laugh", "vocal", "Heh heh.", 1.05, 0.0, -2.0),
    "giggle":   Event("Giggle", "A light giggle", "vocal", "Hee hee hee.", 1.25, 1.4, -2.0),
    "hmm":      Event("Hmm", "A thinking sound", "vocal", "Hmm.", 0.8, -0.5, -2.0),
    "ooh":      Event("Ooh", "Impressed", "vocal", "Ooh.", 0.9, 0.5, -2.0),
    "aww":      Event("Aww", "Sympathetic", "vocal", "Aww.", 0.85, 0.0, -2.0),
    "ahem":     Event("Clear throat", "Ahem", "vocal", "Ahem.", 1.0, -0.5, -1.0),
    "sigh":     Event("Sigh", "A long breath out", "noise"),
    "gasp":     Event("Gasp", "A sharp breath in", "noise"),
    "breath":   Event("Breath", "A soft breath in", "noise"),
    "sniff":    Event("Sniff", "Two short sniffs", "noise"),
    "applause": Event("Applause", "A short round of applause", "noise"),
}

ALIASES = {
    # styles
    "whispers": "whisper", "whispering": "whisper", "whispered": "whisper", "softly": "whisper", "quietly": "whisper",
    "excitedly": "excited", "happy": "cheerful", "happily": "cheerful", "sadly": "sad", "tearful": "sad", "crying": "sad",
    "angrily": "angry", "furious": "angry", "shouts": "shout", "shouting": "shout", "yells": "shout", "yelling": "shout",
    "calmly": "calm", "seriously": "serious", "curiously": "curious", "nervously": "nervous",
    "dramatically": "dramatic", "sarcastically": "sarcastic", "sleepy": "tired", "tiredly": "tired",
    # events
    "laughs": "laugh", "laughing": "laugh", "laughter": "laugh", "chuckles": "chuckle", "giggles": "giggle",
    "sighs": "sigh", "sighing": "sigh", "gasps": "gasp", "breathes": "breath", "breathing": "breath", "inhales": "breath",
    "inhale": "breath", "sniffs": "sniff", "clears throat": "ahem", "clear throat": "ahem", "throat clear": "ahem",
    "applauds": "applause", "clapping": "applause", "claps": "applause",
}
NORMAL_NAMES = ("normal", "neutral", "default", "reset")


def lookup(tag: str) -> Optional[tuple[str, str]]:
    """('style'|'event'|'normal', canonical-name) for a tag body such as 'whispers' or '/excited', else None."""
    t = re.sub(r"\s+", " ", (tag or "").strip().lower())
    if t.startswith("/"):
        return ("normal", "normal")
    t = ALIASES.get(t, t)
    if t in NORMAL_NAMES:
        return ("normal", "normal")
    if t in STYLES:
        return ("style", t)
    if t in EVENTS:
        return ("event", t)
    return None


def _all_names() -> list[str]:
    names = set(STYLES) | set(EVENTS) | set(ALIASES) | set(NORMAL_NAMES)
    return sorted(names, key=len, reverse=True)


# Regex fragment matching any reaction tag body (without brackets). Used by the script parser.
TAG_BODY = r"/\s*[a-z]*|(?:" + "|".join(re.escape(n).replace(r"\ ", r"\s+") for n in _all_names()) + ")"
LOOKS_LIKE_TAG = re.compile(r"\[\s*([A-Za-z][A-Za-z ]{1,24})\s*\]")


def catalog() -> dict:
    return {
        "styles": [{"name": k, "label": v.label, "hint": v.hint} for k, v in STYLES.items()],
        "events": [{"name": k, "label": v.label, "hint": v.hint} for k, v in EVENTS.items()],
    }


# --------------------------------------------------------------------------- style delivery
@dataclass
class Effect:
    speed: float
    ratio: float            # resample ratio that produces the pitch change (1 = none)
    gain_db: float
    whisper: bool
    drive: float
    tone: str
    blend: float


def effect(name: Optional[str], strength: float, time_ok: bool = True) -> Optional[Effect]:
    """The concrete processing for a style at a given strength, or None when there is nothing to do."""
    st = STYLES.get(name or "")
    if not st or strength <= 0:
        return None
    s = float(strength)
    speed = 1.0 + (st.speed - 1.0) * s if time_ok else 1.0
    pitch = st.pitch * s if time_ok else 0.0
    return Effect(speed=max(0.6, min(1.6, speed)), ratio=2.0 ** (pitch / 12.0), gain_db=st.gain * s, whisper=st.whisper,
                  drive=max(0.0, min(1.0, st.drive * s)), tone=st.tone, blend=max(0.0, min(1.0, s)))


def whisperize(x: np.ndarray, sr: int) -> np.ndarray:
    """Replace the voiced excitation with noise while keeping the spectral envelope and timing."""
    if len(x) < 2048:
        return x
    nper, nover = 1024, 768
    _, _, z = signal.stft(x, sr, nperseg=nper, noverlap=nover)
    mag = np.abs(z)
    env = np.sqrt(np.maximum(uniform_filter1d(mag ** 2, size=9, axis=0), 0.0))          # smooth along frequency: removes the harmonics
    rng = np.random.default_rng(7)
    ph = np.exp(1j * rng.uniform(0.0, 2.0 * np.pi, env.shape))
    _, y = signal.istft(env * ph, sr, nperseg=nper, noverlap=nover)
    y = y[: len(x)]
    if len(y) < len(x):
        y = np.pad(y, (0, len(x) - len(y)))
    sos = signal.butter(2, 160.0 / (sr / 2), "highpass", output="sos")
    y = np.nan_to_num(signal.sosfilt(sos, y)).astype(np.float32)
    r_in, r_out = float(np.sqrt(np.mean(x ** 2)) + 1e-9), float(np.sqrt(np.mean(y ** 2)) + 1e-9)
    return (y * (r_in / r_out) * 0.85).astype(np.float32)


def apply_style(x: np.ndarray, fx: Effect, sr: int) -> tuple[np.ndarray, float]:
    """Process one sentence. Returns (audio, ratio): durations and word times are divided by `ratio`."""
    if x is None or len(x) == 0:
        return x, 1.0
    y = x.astype(np.float32)
    ratio = 1.0
    if fx.whisper:
        y = whisperize(y, sr)
    if abs(fx.ratio - 1.0) > 1e-3:
        r = max(0.8, min(1.25, fx.ratio))
        y = signal.resample_poly(y, 1000, int(round(1000 * r))).astype(np.float32)
        ratio = len(x) / max(1, len(y))
    if fx.tone != "neutral" and fx.blend > 0:
        y = ((1.0 - fx.blend) * y + fx.blend * audio.apply_eq(y, fx.tone, sr)).astype(np.float32)
    if fx.drive > 0:
        k = 1.0 + 4.0 * fx.drive
        y = (np.tanh(y * k) / np.tanh(k)).astype(np.float32)
    if fx.gain_db:
        y = (y * audio.db_to_lin(fx.gain_db)).astype(np.float32)
    return y, ratio


# --------------------------------------------------------------------------- event sounds
def _band(noise: np.ndarray, sr: int, lo: float, hi: float) -> np.ndarray:
    hi = min(hi, sr / 2 - 100)
    sos = signal.butter(3, [lo / (sr / 2), hi / (sr / 2)], "bandpass", output="sos")
    return signal.sosfilt(sos, noise)


def _breath(sr: int, dur: float, peak: float, lo: float, hi: float, bright_to_dark: bool, level_db: float,
            attack_pow: float = 1.6, seed: int = 1) -> np.ndarray:
    rng = np.random.default_rng(seed)
    n = int(dur * sr)
    t = np.linspace(0.0, 1.0, n, endpoint=False)
    noise = rng.normal(0, 1, n)
    bright = _band(noise, sr, lo, hi)
    dark = _band(noise, sr, lo, max(lo * 2.2, hi * 0.35))
    mix = t if bright_to_dark else 1.0 - t
    y = bright * (1.0 - mix) + dark * mix if bright_to_dark else dark * (1.0 - mix) + bright * mix
    env = np.where(t < peak, (t / max(peak, 1e-3)) ** attack_pow, np.exp(-(t - peak) / (max(1e-3, (1 - peak)) * 0.45)))
    y = y * env
    y = y / (np.sqrt(np.mean(y ** 2)) + 1e-9) * audio.db_to_lin(level_db)
    return audio.fade_edges(y.astype(np.float32), sr, 12)


def noise_event(name: str, strength: float, sr: int) -> np.ndarray:
    """A synthesised sound for the noise events. Levels are relative to a typical voice around -20 dBFS."""
    g = float(max(0.0, min(1.5, strength)))
    if g <= 0:
        return np.zeros(0, dtype=np.float32)
    boost = 20.0 * np.log10(max(g, 0.05)) if g < 1 else 3.0 * (g - 1.0)
    if name == "sigh":
        y = _breath(sr, 1.15, 0.22, 250, 5200, True, -29 + boost, 1.4, 11)
    elif name == "gasp":
        y = _breath(sr, 0.38, 0.62, 500, 7000, False, -25 + boost, 2.2, 12)
    elif name == "breath":
        y = _breath(sr, 0.62, 0.55, 250, 4200, False, -30 + boost, 1.8, 13)
    elif name == "sniff":
        a = _breath(sr, 0.11, 0.35, 1500, 6500, False, -29 + boost, 1.2, 14)
        y = np.concatenate([a, audio.silence(0.10, sr), a * 0.8])
    elif name == "applause":
        rng = np.random.default_rng(15)
        dur = 2.2
        n = int(dur * sr)
        hits = (rng.random(n) < 0.012).astype(np.float64) * rng.normal(0, 1, n)       # dense random claps
        y = _band(hits + 0.05 * rng.normal(0, 1, n), sr, 900, 7500)
        t = np.linspace(0, 1, n, endpoint=False)
        env = np.minimum(1, t / 0.12) * np.exp(-np.maximum(0, t - 0.55) * 3.4)
        y = y * env
        y = y / (np.sqrt(np.mean(y ** 2)) + 1e-9) * audio.db_to_lin(-30 + boost)
        y = audio.fade_edges(y.astype(np.float32), sr, 20)
    else:
        return np.zeros(0, dtype=np.float32)
    return y.astype(np.float32)


def vocal_fx(name: str, a: np.ndarray, strength: float, sr: int) -> np.ndarray:
    """Pitch and level for the spoken events (laughs and so on)."""
    ev = EVENTS.get(name)
    if ev is None or a is None or len(a) == 0:
        return a
    out = a
    if abs(ev.pitch) > 0.05:
        r = 2.0 ** (ev.pitch * min(1.0, strength) / 12.0)
        out = signal.resample_poly(out, 1000, int(round(1000 * r))).astype(np.float32)
    g = ev.gain + (0.0 if strength >= 1 else 20.0 * np.log10(max(strength, 0.05)))
    return (out * audio.db_to_lin(g)).astype(np.float32)


# --------------------------------------------------------------------------- automatic tagging of cues
_R = re.IGNORECASE
# (name, regex, score, reason) -- style rules
_STYLE_RULES: list[tuple[str, "re.Pattern[str]", float, str]] = [
    ("whisper", re.compile(r"\b(secret|secretly|shh+|hush|whisper(ed|ing)?|between us|don'?t tell|nobody knows|quietly)\b", _R), 3.0, "secret or quiet"),
    ("sad", re.compile(r"\b(sorry|sad|sadly|passed away|died|death|lost (him|her|them|everything)|loss of|tragic|tragedy|heartbroken|heartbreaking|grief|funeral|tears|miss (him|her|you|them)|goodbye|farewell|unfortunately)\b", _R), 2.6, "sad words"),
    ("tired", re.compile(r"\b(tired|exhausted|sleepy|worn out|long day|can'?t keep my eyes)\b", _R), 2.4, "tired words"),
    ("calm", re.compile(r"\b(relax|breathe|take a (deep )?breath|calm|peaceful|gently|slowly|rest|quiet)\b", _R), 2.2, "calm words"),
    ("angry", re.compile(r"\b(angry|furious|outrage(d|ous)?|unacceptable|how dare|sick of|fed up|ridiculous|enough is enough|disgusting)\b", _R), 2.8, "angry words"),
    ("shout", re.compile(r"\b(stop|watch out|run|get out|look out|help)!+", _R), 2.4, "urgent shout"),
    ("excited", re.compile(r"\b(wow|amazing|incredible|awesome|fantastic|unbelievable|finally|we did it|congratulations|best (day|news)|can'?t wait|so excited|thrilled|brilliant|yes)\b", _R), 2.4, "excited words"),
    ("cheerful", re.compile(r"\b(welcome|hello|hi there|good (morning|evening|afternoon)|thank you|thanks|great to (see|have)|happy|delighted|glad|enjoy)\b", _R), 2.0, "friendly words"),
    ("curious", re.compile(r"^(what if|have you ever|did you ever|ever wonder|why do|why does|how come|what happens|imagine)\b", _R), 2.2, "curious question"),
    ("nervous", re.compile(r"\b(nervous|afraid|scared|worried|anxious|terrified|trembling|what if)\b", _R), 2.2, "nervous words"),
    ("serious", re.compile(r"\b(warning|danger(ous)?|critical|important|remember this|seriously|must|never forget|crisis|emergency)\b", _R), 2.1, "serious words"),
    ("dramatic", re.compile(r"\b(suddenly|everything changed|that night|and then|in the end|the truth is|nothing would ever)\b", _R), 2.0, "dramatic beat"),
    ("sarcastic", re.compile(r"\b(oh great|sure,? because|yeah right|as if|how nice|what a surprise|thanks a lot)\b", _R), 2.4, "sarcasm"),
]
_EVENT_RULES: list[tuple[str, "re.Pattern[str]", float, str]] = [
    ("laugh", re.compile(r"\b(ha(\s?ha)+|lol|lmao|rofl|hehe+|ahaha+)\b", _R), 3.0, "laughter in the text"),
    ("chuckle", re.compile(r"\b(funny|hilarious|joke|kidding|silly|ridiculous)\b", _R), 2.0, "humour"),
    ("sigh", re.compile(r"(\b(ugh|sigh|oh well|if only|i guess|whatever|anyway)\b|^unfortunately\b|^sadly\b)", _R), 2.4, "resigned tone"),
    ("gasp", re.compile(r"\b(oh my (god|gosh)|omg|whoa|no way|can'?t believe|unbelievable|shocking|you won'?t believe)\b", _R), 2.6, "surprise"),
    ("applause", re.compile(r"\b(round of applause|give (it )?up for|congratulations|well done|please welcome|put your hands together)\b", _R), 2.6, "applause cue"),
    ("hmm", re.compile(r"^(hmm+|let me think|let'?s see|well,? let'?s see|i wonder)\b", _R), 2.4, "thinking"),
    ("ahem", re.compile(r"^(ahem|excuse me|ladies and gentlemen)\b", _R), 2.4, "attention"),
    ("aww", re.compile(r"\b(aww+|so cute|adorable|sweet of you)\b", _R), 2.4, "sympathy"),
]
DENSITY = {"low": 3.0, "normal": 2.0, "high": 1.2}


def annotate(cues: Sequence[dict], features: Optional[Sequence[Optional[dict]]] = None, density: str = "normal") -> list[dict]:
    """Choose at most one event and one style for each cue.

    cues: [{"text": str}]; features: per cue {"rms_db": float, "wps": float} measured from the source audio (optional).
    Returns [{"event": name|None, "style": name|None, "reason": str}] in the same order.
    """
    thr = DENSITY.get(density, DENSITY["normal"])
    feats = list(features) if features else [None] * len(cues)
    rms = [f["rms_db"] for f in feats if f and f.get("rms_db") is not None]
    wps = [f["wps"] for f in feats if f and f.get("wps")]
    med_rms = float(np.median(rms)) if rms else None
    med_wps = float(np.median(wps)) if wps else None
    out: list[dict] = []
    for cue, f in zip(cues, feats):
        text = " ".join(str(cue.get("text", "")).split())
        style_score: dict[str, tuple[float, str]] = {}
        event_score: dict[str, tuple[float, str]] = {}

        def bump(table, name, score, why):
            if score > table.get(name, (0, ""))[0]:
                table[name] = (score, why)

        for name, rx, sc, why in _STYLE_RULES:
            if rx.search(text):
                bump(style_score, name, sc, why)
        for name, rx, sc, why in _EVENT_RULES:
            if rx.search(text):
                bump(event_score, name, sc, why)
        words = text.split()
        caps = [w for w in words if len(re.sub(r"[^A-Za-z]", "", w)) >= 3 and re.sub(r"[^A-Za-z]", "", w).isupper()]
        if len(caps) >= 2 or (caps and text.endswith("!")):
            bump(style_score, "shout", 2.6, "capital letters")
        if text.endswith("!!") or text.endswith("?!"):
            bump(style_score, "excited", 1.6, "strong punctuation")
        elif text.endswith("!"):
            bump(style_score, "excited", 1.0, "exclamation")
        if text.endswith("...") or text.endswith("…"):
            bump(style_score, "calm", 0.8, "trailing off")
        if f and med_rms is not None and f.get("rms_db") is not None:
            d = f["rms_db"] - med_rms
            if d >= 7:
                bump(style_score, "shout", 2.2, "much louder than the rest")
            elif d >= 4:
                bump(style_score, "excited", style_score.get("excited", (0, ""))[0] + 1.4, "louder than the rest")
            elif d <= -6 and len(words) <= 14:
                bump(style_score, "whisper", style_score.get("whisper", (0, ""))[0] + 1.4, "much quieter than the rest")
            if d <= -3 and med_wps and f.get("wps") and f["wps"] < med_wps * 0.75:
                bump(style_score, "sad", style_score.get("sad", (0, ""))[0] + 1.3, "slow and quiet")
            elif med_wps and f.get("wps") and f["wps"] > med_wps * 1.3 and d >= 1:
                bump(style_score, "excited", style_score.get("excited", (0, ""))[0] + 1.0, "fast and loud")
        style = max(style_score.items(), key=lambda kv: kv[1][0]) if style_score else None
        event = max(event_score.items(), key=lambda kv: kv[1][0]) if event_score else None
        reasons = []
        res = {"event": None, "style": None, "reason": ""}
        if event and event[1][0] >= max(thr, 1.8):
            res["event"] = event[0]
            reasons.append(f"{EVENTS[event[0]].label}: {event[1][1]}")
        if style and style[1][0] >= thr:
            res["style"] = style[0]
            reasons.append(f"{STYLES[style[0]].label}: {style[1][1]}")
        res["reason"] = "; ".join(reasons)
        out.append(res)
    return out


def tag_text(event: Optional[str], style: Optional[str]) -> str:
    """'[laughs] [excited] ' prefix for a cue (empty when there is nothing)."""
    parts = []
    if event:
        parts.append(f"[{ {'laugh': 'laughs', 'chuckle': 'chuckles', 'giggle': 'giggles', 'sigh': 'sighs', 'gasp': 'gasps', 'ahem': 'clears throat'}.get(event, event) }]")
    if style:
        parts.append(f"[{style}]")
    return (" ".join(parts) + " ") if parts else ""
