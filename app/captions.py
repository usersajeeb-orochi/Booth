"""Word timings -> captions (SRT / WebVTT / word JSON / plain text).

The speech engine times *normalised* words ("twenty twenty-four"), but captions must show the author's own
words ("2024"). `align_words` maps one onto the other proportionally, so every original word gets a start/end.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Callable, Optional, Sequence

from .textproc import _NEVER_SPLIT

Word = tuple[str, float, float]          # (text, start_s, end_s)


# --------------------------------------------------------------------------- alignment
def _timeline(tokens: Sequence[Word], duration: float):
    """Piecewise-linear map from a 0..1 position in the spoken text to seconds."""
    toks = [(t, s, e) for t, s, e in tokens if t.strip()]
    if not toks:
        return lambda f: f * duration
    weights = [max(1, len(t.strip())) for t, _, _ in toks]
    total = float(sum(weights))
    xs, ys = [0.0], [max(0.0, toks[0][1])]
    acc = 0.0
    prev_end = ys[0]
    for (t, s, e), w in zip(toks, weights):
        s = max(s, prev_end)
        e = max(e, s)
        if s > prev_end + 1e-6:                       # gap (breath / comma): spread it across the boundary
            xs.append(acc / total)
            ys.append(s)
        acc += w
        xs.append(acc / total)
        ys.append(e)
        prev_end = e
    xs[-1] = 1.0

    def at(f: float) -> float:
        f = min(1.0, max(0.0, f))
        lo, hi = 0, len(xs) - 1
        while lo < hi - 1:
            mid = (lo + hi) // 2
            if xs[mid] <= f:
                lo = mid
            else:
                hi = mid
        x0, x1, y0, y1 = xs[lo], xs[hi], ys[lo], ys[hi]
        return y0 if x1 <= x0 else y0 + (y1 - y0) * (f - x0) / (x1 - x0)

    return at


def align_words(original: str, tokens: Sequence[Word], duration: float,
                weigh: Optional[Callable[[str], int]] = None) -> list[Word]:
    """Give each whitespace-separated word of `original` a start/end using the engine's token timings."""
    words = original.split()
    if not words:
        return []
    weigh = weigh or (lambda w: len(w))
    weights = [max(1, weigh(w)) for w in words]
    total = float(sum(weights))
    at = _timeline(tokens, duration)
    out: list[Word] = []
    acc = 0.0
    for w, wt in zip(words, weights):
        a, b = acc / total, (acc + wt) / total
        acc += wt
        out.append((w, round(at(a), 3), round(at(b), 3)))
    return out


# --------------------------------------------------------------------------- cue building
@dataclass
class Cue:
    start: float
    end: float
    lines: list[str]

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


_SENT_END = re.compile(r"[.!?…]+[\"'”’)\]]*$")
def _is_sentence_end(word: str) -> bool:
    """A word ends a sentence if it ends in . ! ? … and is not an abbreviation such as Dr. or U.S."""
    if not _SENT_END.search(word):
        return False
    core = word.rstrip("\"'”’)]")
    if core.endswith(".") and not core.endswith(".."):
        bare = core[:-1].lower()
        if bare in _NEVER_SPLIT or re.fullmatch(r"(?:[a-z]\.)+[a-z]", bare) or re.fullmatch(r"[a-z]", bare) or re.fullmatch(r"\d{1,2}", bare):
            return False
    return True


_CLAUSE_END = re.compile(r"[,;:—–-][\"'”’)\]]*$")

STYLES = {
    # name: (max_chars per line, max_lines, max_words per cue or None, max_seconds)
    "standard": (42, 2, None, 6.5),
    "short": (18, 1, 3, 2.2),
    "sentence": (84, 2, None, 11.0),
}


def _wrap(words: list[str], max_chars: int, max_lines: int) -> list[str]:
    text = " ".join(words)
    if max_lines <= 1 or len(text) <= max_chars:
        return [text]
    # balanced two-line split at the space closest to the middle
    mid = len(text) / 2
    best, best_d = None, 1e9
    for m in re.finditer(r" ", text):
        d = abs(m.start() - mid)
        if d < best_d:
            best, best_d = m.start(), d
    if best is None:
        return [text]
    return [text[:best], text[best + 1:]]


