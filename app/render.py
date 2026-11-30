"""The render pipeline: script -> sentences -> speech (cached) -> timeline -> mastering -> files.

Edits are cheap: every sentence is cached by (engine, voice, speed, text), so changing one line of a long script
re-speaks only that line.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

import numpy as np

from . import audio, captions, engines, pron, reactions, textproc, voices
from .config import CACHE, MUSIC, OUTPUT, PREVIEWS, VERSION, settings, slugify, write_json
from .engines import ENGINE_VERSION, EngineError
from .schemas import PreviewParams, RenderParams

SR = audio.SR
Progress = Callable[[str, float, str], None]


class RenderError(Exception):
    """A problem the user can fix; the message is shown as-is."""


class Cancelled(Exception):
    pass


# --------------------------------------------------------------------------- cache
def _key(spec: voices.VoiceSpec, speed: float, spoken: str) -> str:
    raw = f"{ENGINE_VERSION}|{spec.engine}|{spec.signature()}|{speed:.3f}|{spoken}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def _cache_path(key: str) -> Path:
    return CACHE / key[:2] / f"{key}.npz"


def cache_get(key: str) -> Optional[tuple[np.ndarray, list]]:
    p = _cache_path(key)
    try:
        with np.load(p, allow_pickle=False) as z:
            a = z["audio"].astype(np.float32) / 32767.0
            words = json.loads(str(z["words"]))
        os.utime(p, None)
        return a, [tuple(w) for w in words]
    except Exception:
        return None


def cache_put(key: str, a: np.ndarray, words: list) -> None:
    p = _cache_path(key)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with open(tmp, "wb") as f:
            np.savez(f, audio=(np.clip(a, -1, 1) * 32767.0).astype(np.int16), words=np.array(json.dumps(words)))
        os.replace(tmp, p)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass


def cache_stats() -> dict:
    n = size = 0
    for f in CACHE.glob("*/*.npz"):
        try:
            size += f.stat().st_size
            n += 1
        except OSError:
            pass
    return {"files": n, "bytes": size}


def cache_prune(limit_mb: int) -> int:
    """Delete least-recently-used cache entries until the cache fits in `limit_mb`. Returns bytes freed."""
    files = []
    for f in CACHE.glob("*/*.npz"):
        try:
            st = f.stat()
            files.append((st.st_atime, st.st_size, f))
        except OSError:
            pass
    total = sum(s for _, s, _ in files)
    limit = max(0, int(limit_mb)) * 1024 * 1024
    freed = 0
    for _, size, f in sorted(files, key=lambda t: t[0]):
        if total - freed <= limit:
            break
        try:
            f.unlink()
            freed += size
        except OSError:
            pass
    return freed


def cache_clear() -> int:
    return cache_prune(0)


# --------------------------------------------------------------------------- helpers
@dataclass
class Item:
    seg: textproc.Segment
    spec: Optional[voices.VoiceSpec] = None
    spoken: str = ""
    audio: Optional[np.ndarray] = None
    words: Optional[list] = None            # engine tokens (normalised words)
    lead: float = 0.0                       # seconds trimmed from the start of the clip
    hit: bool = False


def _speak(item: Item, speed: float, stats: dict) -> None:
    """Fill item.audio / item.words for the given speed, using the cache when possible."""
    spec = item.spec
    assert spec is not None
    use_speed = speed if spec.engine != "chatterbox" else 1.0
    key = _key(spec, use_speed, item.spoken)
    got = cache_get(key)
    if got is not None:
        item.audio, item.words = got
        item.hit = True
        stats["hits"] += 1
    else:
        eng = engines.engine_for(spec)
        t0 = time.time()
        with engines.LOCK:
            res = eng.synth(item.spoken, spec, use_speed)
        stats["synth_s"] += time.time() - t0
        item.audio, item.words, item.hit = res.audio, res.words, False
        stats["misses"] += 1
        if len(item.audio):
            cache_put(key, item.audio, item.words)
    if item.audio is not None and len(item.audio):
        a, b = audio.trim_bounds(item.audio, SR, -50, 35)
        item.lead = a / SR
        item.audio = audio.fade_edges(item.audio[a:b], SR, 6)


def _project_id(title: str, script: str) -> str:
    base = slugify(title or " ".join(script.split()[:6]), "voiceover", 40)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    pid = f"{stamp}-{base}"
    n = 2
    while (OUTPUT / pid).exists():
        pid = f"{stamp}-{base}-{n}"
        n += 1
    return pid


def music_path(mid: str) -> Optional[Path]:
    if not mid or not mid.replace("-", "").replace("_", "").isalnum():
        return None
    for ext in (".mp3", ".wav", ".flac", ".ogg"):
        p = MUSIC / f"{mid}{ext}"
        if p.exists():
            return p
    return None


# --------------------------------------------------------------------------- main
def _style_item(item: Item, strength: float) -> None:
    """Apply the reaction style to a freshly spoken sentence (the cache keeps the plain engine output)."""
    spec = item.spec
    fx = reactions.effect(item.seg.style, strength, time_ok=bool(spec and spec.engine != "chatterbox"))
    if fx is None or item.audio is None or not len(item.audio):
        return
    y, ratio = reactions.apply_style(item.audio, fx, SR)
    item.audio = y
    if ratio != 1.0:
        item.lead = item.lead / ratio
        item.words = [(t, ts / ratio, te / ratio) for t, ts, te in (item.words or [])]


def _engine_speed(base: float, style: Optional[str], strength: float, spec: voices.VoiceSpec) -> float:
    """Engine speed that makes the final sentence last base-speed long after the style's pitch resample."""
    fx = reactions.effect(style, strength, time_ok=spec.engine != "chatterbox")
    if fx is None:
        return base
    return max(0.5, min(2.0, base * fx.speed / fx.ratio))


