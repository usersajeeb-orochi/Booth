"""Script parsing, sentence splitting and text normalisation.

Everything in this module is pure Python (no model, no audio), so it is fast and fully unit-tested.

Script directives (written inside square brackets, anywhere in the script):
    [pause 1.5s]      silence (also: 800ms, 2)
    [voice Adam]      switch voice from here on ([voice default] to go back)
    [speed 0.9]       change speaking speed from here on ([speed default] to reset)
    [whispers] [excited] [sad] ...   delivery style, until [normal], another style, or the end of the paragraph
    [laughs] [sighs] [gasps] ...     a short reaction sound between sentences (see reactions.py)
Everything after // (at the start of a line or after a space) and <!-- html comments --> is ignored.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Callable, Iterable, Optional

from . import reactions

# --------------------------------------------------------------------------- cleaning
_INVISIBLE = dict.fromkeys(map(ord, "​‌‍⁠﻿­"), None)
_KEEP_SYMBOLS = set("°")


def clean(text: str) -> str:
    """Normalise unicode, drop control characters and emoji, unify newlines."""
    text = unicodedata.normalize("NFC", text or "")
    text = text.translate(_INVISIBLE).replace("\r\n", "\n").replace("\r", "\n").replace("\t", " ")
    out = []
    for ch in text:
        cat = unicodedata.category(ch)
        if ch == "\n":
            out.append(ch)
        elif cat[0] == "C":
            continue                      # control / format / unassigned
        elif cat in ("So", "Sk") and ch not in _KEEP_SYMBOLS:
            continue                      # emoji and pictographs are never spoken
        else:
            out.append(ch)
    return "".join(out)


def is_unsupported_letter(ch: str) -> bool:
    """True for letters outside the Latin script (the bundled voices are English only)."""
    if not ch.isalpha():
        return False
    o = ord(ch)
    return not (o <= 0x24F or 0x1E00 <= o <= 0x1EFF)


def strip_unsupported(text: str) -> tuple[str, int]:
    """Replace non-Latin letters with spaces. Returns (text, how many were replaced)."""
    n = 0
    out = []
    for ch in text:
        if is_unsupported_letter(ch):
            n += 1
            out.append(" ")
        else:
            out.append(ch)
    return re.sub(r"[ ]{2,}", " ", "".join(out)), n


# --------------------------------------------------------------------------- script model
@dataclass
class Segment:
    kind: str                       # "speech" | "pause" | "event" (a reaction sound such as a sigh)
    text: str = ""                  # the sentence exactly as the author wrote it
    voice: Optional[str] = None     # raw voice name from a [voice ...] directive (None = default voice)
    speed: Optional[float] = None   # from a [speed ...] directive (None = default)
    pause: float = 0.0              # seconds of silence after this segment
    para_end: bool = False
    line: int = 1
    explicit: bool = False          # pause came from [pause ...] (never scaled by the pacing setting)
    cont: bool = False              # sentence was cut in pieces; this is not the last piece
    index: int = 0
    style: Optional[str] = None     # reaction style in force (whisper, excited, ...), see reactions.py


_DIRECTIVE = re.compile(r"\[\s*(?:(pause|voice|speed)\b\s*[:=]?\s*([^\]\n]*?)|(" + reactions.TAG_BODY + r"))\s*\]", re.I)
_LINE_COMMENT = re.compile(r"(?m)(?:^|(?<=[ \t]))//.*$")      # "// note" at line start or after a space (not in https://)
_HTML_COMMENT = re.compile(r"<!--.*?-->", re.S)


def _blank(m: "re.Match[str]") -> str:
    return "\n" * m.group(0).count("\n")


def strip_comments(text: str) -> str:
    return _LINE_COMMENT.sub(_blank, _HTML_COMMENT.sub(_blank, text))


def parse_duration(arg: str, default: float = 1.0) -> float:
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(ms|msec|s|sec|secs|seconds?)?\s*", arg or "")
    if not m:
        return default
    v = float(m.group(1))
    if (m.group(2) or "").startswith("ms"):
        v /= 1000.0
    return max(0.05, min(30.0, v))


# --------------------------------------------------------------------------- sentence splitting
_NEVER_SPLIT = {"mr", "mrs", "ms", "dr", "prof", "sr", "jr", "st", "vs", "no", "approx", "est", "fig", "dept",
                "gen", "gov", "sen", "rep", "rev", "hon", "capt", "col", "lt", "sgt", "mt", "ft", "mx", "cf",
                "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec"}
_SPLIT_IF_CAPITAL = {"etc", "inc", "ltd", "co", "corp", "al"}
_BOUNDARY = re.compile(r"""([.!?…]+["'”’)\]]*)\s+""")
_CLOSERS = "\"'”’)]"


def _is_abbreviation(chunk: str, rest: str) -> bool:
    """Is the period that ends `chunk` an abbreviation dot rather than a sentence end?"""
    token = chunk.split()[-1] if chunk.split() else chunk
    token = token.rstrip(_CLOSERS)
    if not token.endswith(".") or token.endswith(".."):
        return False
    next_upper = bool(re.match(r"[\"“'(\[]*[A-Z]", rest))
    if re.fullmatch(r"(?:[A-Za-z]\.){2,}", token):          # U.S.  e.g.  i.e.  a.m.
        if token.lower() in ("a.m.", "p.m."):
            return not next_upper
        return True
    if re.fullmatch(r"[A-Z]\.", token):                      # initials: J. K. Rowling
        return True
    if re.fullmatch(r"\d{1,2}\.", chunk.strip()):            # list marker "1."
        return True
    core = token[:-1].lower()
    if core in _NEVER_SPLIT:
        return True
    if core in _SPLIT_IF_CAPITAL:
        return not next_upper
    return False


def split_sentences(paragraph: str, limit: int = 280) -> list[tuple[str, bool]]:
    """Split a paragraph into sentences. Returns [(sentence, continues)].

    `continues` is True for a piece of an over-long sentence that was cut (so it gets a short pause).
    Abbreviations (Dr. Mr. U.S. e.g. ...), initials, decimals and list markers do not end a sentence.
    """
    paragraph = re.sub(r"\s+", " ", paragraph).strip()
    if not paragraph:
        return []
    sentences: list[str] = []
    start = 0
    for m in _BOUNDARY.finditer(paragraph):
        chunk = paragraph[start:m.end(1)]
        if _is_abbreviation(chunk, paragraph[m.end():]):
            continue
        sentences.append(chunk.strip())
        start = m.end()
    tail = paragraph[start:].strip()
    if tail:
        sentences.append(tail)
    out: list[tuple[str, bool]] = []
    for s in sentences:
        pieces = cut_long(s, limit)
        for i, p in enumerate(pieces):
            out.append((p, i < len(pieces) - 1))
    return out


def cut_long(s: str, limit: int) -> list[str]:
    """Cut an over-long sentence at a comma / semicolon / space. Always makes progress (no infinite loops),
    even for a very long run of text with no spaces at all."""
    pieces: list[str] = []
    s = s.strip()
    while len(s) > limit:
        window = s[:limit]
        cut = max(window.rfind(", "), window.rfind("; "), window.rfind(": "), window.rfind(" - "))
        if cut >= int(limit * 0.3):
            cut += 1                                   # keep the punctuation mark with the left piece
        else:
            sp = window.rfind(" ")
            cut = sp if sp > 0 else limit              # no space anywhere: hard cut
        cut = max(1, cut)
        piece, s = s[:cut].strip(), s[cut:].strip()
        if piece:
            pieces.append(piece)
    if s:
        pieces.append(s)
    return pieces or [""]


def natural_pause(sentence: str, para_end: bool, cont: bool) -> float:
    if cont:
        return 0.16
    if para_end:
        return 0.85
    s = sentence.rstrip(" " + _CLOSERS)
    if s.endswith("...") or s.endswith("…"):
        p = 0.65
    elif s.endswith("?"):
        p = 0.42
    elif s.endswith("!"):
        p = 0.36
    elif s.endswith(":"):
        p = 0.40
    elif s.endswith(";"):
        p = 0.30
    else:
        p = 0.32
    if len(s.split()) <= 4:
        p += 0.15
    return p


def parse_script(text: str, limit: int = 280) -> list[Segment]:
    """Turn a raw script into an ordered list of speech and pause segments."""
    text = strip_comments(clean(text))
    segs: list[Segment] = []
    voice: Optional[str] = None
    speed: Optional[float] = None
    style: Optional[str] = None
    line_starts = [0] + [m.end() for m in re.finditer(r"\n", text)]

    def line_of(pos: int) -> int:
        lo, hi = 0, len(line_starts)
        while lo < hi - 1:
            mid = (lo + hi) // 2
            if line_starts[mid] <= pos:
                lo = mid
            else:
                hi = mid
        return lo + 1

    def add_run(run: str, offset: int) -> None:
        nonlocal style
        if not run.strip():
            if re.search(r"\n[ \t]*\n", run):
                style = None                       # a blank line ends a delivery style
                if segs and segs[-1].kind == "speech":
                    segs[-1].para_end = True
                    segs[-1].pause = natural_pause(segs[-1].text, True, False)
            return
        if re.match(r"\s*\n[ \t]*\n", run):
            style = None
            if segs and segs[-1].kind == "speech":
                segs[-1].para_end = True
                segs[-1].pause = natural_pause(segs[-1].text, True, False)
        ends_with_break = bool(re.search(r"\n[ \t]*\n\s*$", run))
        paragraphs = [p for p in re.split(r"\n[ \t]*\n", run) if p.strip()]
        for pi, para in enumerate(paragraphs):
            sents = split_sentences(para, limit)
            para_is_last_in_run = pi == len(paragraphs) - 1
            for si, (s, cont) in enumerate(sents):
                last = si == len(sents) - 1
                para_end = last and (not para_is_last_in_run or ends_with_break)
                pos = offset + max(0, run.find(s[:20]))
                segs.append(Segment("speech", s, voice, speed, natural_pause(s, para_end, cont),
                                    para_end, line_of(pos), False, cont, style=style))
                if para_end and last:
                    style = None

    pos = 0
    for m in _DIRECTIVE.finditer(text):
        add_run(text[pos:m.start()], pos)
        if m.group(3) is not None:
            hit = reactions.lookup(m.group(3))
            if hit and hit[0] == "style":
                style = hit[1]
            elif hit and hit[0] == "normal":
                style = None
            elif hit:
                if segs and segs[-1].kind == "speech" and segs[-1].pause == 0.0:
                    segs[-1].pause = 0.12
                segs.append(Segment("event", hit[1], voice, speed, 0.12, line=line_of(m.start()), style=style))
            pos = m.end()
            continue
        kind, arg = m.group(1).lower(), m.group(2).strip()
        if kind == "pause":
            if segs and segs[-1].kind == "speech":
                segs[-1].pause = 0.0          # the explicit pause replaces the natural one
            segs.append(Segment("pause", pause=parse_duration(arg), explicit=True, line=line_of(m.start())))
        elif kind == "voice":
            voice = None if arg.lower() in ("", "default") else arg
        elif kind == "speed":
            try:
                speed = None if arg.lower() in ("", "default") else max(0.5, min(2.0, float(arg)))
            except ValueError:
                speed = None
        pos = m.end()
    add_run(text[pos:], pos)
    for i, s in enumerate(segs):
        s.index = i
    return segs


# --------------------------------------------------------------------------- numbers -> words
_DIGITS = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"]


def int_words(n: int) -> str:
    if n < 0:
        return "minus " + int_words(-n)
    if n >= 10 ** 15:
        return " ".join(_DIGITS[int(d)] for d in str(n))
    from num2words import num2words
    return num2words(n).replace(",", "").replace(" and ", " ")


def digits_words(s: str) -> str:
    return " ".join(_DIGITS[int(d)] for d in s if d.isdigit())


def card(s: str) -> str:
    """Cardinal reading of a numeric string such as '1,234.56'."""
    neg = s.startswith("-")
    s = s.lstrip("-").replace(",", "")
    ip, _, fp = s.partition(".")
    if not ip:
        ip = "0"
    out = int_words(int(ip)) if (len(ip) < 2 or not ip.startswith("0")) else digits_words(ip)
    if fp:
        out += " point " + digits_words(fp)
    return ("minus " + out) if neg else out


def ordinal(n: int) -> str:
    from num2words import num2words
    return num2words(n, to="ordinal").replace(",", "").replace(" and ", " ")


def year_words(y: int) -> str:
    if 2000 <= y <= 2009:
        return "two thousand" + ("" if y == 2000 else " " + int_words(y - 2000))
    hi, lo = divmod(y, 100)
    if lo == 0:
        return int_words(hi) + " hundred"
    if lo < 10:
        return int_words(hi) + " oh " + int_words(lo)
    return int_words(hi) + " " + int_words(lo)


def decade_words(y: int) -> str:
    lo = y % 100
    if lo == 0:
        return "two thousands" if y == 2000 else int_words(y // 100) + " hundreds"
    w = int_words(lo)
    plural = w[:-1] + "ies" if w.endswith("y") else w + "s"
    return int_words(y // 100) + " " + plural


# --------------------------------------------------------------------------- normaliser tables
_MONTHS = {"jan": "January", "feb": "February", "mar": "March", "apr": "April", "may": "May", "jun": "June",
           "jul": "July", "aug": "August", "sep": "September", "sept": "September", "oct": "October",
           "nov": "November", "dec": "December"}
_MONTH_RE = (r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|"
             r"Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)")

_CURRENCY = {"$": ("dollar", "dollars", "cent", "cents"), "£": ("pound", "pounds", "penny", "pence"),
             "€": ("euro", "euros", "cent", "cents"), "¥": ("yen", "yen", None, None),
             "₹": ("rupee", "rupees", "paisa", "paise"), "৳": ("taka", "taka", "paisa", "paisa"),
             "tk": ("taka", "taka", "paisa", "paisa"), "bdt": ("taka", "taka", "paisa", "paisa"),
             "usd": ("dollar", "dollars", "cent", "cents"), "eur": ("euro", "euros", "cent", "cents"),
             "gbp": ("pound", "pounds", "penny", "pence")}
_SCALE_ABBR = {"k": "thousand", "m": "million", "b": "billion", "t": "trillion", "bn": "billion", "cr": "crore"}

_UNITS = {"km/h": ("kilometer per hour", "kilometers per hour"), "kph": ("kilometer per hour", "kilometers per hour"),
          "mph": ("mile per hour", "miles per hour"), "km": ("kilometer", "kilometers"),
          "cm": ("centimeter", "centimeters"), "mm": ("millimeter", "millimeters"),
          "kg": ("kilogram", "kilograms"), "mg": ("milligram", "milligrams"), "lbs": ("pound", "pounds"),
          "lb": ("pound", "pounds"), "oz": ("ounce", "ounces"), "GB": ("gigabyte", "gigabytes"),
          "MB": ("megabyte", "megabytes"), "KB": ("kilobyte", "kilobytes"), "TB": ("terabyte", "terabytes"),
          "GHz": ("gigahertz", "gigahertz"), "MHz": ("megahertz", "megahertz"), "kHz": ("kilohertz", "kilohertz"),
          "Hz": ("hertz", "hertz"), "kW": ("kilowatt", "kilowatts"), "MW": ("megawatt", "megawatts"),
          "ms": ("millisecond", "milliseconds"), "°C": ("degree Celsius", "degrees Celsius"),
          "°F": ("degree Fahrenheit", "degrees Fahrenheit"), "°": ("degree", "degrees")}
_UNIT_RE = "|".join(re.escape(u) for u in sorted(_UNITS, key=len, reverse=True))

_FRACTIONS = {"1/2": "one half", "1/3": "one third", "2/3": "two thirds", "1/4": "one quarter",
              "3/4": "three quarters", "1/8": "one eighth", "24/7": "twenty four seven"}

_YEAR_PREV = {"in", "since", "by", "from", "until", "till", "during", "before", "after", "circa", "of", "year",
              "fy", "early", "late", "mid", "through", "between"}
_YEAR_NEXT = {"was", "is", "saw", "marked", "will", "has", "had", "brought", "began", "started", "ended", "became"}

# Built-in abbreviation rules (applied after the user's pronunciation list, per sentence).
_ABBREV_RULES: list[tuple["re.Pattern[str]", str]] = [
    (re.compile(r"\bMr\.?(?=\s+[A-Z])"), "Mister"),
    (re.compile(r"\bMrs\.?(?=\s+[A-Z])"), "Missus"),
    (re.compile(r"\bMs\.?(?=\s+[A-Z])"), "Miz"),
    (re.compile(r"\bDr\.?(?=\s+[A-Z])"), "Doctor"),
    (re.compile(r"\bProf\.?(?=\s+[A-Z])"), "Professor"),
    (re.compile(r"\bSt\.(?=\s+[A-Z])"), "Saint"),
    (re.compile(r"\bvs\.?(?=\s)", re.I), "versus"),
    (re.compile(r"\betc\.(?=\s*$|\s+[A-Z])"), "et cetera."),
    (re.compile(r"\betc\.?"), "et cetera"),
    (re.compile(r"\be\.g\.,?", re.I), "for example,"),
    (re.compile(r"\bi\.e\.,?", re.I), "that is,"),
    (re.compile(r"\bapprox\.?(?=\s)", re.I), "approximately"),
    (re.compile(r"\bNo\.\s?(?=\d)"), "number "),
    (re.compile(r"\bLtd\.?"), "Limited"),
]

DEFAULT_PRONUNCIATIONS = [
    {"from": "AI", "to": "A.I."}, {"from": "CEO", "to": "C.E.O."}, {"from": "CFO", "to": "C.F.O."},
    {"from": "CTO", "to": "C.T.O."}, {"from": "UK", "to": "U.K."}, {"from": "US", "to": "U.S."},
    {"from": "USA", "to": "U.S.A."}, {"from": "UAE", "to": "U.A.E."}, {"from": "UN", "to": "U.N."},
    {"from": "EU", "to": "E.U."}, {"from": "FBI", "to": "F.B.I."}, {"from": "CIA", "to": "C.I.A."},
    {"from": "GDP", "to": "G.D.P."}, {"from": "SMS", "to": "S.M.S."}, {"from": "PDF", "to": "P.D.F."},
    {"from": "URL", "to": "U.R.L."}, {"from": "API", "to": "A.P.I."}, {"from": "GPU", "to": "G.P.U."},
    {"from": "CPU", "to": "C.P.U."}, {"from": "USB", "to": "U.S.B."}, {"from": "TV", "to": "T.V."},
    {"from": "PC", "to": "P.C."}, {"from": "FAQ", "to": "F.A.Q."}, {"from": "SEO", "to": "S.E.O."},
    {"from": "VPN", "to": "V.P.N."}, {"from": "ATM", "to": "A.T.M."}, {"from": "DNA", "to": "D.N.A."},
    {"from": "ChatGPT", "to": "Chat G.P.T."}, {"from": "CapCut", "to": "Cap Cut"},
]


# --------------------------------------------------------------------------- normaliser
class Normalizer:
    """Spells out what speech models routinely misread: numbers, money, dates, times, units, URLs, symbols.

    `entries` is the user's pronunciation list: [{"from": ..., "to": ..., "ci": bool, "on": bool}].
    """

    def __init__(self, entries: Optional[Iterable[dict]] = None):
        rules = []
        for e in entries or []:
            src, dst = (e.get("from") or "").strip(), e.get("to")
            if not src or dst is None or e.get("on") is False:
                continue
            flags = re.I if e.get("ci") else 0
            rules.append((len(src), re.compile(r"(?<![\w-])" + re.escape(src) + r"(?![\w-])", flags), str(dst)))
        rules.sort(key=lambda r: -r[0])
        self._rules = [(rx, dst) for _, rx, dst in rules]

    # -- individual passes ------------------------------------------------------------------
    def _user(self, t: str) -> str:
        for rx, dst in self._rules:
            t = rx.sub(lambda m, d=dst: d, t)
        return t

    @staticmethod
    def _urls(t: str) -> str:
        def speak_host(s: str) -> str:
            s = re.sub(r"^https?://", "", s, flags=re.I)
            s = re.sub(r"^www\.", "", s, flags=re.I)
            s = s.split("?")[0].split("#")[0].rstrip("/")
            return (s.replace(".", " dot ").replace("/", " slash ").replace("-", " dash ")
                    .replace("_", " underscore "))

        def url(m: "re.Match[str]") -> str:
            raw = m.group(0)
            trail = ""
            while raw and raw[-1] in ".,;:!?)\"'":
                trail = raw[-1] + trail
                raw = raw[:-1]
            return speak_host(raw) + trail

        t = re.sub(r"(?:https?://|www\.)[^\s]+", url, t, flags=re.I)
        t = re.sub(r"\b([\w.+-]+)@([\w-]+(?:\.[\w-]+)+)\b",
                   lambda m: f"{m.group(1).replace('.', ' dot ').replace('_', ' underscore ')} at "
                             f"{m.group(2).replace('.', ' dot ')}", t)
        t = re.sub(r"\b([A-Za-z0-9-]{2,})\.(com|org|net|io|co|bd|edu|gov|info|tv|me|app|dev)\b",
                   lambda m: f"{m.group(1)} dot {m.group(2)}", t)
        return t

    @staticmethod
    def _dates(t: str) -> str:
        def md(m: "re.Match[str]") -> str:
            month = _MONTHS[m.group("m")[:4].lower() if m.group("m").lower().startswith("sept") else m.group("m")[:3].lower()]
            day = int(m.group("d"))
            if not 1 <= day <= 31:
                return m.group(0)
            out = f"{month} {ordinal(day)}"
            if m.group("y"):
                out += ", " + year_words(int(m.group("y")))
            return out

        def dm(m: "re.Match[str]") -> str:
            month = _MONTHS[m.group("m")[:4].lower() if m.group("m").lower().startswith("sept") else m.group("m")[:3].lower()]
            day = int(m.group("d"))
            if not 1 <= day <= 31:
                return m.group(0)
            out = f"{ordinal(day)} of {month}"
            if m.group("y"):
                out += ", " + year_words(int(m.group("y")))
            return out

        t = re.sub(rf"\b(?P<m>{_MONTH_RE})\.?\s(?P<d>\d{{1,2}})(?:st|nd|rd|th)?\b(?:,?\s(?P<y>(?:1[5-9]|20)\d\d)\b)?",
                   md, t)
        t = re.sub(rf"\b(?P<d>\d{{1,2}})(?:st|nd|rd|th)?\s(?:of\s)?(?P<m>{_MONTH_RE})\b\.?(?:,?\s(?P<y>(?:1[5-9]|20)\d\d)\b)?",
                   dm, t)
        t = re.sub(rf"\b(?P<m>{_MONTH_RE})\.?,?\s(?P<y>(?:1[5-9]|20)\d\d)\b",
                   lambda m: f"{_MONTHS[m.group('m')[:4].lower() if m.group('m').lower().startswith('sept') else m.group('m')[:3].lower()]} "
                             f"{year_words(int(m.group('y')))}", t)
        return t

    @staticmethod
    def _times(t: str) -> str:
        def sub(m: "re.Match[str]") -> str:
            h, mi, ap = int(m.group(1)), int(m.group(2)), m.group(3)
            if h > 23 or mi > 59:
                return m.group(0)
            minute = "" if mi == 0 else (f"oh {int_words(mi)}" if mi < 10 else int_words(mi))
            if ap:
                h12 = h % 12 or 12
                suffix = "P.M." if ap.lower() == "p" else "A.M."
                return " ".join(x for x in (int_words(h12), minute, suffix) if x)
            if mi == 0:
                return f"{int_words(h)} o'clock" if h <= 12 else f"{int_words(h)} hundred"
            return f"{int_words(h)} {minute}"

        return re.sub(r"(?<![\w:.])(\d{1,2}):(\d{2})(?!\d|:)\s?(?:([AaPp])\.?[Mm]\.?(?![A-Za-z]))?", sub, t)

    @staticmethod
    def _money(t: str) -> str:
        cur = r"(?P<cur>[$£€¥₹৳]|Tk\.?|BDT|USD|EUR|GBP)"
        num = r"(?P<num>\d[\d,]*(?:\.\d+)?)"
        scale = (r"(?:(?P<abbr>bn|cr|[kKmMbBtT])(?![A-Za-z])|\s(?P<word>thousand|million|billion|trillion|lakh|crore)\b)?")

        def amount(c: str, n: str, abbr: Optional[str], word: Optional[str]) -> str:
            one, many, sub1, subn = _CURRENCY[c.lower().rstrip(".") if c[0].isalpha() else c]
            scale_w = _SCALE_ABBR.get((abbr or "").lower()) if abbr else word
            n = n.replace(",", "")
            if scale_w:
                return f"{card(n)} {scale_w} {many}"
            if "." in n:
                ip, fp = n.split(".")
                if len(fp) <= 2 and sub1:
                    fp = fp.ljust(2, "0")
                    out = f"{card(ip or '0')} {one if int(ip or 0) == 1 else many}"
                    if int(fp):
                        out += f" and {card(fp.lstrip('0') or '0')} {sub1 if int(fp) == 1 else subn}"
                    return out
                return f"{card(n)} {many}"
            return f"{card(n)} {one if int(n) == 1 else many}"

        t = re.sub(rf"(?<![\w]){cur}\s?{num}{scale}",
                   lambda m: amount(m.group("cur"), m.group("num"), m.group("abbr"), m.group("word")), t)
        t = re.sub(rf"(?<![\w.]){num}\s?(?P<cur>BDT|USD|EUR|GBP)\b",
                   lambda m: amount(m.group("cur"), m.group("num"), None, None), t)
        return t

    @staticmethod
    def _units(t: str) -> str:
        def sub(m: "re.Match[str]") -> str:
            one, many = _UNITS[m.group("u")]
            n = m.group("n")
            return f"{card(n)} {one if n == '1' else many}"

        return re.sub(rf"(?<![\w.])(?P<n>\d[\d,]*(?:\.\d+)?)\s?(?P<u>{_UNIT_RE})(?![\w/])", sub, t)

    @staticmethod
    def _numbers(t: str) -> str:
        t = re.sub(r"(?<![\w.])(-?\d[\d,]*(?:\.\d+)?)\s?%", lambda m: card(m.group(1)) + " percent", t)
        t = re.sub(r"\b(1[5-9]\d0|20\d0)s\b", lambda m: decade_words(int(m.group(1))), t)
        t = re.sub(r"['’](\d0)s\b", lambda m: decade_words(1900 + int(m.group(1))).split(" ", 1)[1], t)
        t = re.sub(r"\b(\d+)(?:st|nd|rd|th)\b", lambda m: ordinal(int(m.group(1))), t)
        t = re.sub(r"(?<![\w/.])(\d+)\s?/\s?(\d+)(?![\w/])",
                   lambda m: _FRACTIONS.get(f"{m.group(1)}/{m.group(2)}", f"{m.group(1)} slash {m.group(2)}"), t)

        def rng(m: "re.Match[str]") -> str:
            a, b = m.group(1), m.group(2)
            ya = 1500 <= int(a) <= 2099 and len(a) == 4
            yb = 1500 <= int(b) <= 2099 and len(b) == 4
            if ya and yb:
                return f"{year_words(int(a))} to {year_words(int(b))}"
            if len(a) <= 3 and len(b) <= 3 and "," not in a + b:
                return f"{card(a)} to {card(b)}"
            return m.group(0)

        t = re.sub(r"(?<![\w.,-])(\d{1,4})\s?[–-]\s?(\d{1,4})(?![\w.,-])", rng, t)

        def num(m: "re.Match[str]") -> str:
            neg, ip, fp = m.group(1), m.group(2), m.group(3)
            raw_ip = ip.replace(",", "")
            whole = m.group(0)
            if not fp and "," not in ip:
                if len(raw_ip) >= 9 or (raw_ip.startswith("0") and len(raw_ip) > 1):
                    return ("minus " if neg else "") + digits_words(raw_ip)
                if len(raw_ip) == 4 and 1500 <= int(raw_ip) <= 2099 and _year_context(m):
                    return year_words(int(raw_ip))
            return card(whole)

        def _year_context(m: "re.Match[str]") -> bool:
            before = m.string[:m.start()].rstrip()
            prev = re.search(r"([A-Za-z]+)\.?$", before)
            if prev and prev.group(1).lower() in _YEAR_PREV:
                return True
            after = m.string[m.end():].lstrip()
            nxt = re.match(r"([A-Za-z]+)", after)
            if nxt and nxt.group(1).lower() in _YEAR_NEXT and (not before or before[-1] in ".!?"):
                return True
            return False

        t = re.sub(r"(?<![\w.])(-?)(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?(?![\w])",
                   lambda m: num(m) if not m.group(1) else "minus " + num(m).replace("minus ", ""), t)
        return t

    @staticmethod
    def _symbols(t: str) -> str:
        t = t.replace("&", " and ").replace("=", " equals ").replace("~", " about ")
        t = re.sub(r"(?<=\w)\s?\+(?=\s|\d|$)", " plus ", t)
        t = re.sub(r"#(\d+)", r"number \1", t)
        t = re.sub(r"#(\w+)", r"hashtag \1", t)
        t = re.sub(r"(?<=\s)@(\w+)", r"at \1", t)
        t = re.sub(r"\s<\s", " less than ", t)
        t = re.sub(r"\s>\s", " greater than ", t)
        t = re.sub(r"(?<=[A-Za-z])/(?=[A-Za-z])", " ", t)
        t = re.sub(r"[*_`|\\^{}\[\]<>]", " ", t)
        return t

    @staticmethod
    def _punctuation(t: str) -> str:
        t = (t.replace("—", ", ").replace("–", ", ").replace("…", "...").replace("“", '"').replace("”", '"')
             .replace("‘", "'").replace("’", "'"))
        t = re.sub(r"\s+-\s+", ", ", t)
        t = re.sub(r"(?<!\.)\.\.(?!\.)", ".", t)
        t = re.sub(r"\s+([,.;:!?])", r"\1", t)
        t = re.sub(r",\s*,", ",", t)
        t = re.sub(r"\s{2,}", " ", t)
        return t.strip()

    # -- public ----------------------------------------------------------------------------
    def apply(self, text: str) -> str:
        t = clean(text)
        t = self._user(t)
        t = re.sub(r"(?<![\w&])#(\d+)", r"number \1", t)
        for rx, dst in _ABBREV_RULES:
            t = rx.sub(dst, t)
        t = self._urls(t)
        t = self._dates(t)
        t = self._times(t)
        t = self._money(t)
        t = self._units(t)
        t = self._numbers(t)
        t = self._symbols(t)
        return self._punctuation(t)


def normalize(text: str, entries: Optional[Iterable[dict]] = None) -> str:
    return Normalizer(entries).apply(text)


# --------------------------------------------------------------------------- analysis (live "script check")
def analyze(text: str, resolve_voice: Optional[Callable[[str], bool]] = None, wpm: float = 150.0) -> dict:
    cleaned = clean(text)
    stripped, unsupported = strip_unsupported(strip_comments(cleaned))
    segs = parse_script(cleaned)
    speech = [s for s in segs if s.kind == "speech"]
    words = sum(len(s.text.split()) for s in speech)
    est = words / (wpm / 60.0) + sum(s.pause for s in segs) + 1.0 * sum(1 for s in segs if s.kind == "event")
    warnings: list[dict] = []
    if unsupported:
        warnings.append({"level": "warn", "line": None,
                         "message": f"{unsupported} characters are not in the Latin alphabet (for example Bangla or "
                                    "Arabic). The built-in voices speak English only, so these will be skipped."})
    seen_unknown = set()
    if resolve_voice:
        for s in segs:
            if s.kind == "speech" and s.voice and s.voice.lower() not in seen_unknown and not resolve_voice(s.voice):
                seen_unknown.add(s.voice.lower())
                warnings.append({"level": "error", "line": s.line,
                                 "message": f"Unknown voice “{s.voice}” in a [voice ...] directive."})
    for s in speech:
        n = len(s.text.split())
        if n > 45 and not s.cont:
            warnings.append({"level": "info", "line": s.line,
                             "message": f"A sentence with {n} words. Shorter sentences sound more natural."})
            break
    known = {m.group(1).lower() for m in reactions.LOOKS_LIKE_TAG.finditer(strip_comments(cleaned))}
    unknown = sorted(k for k in known if k.split()[0] not in ("pause", "voice", "speed") and reactions.lookup(k) is None)
    if unknown:
        warnings.append({"level": "warn", "line": None,
                         "message": "Not a known reaction, so it will be read out loud: " +
                                    ", ".join(f"[{u}]" for u in unknown[:4]) + ". Open the Reaction menu to see the list."})
    cut = sum(1 for s in speech if s.cont)
    if cut:
        warnings.append({"level": "info", "line": None,
                         "message": f"{cut} very long sentence(s) will be split at commas."})
    if not speech:
        warnings.append({"level": "info", "line": None, "message": "Nothing to speak yet."})
    return {"words": words, "characters": len(text or ""), "sentences": len(speech),
            "seconds": round(est, 1), "unsupported": unsupported, "warnings": warnings,
            "segments": [{"i": s.index, "kind": s.kind, "text": s.text, "line": s.line, "pause": round(s.pause, 2),
                          "explicit": s.explicit, "voice": s.voice, "style": s.style,
                          "dur": round(len(s.text.split()) / (wpm / 60.0), 2) if s.kind == "speech" else 0.0}
                         for s in segs]}