def build_cues(words: Sequence[Word], style: str = "standard", max_chars: Optional[int] = None,
               max_lines: Optional[int] = None, min_seconds: float = 0.7, hold: float = 0.12) -> list[Cue]:
    mc, ml, mw, ms = STYLES.get(style, STYLES["standard"])
    if max_chars:
        mc = int(max_chars) if style != "short" else max(8, int(max_chars) // 2)
        if style == "sentence":
            mc = int(max_chars) * 2
    if max_lines:
        ml = int(max_lines) if style != "short" else 1
    budget = mc * ml
    cues: list[Cue] = []
    cur: list[Word] = []

    def flush() -> None:
        nonlocal cur
        if not cur:
            return
        cues.append(Cue(cur[0][1], cur[-1][2], _wrap([w[0] for w in cur], mc, ml)))
        cur = []

    for i, w in enumerate(words):
        text = w[0]
        projected = len(" ".join([x[0] for x in cur] + [text]))
        too_long = projected > budget
        too_many = mw is not None and len(cur) >= mw
        too_slow = cur and (w[2] - cur[0][1]) > ms
        if cur and (too_long or too_many or too_slow):
            flush()
        cur.append(w)
        if _is_sentence_end(text) and style != "short":
            flush()
        elif _CLAUSE_END.search(text) and style == "standard" and len(" ".join(x[0] for x in cur)) >= budget * 0.6:
            flush()
        elif style == "short" and (_is_sentence_end(text) or _CLAUSE_END.search(text)):
            flush()
    flush()

    # timing polish: minimum length, short hold after speech, never overlap the next cue
    for i, c in enumerate(cues):
        nxt = cues[i + 1].start if i + 1 < len(cues) else None
        end = max(c.end + hold, c.start + min_seconds)
        if nxt is not None:
            end = min(end, max(nxt - 0.02, c.end))      # never overlap the next cue, never cut speech
        c.start, c.end = round(c.start, 3), round(max(end, c.start + 0.05), 3)
    return cues


# --------------------------------------------------------------------------- writers
def _ts(sec: float, comma: bool) -> str:
    ms = int(round(max(0.0, sec) * 1000))
    h, ms = divmod(ms, 3600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}{',' if comma else '.'}{ms:03d}"


def to_srt(cues: Sequence[Cue]) -> str:
    return "\n".join(f"{i}\n{_ts(c.start, True)} --> {_ts(c.end, True)}\n{c.text}\n" for i, c in enumerate(cues, 1))


def to_vtt(cues: Sequence[Cue]) -> str:
    body = "\n".join(f"{_ts(c.start, False)} --> {_ts(c.end, False)}\n{c.text}\n" for c in cues)
    return "WEBVTT\n\n" + body


def to_words_json(words: Sequence[Word]) -> str:
    return json.dumps([{"w": w, "s": s, "e": e} for w, s, e in words], ensure_ascii=False)


def to_txt(cues: Sequence[Cue]) -> str:
    return "\n".join(" ".join(c.lines) for c in cues) + "\n"


CAPTION_FORMATS = {
    "srt": ("captions.srt", lambda cues, words: to_srt(cues)),
    "vtt": ("captions.vtt", lambda cues, words: to_vtt(cues)),
    "json": ("words.json", lambda cues, words: to_words_json(words)),
    "txt": ("transcript.txt", lambda cues, words: to_txt(cues)),
}


# --------------------------------------------------------------------------- reading
_TIME = re.compile(r"(?:(\d{1,2}):)?(\d{1,2}):(\d{2})[.,](\d{1,3})")
_ARROW = re.compile(r"^\s*((?:\d{1,2}:)?\d{1,2}:\d{2}[.,]\d{1,3})\s*-->\s*((?:\d{1,2}:)?\d{1,2}:\d{2}[.,]\d{1,3})")


def _secs(t: str) -> float:
    m = _TIME.fullmatch(t.strip())
    if not m:
        return 0.0
    h, mi, se, ms = m.groups()
    return int(h or 0) * 3600 + int(mi) * 60 + int(se) + int(ms.ljust(3, "0")[:3]) / 1000.0


def parse_srt(text: str) -> list[dict]:
    """Read SRT or WebVTT into [{"start", "end", "text"}]. Tags like <i> are removed; line breaks are kept."""
    text = text.replace("\ufeff", "").replace("\r\n", "\n").replace("\r", "\n")
    cues: list[dict] = []
    cur: Optional[dict] = None
    for line in text.split("\n"):
        m = _ARROW.match(line)
        if m:
            if cur and cur["text"].strip():
                cues.append(cur)
            cur = {"start": _secs(m.group(1)), "end": _secs(m.group(2)), "text": ""}
            continue
        if cur is None:
            continue
        if not line.strip():
            if cur["text"].strip():
                cues.append(cur)
            cur = None
            continue
        if re.fullmatch(r"\d+", line.strip()) and not cur["text"]:
            continue
        clean = re.sub(r"</?[a-zA-Z][^>]*>", "", line).strip()
        cur["text"] = (cur["text"] + "\n" + clean) if cur["text"] else clean
    if cur and cur["text"].strip():
        cues.append(cur)
    for c in cues:
        c["end"] = max(c["end"], c["start"] + 0.05)
    return cues