def _event_clip(name: str, spec: voices.VoiceSpec, strength: float, stats: dict) -> np.ndarray:
    """The audio for one [reaction] event: a spoken vocalisation or a synthesised sound."""
    ev = reactions.EVENTS[name]
    if ev.kind == "noise" or strength <= 0:
        return reactions.noise_event(name, strength, SR)
    if spec.engine == "chatterbox":
        speed = 1.0
    else:
        speed = ev.speed
    it = Item(textproc.Segment("speech", ev.text), spec, ev.text)
    _speak(it, speed, stats)
    if it.audio is None or not len(it.audio):
        return np.zeros(0, dtype=np.float32)
    return audio.fade_edges(reactions.vocal_fx(name, it.audio, strength, SR), SR, 8)


def render(params: RenderParams, progress: Optional[Progress] = None, cancel: Optional[threading.Event] = None,
           out_root: Path = OUTPUT) -> dict:
    t_start = time.time()
    progress = progress or (lambda *a: None)
    cancel = cancel or threading.Event()

    def check() -> None:
        if cancel.is_set():
            raise Cancelled()

    progress("Reading the script", 0.01, "")
    entries = pron.load()
    norm = textproc.Normalizer(entries)
    segs = textproc.parse_script(params.script)
    if not any(s.kind == "speech" for s in segs):
        raise RenderError("The script is empty. Type or paste something to speak.")

    default_spec = voices.resolve(params.voice)
    if default_spec is None:
        raise RenderError(f"The voice “{params.voice}” no longer exists. Pick another one.")
    warnings: list[str] = []
    cache_spec: dict = {}

    items: list[Item] = []
    skipped_non_latin = 0
    for s in segs:
        it = Item(s)
        if s.kind == "event":
            it.spec = (cache_spec.get(s.voice.lower()) or voices.resolve(s.voice)) if s.voice else default_spec
            if it.spec is None:
                raise RenderError(f"Line {s.line}: unknown voice “{s.voice}” in a [voice ...] directive.")
        if s.kind == "speech":
            if s.voice:
                spec = cache_spec.get(s.voice.lower()) or voices.resolve(s.voice)
                if spec is None:
                    raise RenderError(f"Line {s.line}: unknown voice “{s.voice}” in a [voice ...] directive.")
                cache_spec[s.voice.lower()] = spec
            else:
                spec = default_spec
            it.spec = spec
            text, dropped = textproc.strip_unsupported(s.text)
            skipped_non_latin += dropped
            it.spoken = norm.apply(text)
            if not any(ch.isalnum() for ch in it.spoken):
                it.spoken = ""              # nothing speakable (only symbols): becomes a short pause
        items.append(it)
    if skipped_non_latin:
        warnings.append(f"{skipped_non_latin} non-English characters were skipped. The built-in voices speak English only.")
    if not any(i.seg.kind == "speech" and i.spoken for i in items):
        raise RenderError("There is nothing speakable in this script (only symbols or non-English text).")

    specs_used = {i.spec.id: i.spec for i in items if i.spec and (i.spoken or (i.seg.kind == "event" and
                  reactions.EVENTS[i.seg.text].kind == "vocal" and params.reaction_strength > 0))}
    for sp in specs_used.values():
        eng = engines.engine_for(sp)
        if not eng.available():
            raise RenderError("Voice cloning is not installed. Run “Install Voice Clone (optional).bat”." if sp.engine == "chatterbox"
                              else "The speech engine is not installed. Run Install.bat first.")
        if sp.engine == "chatterbox" and not os.path.exists(sp.ref_path):
            raise RenderError(f"The reference recording for “{sp.label}” is missing. Add the voice again.")
    if any(sp.engine == "chatterbox" for sp in specs_used.values()):
        if abs(params.speed - 1.0) > 1e-6 or params.target_seconds:
            warnings.append("Cloned voices ignore the speed setting and cannot be fitted to a target length.")

    speakable = [i for i in items if i.seg.kind == "speech" and i.spoken]
    n_total = len(speakable)
    stats = {"hits": 0, "misses": 0, "synth_s": 0.0}

    def speak_all(speed_mul: float, lo: float, hi: float, label: str) -> None:
        for k, it in enumerate(speakable):
            check()
            sp = (it.seg.speed or 1.0) * params.speed * speed_mul
            sp = max(0.5, min(2.0, sp))
            sp = _engine_speed(sp, it.seg.style, params.reaction_strength, it.spec)
            progress(label, lo + (hi - lo) * k / max(1, n_total), f"Sentence {k + 1} of {n_total}")
            try:
                _speak(it, sp, stats)
                _style_item(it, params.reaction_strength)
            except EngineError as e:
                raise RenderError(str(e)) from e
            except Exception as e:
                raise RenderError(f"The voice engine failed on line {it.seg.line}: {e}") from e

    def timeline_len() -> tuple[float, float]:
        speech = sum(len(i.audio) for i in speakable if i.audio is not None) / SR
        pauses = 0.0
        for k, it in enumerate(items):
            if it.seg.kind == "pause":
                pauses += it.seg.pause
            elif it.seg.kind == "event":
                pauses += (len(it.audio) / SR if it.audio is not None else 0.0) + it.seg.pause
            elif it.spoken and it.audio is not None and len(it.audio):
                pauses += it.seg.pause * (1.0 if it.seg.explicit else params.pause_scale)
        return speech, pauses

    # ---- speak (with optional fit-to-length passes) -----------------------------------------
    fit = None
    for it in items:                                    # reaction sounds are fixed length: make them first
        if it.seg.kind == "event":
            check()
            try:
                it.audio = _event_clip(it.seg.text, it.spec, params.reaction_strength, stats) if params.reaction_strength > 0 \
                    else np.zeros(0, dtype=np.float32)
            except EngineError as e:
                raise RenderError(str(e)) from e
    speak_all(1.0, 0.02, 0.84 if params.target_seconds else 0.86, "Speaking")
    if params.target_seconds and not any(sp.engine == "chatterbox" for sp in specs_used.values()):
        target = float(params.target_seconds)
        mul = 1.0
        for attempt in range(3):
            speech, pauses = timeline_len()
            avail = max(0.5, target - pauses - 0.4)
            factor = speech / avail
            if abs(factor - 1.0) <= 0.015:
                break
            new_mul = max(0.6 / params.speed, min(1.6 / params.speed, mul * factor))
            if abs(new_mul - mul) < 0.005:
                break
            mul = new_mul
            speak_all(mul, 0.45 + 0.13 * attempt, 0.58 + 0.13 * attempt, f"Fitting to {target:.0f}s")
        speech, pauses = timeline_len()
        total = speech + pauses + 0.4
        fit = {"target": target, "got": round(total, 2), "speed_factor": round(mul, 3)}
        if abs(total - target) / target > 0.04:
            warnings.append(f"Could not hit {target:.0f}s exactly (got {total:.1f}s). Speed is limited to a natural range; "
                            "shorten the script or use [pause] directives to close the gap.")

    # ---- assemble timeline ------------------------------------------------------------------
    check()
    progress("Assembling", 0.88, "")
    pieces: list[np.ndarray] = [audio.silence(0.12)]
    cursor = int(0.12 * SR)
    seg_rows, word_rows = [], []
    aligned_all: list[captions.Word] = []
    for it in items:
        s = it.seg
        start = cursor
        if s.kind == "pause":
            pieces.append(audio.silence(s.pause))
            cursor += len(pieces[-1])
            seg_rows.append({"i": s.index, "kind": "pause", "start": round(start / SR, 3), "end": round(cursor / SR, 3),
                             "line": s.line})
            continue
        if s.kind == "event":
            if it.audio is not None and len(it.audio):
                pieces.append(it.audio)
                cursor += len(it.audio)
                seg_rows.append({"i": s.index, "kind": "event", "name": s.text, "start": round(start / SR, 3),
                                 "end": round(cursor / SR, 3), "line": s.line})
                if s.pause > 0:
                    pieces.append(audio.silence(s.pause))
                    cursor += len(pieces[-1])
            continue
        if not it.spoken or it.audio is None or not len(it.audio):
            if it.spoken:
                warnings.append(f"Line {s.line} produced no audio and was skipped.")
            continue
        a = it.audio
        pieces.append(a)
        cursor += len(a)
        dur = len(a) / SR
        # engine tokens are relative to the un-trimmed clip: shift by the trimmed lead-in
        toks = [(t, max(0.0, ts - it.lead), max(0.0, te - it.lead)) for t, ts, te in (it.words or [])]
        orig_words = textproc.strip_unsupported(s.text)[0]
        aligned = captions.align_words(orig_words, toks, dur, weigh=lambda w: max(1, len(norm.apply(w)) or len(w)))
        base = start / SR
        aligned = [(w, round(base + min(ws, dur), 3), round(base + min(we, dur), 3)) for w, ws, we in aligned]
        aligned_all.extend(aligned)
        seg_rows.append({"i": s.index, "kind": "speech", "text": s.text, "start": round(base, 3),
                         "end": round(cursor / SR, 3), "line": s.line, "voice": it.spec.id if it.spec else "",
                         "style": s.style if params.reaction_strength > 0 else None})
        for w, ws, we in aligned:
            word_rows.append({"w": w, "s": ws, "e": we, "i": s.index})
        gap = s.pause * (1.0 if s.explicit else params.pause_scale)
        if gap > 0:
            pieces.append(audio.silence(gap))
            cursor += len(pieces[-1])
    voice_track = np.concatenate(pieces)
    # trim trailing silence beyond a short tail
    tail = int(0.35 * SR)
    a_, b_ = audio.trim_bounds(voice_track, SR, -55, 0)
    voice_track = voice_track[: min(len(voice_track), b_ + tail)]
    shift = 0.0

    # ---- master -----------------------------------------------------------------------------
    check()
    progress("Mastering", 0.90, "")
    v = audio.apply_eq(voice_track, params.eq, SR)
    v = audio.level_voice(v, SR, params.leveler)
    music_info = None
    if params.music and params.music.id:
        mp = music_path(params.music.id)
        if mp is None:
            raise RenderError("The selected music track is missing. Choose another one or turn music off.")
        try:
            bed = audio.load_audio(mp, SR)
        except Exception:
            raise RenderError("Could not read the music file. Use WAV, MP3, FLAC or OGG.") from None
        m = params.music
        if params.loudness is not None:               # set the voice level first, then lay the bed under it
            v, _ = audio.normalize_lufs(v, params.loudness, SR)
        v = audio.mix_music(v, bed, SR, m.level_db, m.duck_db, m.intro, m.outro, m.fade)
        shift = m.intro
        music_info = {"id": m.id, "intro": m.intro, "outro": m.outro}
    lufs_before = None
    if params.loudness is not None:
        v, lufs_before = audio.normalize_lufs(v, params.loudness, SR)
    v = audio.limit(v, SR, params.ceiling_db)
    final = v
    if shift:
        seg_rows = [dict(r, start=round(r["start"] + shift, 3), end=round(r["end"] + shift, 3)) for r in seg_rows]
        word_rows = [dict(r, s=round(r["s"] + shift, 3), e=round(r["e"] + shift, 3)) for r in word_rows]
        aligned_all = [(w, round(s + shift, 3), round(e + shift, 3)) for w, s, e in aligned_all]

    # ---- write files ------------------------------------------------------------------------
    check()
    progress("Writing files", 0.94, "")
    pid = _project_id(params.title, params.script)
    out = out_root / pid
    out.mkdir(parents=True, exist_ok=True)
    files = {}
    for fmt in params.formats:
        name = f"voiceover.{fmt}"
        (out / name).write_bytes(audio.encode(final, fmt, SR, params.mp3_kbps, params.wav_bits))
        files[fmt] = name
    cap_files = {}
    if params.captions:
        c = params.captions
        cues = captions.build_cues(aligned_all, c.style, c.max_chars, c.max_lines)
        for f in c.formats:
            name, fn = captions.CAPTION_FORMATS[f]
            (out / name).write_text(fn(cues, aligned_all), encoding="utf-8")
            cap_files[f] = name
    (out / "script.txt").write_text(params.script, encoding="utf-8")
    # the karaoke transcript always gets word timings, whatever caption formats were chosen
    write_json(out / "timeline.json", {"segments": seg_rows, "words": word_rows})

    duration = len(final) / SR
    wc = len(aligned_all)
    stats_out = {
        "duration": round(duration, 2),
        "words": wc,
        "sentences": n_total,
        "wpm": round(wc / max(0.01, (duration - shift - 0.4)) * 60) if wc else 0,
        "lufs": None if audio.measure_lufs(final, SR) is None else round(audio.measure_lufs(final, SR), 1),
        "true_peak": round(audio.true_peak_db(final, SR), 1),
        "cache_hits": stats["hits"], "cache_misses": stats["misses"],
        "synth_seconds": round(stats["synth_s"], 1),
        "render_seconds": round(time.time() - t_start, 1),
    }
    meta = {
        "id": pid, "title": params.title or " ".join(params.script.split()[:8]), "created": datetime.now().isoformat(timespec="seconds"),
        "app_version": VERSION, "params": params.model_dump(), "files": files, "captions": cap_files,
        "stats": stats_out, "voices": [{"id": s.id, "name": s.label} for s in specs_used.values()],
        "fit": fit, "music": music_info, "warnings": warnings, "peaks": audio.peaks(final, 1600),
        "device": engines.status().get("device"),
    }
    write_json(out / "project.json", meta)
    try:
        cache_prune(int(settings.all().get("cache_limit_mb", 2048)))
    except Exception:
        pass
    progress("Done", 1.0, "")
    return meta


