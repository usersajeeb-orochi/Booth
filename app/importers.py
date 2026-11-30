"""Turn files people already have (txt, md, docx, srt, vtt, html) into plain script text."""
from __future__ import annotations

import io
import re
import zipfile
from html.parser import HTMLParser
from xml.etree import ElementTree as ET

MAX_BYTES = 8 * 1024 * 1024
MAX_XML = 12 * 1024 * 1024
SUPPORTED = (".txt", ".md", ".markdown", ".docx", ".srt", ".vtt", ".html", ".htm")


class ImportError_(ValueError):
    pass


def _decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "utf-16", "cp1252", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeError:
            continue
    return data.decode("utf-8", "replace")


def from_markdown(text: str) -> str:
    text = re.sub(r"```.*?```", "", text, flags=re.S)
    text = re.sub(r"~~~.*?~~~", "", text, flags=re.S)
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)                  # images
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)              # links keep their text
    text = re.sub(r"(?m)^\s{0,3}#{1,6}\s*", "", text)                 # headings
    text = re.sub(r"(?m)^\s{0,3}>\s?", "", text)                      # quotes
    text = re.sub(r"(?m)^\s*([-*+]|\d+[.)])\s+", "", text)            # list markers
    text = re.sub(r"(\*\*|__)(.+?)\1", r"\2", text)
    text = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", r"\1", text)
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"(?m)^\s*([-*_]\s*){3,}$", "", text)               # rules
    text = re.sub(r"<[^>\n]+>", "", text)
    return text


def from_subtitles(text: str) -> str:
    out = []
    for block in re.split(r"\n\s*\n", text.replace("\r", "")):
        lines = [l for l in block.split("\n") if l.strip()]
        lines = [l for l in lines if "-->" not in l and not re.fullmatch(r"\d+", l.strip())
                 and not l.strip().upper().startswith(("WEBVTT", "NOTE", "STYLE"))]
        if lines:
            out.append(" ".join(re.sub(r"<[^>]+>", "", l).strip() for l in lines))
    return "\n\n".join(out)


class _Text(HTMLParser):
    BLOCK = {"p", "div", "br", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "section", "article", "blockquote"}

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head", "noscript"):
            self.skip += 1
        elif tag in self.BLOCK:
            self.parts.append("\n\n" if tag != "br" else "\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head", "noscript"):
            self.skip = max(0, self.skip - 1)
        elif tag in self.BLOCK:
            self.parts.append("\n\n")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def from_html(text: str) -> str:
    p = _Text()
    p.feed(text)
    return "".join(p.parts)


def from_docx(data: bytes) -> str:
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
        info = zf.getinfo("word/document.xml")
    except (zipfile.BadZipFile, KeyError):
        raise ImportError_("That does not look like a valid .docx file.") from None
    if info.file_size > MAX_XML:
        raise ImportError_("That document is too large to import.")
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    W = "{%s}" % ns["w"]
    try:
        root = ET.fromstring(zf.read(info))
    except ET.ParseError:
        raise ImportError_("Could not read the text inside that .docx file.") from None
    paras = []
    for p in root.iter(W + "p"):
        buf = []
        for el in p.iter():
            if el.tag == W + "t" and el.text:
                buf.append(el.text)
            elif el.tag == W + "tab":
                buf.append(" ")
            elif el.tag == W + "br":
                buf.append(" ")
        line = "".join(buf).strip()
        paras.append(line)
    return "\n\n".join(l for l in paras if l)


def to_text(filename: str, data: bytes) -> str:
    if len(data) > MAX_BYTES:
        raise ImportError_("That file is too large (limit 8 MB).")
    name = (filename or "").lower()
    ext = "." + name.rsplit(".", 1)[-1] if "." in name else ""
    if ext not in SUPPORTED:
        raise ImportError_("Supported files: " + ", ".join(SUPPORTED))
    if ext == ".docx":
        text = from_docx(data)
    else:
        raw = _decode(data)
        if ext in (".md", ".markdown"):
            text = from_markdown(raw)
        elif ext in (".srt", ".vtt"):
            text = from_subtitles(raw)
        elif ext in (".html", ".htm"):
            text = from_html(raw)
        else:
            text = raw
    text = re.sub(r"[ \t]+\n", "\n", text.replace("\r\n", "\n").replace("\r", "\n"))
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if not text:
        raise ImportError_("No text was found in that file.")
    return text