# --------------------------------------------------------------------------- previews
def preview(p: PreviewParams) -> Path:
    spec = voices.adhoc_blend(p.parts) if p.parts else voices.resolve(p.voice)
    if spec is None:
        raise RenderError("That voice no longer exists.")
    eng = engines.engine_for(spec)
    if not eng.available():
        raise RenderError("Voice cloning is not installed." if spec.engine == "chatterbox" else "The speech engine is not installed. Run Install.bat first.")
    norm = textproc.Normalizer(pron.load())
    segs = textproc.parse_script(p.text)
    if not any(sg.kind in ("speech", "event") for sg in segs):
        raise RenderError("Type a few words to hear.")
    for sg in segs:
        if sg.kind == "speech":
            sg.text = textproc.strip_unsupported(sg.text)[0].replace("\n", " ")
    speed = p.speed if spec.engine != "chatterbox" else 1.0
    sig = "|".join(f"{sg.kind}:{sg.style}:{sg.text}" for sg in segs)
    key = hashlib.sha1(f"pv2|{ENGINE_VERSION}|{spec.signature()}|{speed:.3f}|{p.eq}|{p.reaction_strength:.2f}|{sig}".encode()).hexdigest()
    path = PREVIEWS / f"{key}.mp3"
    if not path.exists():
        stats = {"hits": 0, "misses": 0, "synth_s": 0.0}
        parts: list[np.ndarray] = []
        try:
            for sg in segs:
                if sg.kind == "pause":
                    parts.append(audio.silence(min(sg.pause, 2.0)))
                elif sg.kind == "event":
                    if p.reaction_strength > 0:
                        parts += [_event_clip(sg.text, spec, p.reaction_strength, stats), audio.silence(0.12)]
                else:
                    spoken = norm.apply(sg.text)
                    if not any(ch.isalnum() for ch in spoken):
                        continue
                    it = Item(sg, spec, spoken)
                    _speak(it, _engine_speed(speed, sg.style, p.reaction_strength, spec), stats)
                    _style_item(it, p.reaction_strength)
                    if it.audio is not None and len(it.audio):
                        parts += [it.audio, audio.silence(0.18)]
        except EngineError as e:
            raise RenderError(str(e)) from e
        if not parts or not sum(len(x) for x in parts):
            raise RenderError("The engine returned no audio for that text.")
        y = audio.apply_eq(np.concatenate(parts), p.eq, SR)
        y, _ = audio.normalize_lufs(np.concatenate([audio.silence(0.05), y, audio.silence(0.15)]), -18.0, SR)
        y = audio.limit(y, SR, -1.0)
        path.write_bytes(audio.mp3_bytes(y, SR, 160))
        # keep the preview folder small
        olds = sorted(PREVIEWS.glob("*.mp3"), key=lambda f: f.stat().st_mtime)
        for f in olds[:-60]:
            try:
                f.unlink()
            except OSError:
                pass
    return path
