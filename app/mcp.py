"""Model Context Protocol server, so Claude can use Booth as a set of tools.

Speaks JSON-RPC 2.0 over HTTP (POST /mcp, streamable-HTTP style, JSON replies only). `python -m app mcp` is a
small stdio relay to this endpoint for apps that launch tools as programs (Claude Desktop).
Files are exchanged through two folders next to the app: inbox/ (files Claude may read, by name) and exports/.
"""
from __future__ import annotations

import json
import logging
import re
import shutil
import time
from pathlib import Path
from typing import Any, Callable, Optional

from . import audio, captions, editor, engines, reactions, render, transcribe, voices
from .config import APP_NAME, EXPORTS, INBOX, OUTPUT, VERSION
from .jobs import JobManager
from .schemas import RenderParams

log = logging.getLogger("booth.mcp")

PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
AUDIO_EXT = {".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".oga", ".opus", ".webm", ".mp4", ".mov", ".mkv", ".wma", ".aiff", ".aif"}
PROJECT_ID = re.compile(r"^\d{8}-\d{6}-[a-z0-9][a-z0-9-]{0,60}$")
SAFE_NAME = re.compile(r"^[\w][\w .()\-]{0,150}\.[A-Za-z0-9]{2,5}$")

INSTRUCTIONS = (
    "Booth is a private voiceover workshop running on the user's own computer. Use `speak` to turn a script into audio, "
    "`transcribe_audio` to turn a recording into subtitles, `edit_audio` for basic audio edits, and `add_reactions` to "
    "add ElevenLabs-style reaction tags to subtitles or a script. Reaction tags go in square brackets inside scripts: "
    "delivery tags such as [whisper] or [excited] last until [normal]; sound tags such as [laugh] or [sigh] insert a "
    "sound. Call `reaction_tags` for the full list. To give Booth an audio file, the user puts it in the inbox folder "
    "(see `booth_status`) and you pass its file name. Rendering and transcription take time, so long jobs return a "
    "job_id: call `get_job` to wait for them."
)


class ToolError(Exception):
    """A problem to show the model as-is (bad argument, missing file...)."""


# --------------------------------------------------------------------------- helpers
def _num(v: Any, name: str, lo: float, hi: float, default: float) -> float:
    if v is None:
        return default
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise ToolError(f"{name} must be a number between {lo} and {hi}.")
    if not lo <= f <= hi:
        raise ToolError(f"{name} must be between {lo} and {hi}.")
    return f


def inbox_files() -> list[dict]:
    out = []
    for p in sorted(INBOX.iterdir()) if INBOX.exists() else []:
        if p.is_file() and p.suffix.lower() in AUDIO_EXT | {".srt", ".vtt", ".txt"}:
            out.append({"name": p.name, "kb": round(p.stat().st_size / 1024)})
    return out


def _inbox_path(name: str, exts: Optional[set] = None) -> Path:
    name = (name or "").strip()
    if not SAFE_NAME.match(name):
        raise ToolError("Use just a file name from the inbox folder, such as interview.mp3 (no folders).")
    p = (INBOX / name).resolve()
    if p.parent != INBOX.resolve() or not p.is_file():
        have = ", ".join(f["name"] for f in inbox_files()) or "nothing yet"
        raise ToolError(f"'{name}' is not in the inbox folder ({INBOX}). In the inbox now: {have}.")
    if exts is not None and p.suffix.lower() not in exts:
        raise ToolError(f"'{name}' is not a supported file type here.")
    return p


def _project_audio(pid: str) -> Path:
    if not PROJECT_ID.match(pid or ""):
        raise ToolError("That is not a project id. Use the id returned by `speak` or `list_projects`.")
    d = (OUTPUT / pid).resolve()
    if d.parent != OUTPUT.resolve() or not d.is_dir():
        raise ToolError("Project not found.")
    for n in ("voiceover.wav", "voiceover.flac", "voiceover.mp3"):
        if (d / n).exists():
            return d / n
    raise ToolError("That project has no audio file.")


def _source(args: dict) -> tuple[Path, str]:
    """Pick the audio the tool works on: inbox_file | project_id | edit_id."""
    given = [k for k in ("inbox_file", "project_id", "edit_id") if args.get(k)]
    if len(given) != 1:
        raise ToolError("Give exactly one of inbox_file, project_id or edit_id.")
    if given[0] == "inbox_file":
        p = _inbox_path(args["inbox_file"], AUDIO_EXT)
        return p, p.stem
    if given[0] == "project_id":
        return _project_audio(args["project_id"]), args["project_id"].split("-", 2)[-1].replace("-", " ")
    try:
        path, meta = editor.current_path(args["edit_id"])
    except editor.EditError as e:
        raise ToolError(str(e))
    return path, meta["title"]


def _wait(job, seconds: float) -> dict:
    end = time.time() + seconds
    ver = -1
    while job.status in ("queued", "running") and time.time() < end:
        ver = job.wait(ver, min(2.0, max(0.1, end - time.time())))
    return job.snapshot()


def _job_view(snap: dict) -> dict:
    out = {"job_id": snap["id"], "status": snap["status"], "stage": snap["stage"], "progress": snap["progress"]}
    if snap["status"] in ("queued", "running"):
        out["note"] = "Still working. Call get_job with this job_id to wait for the result."
        if snap.get("eta") is not None:
            out["seconds_left_estimate"] = snap["eta"]
    if snap.get("error"):
        out["error"] = snap["error"]
    return out


def _project_view(meta: dict) -> dict:
    pid = meta["id"]
    d = OUTPUT / pid
    files = {k: str(d / v) if isinstance(v, str) else v for k, v in (meta.get("files") or {}).items()}
    return {"project_id": pid, "title": meta.get("title"), "stats": meta.get("stats"), "folder": str(d),
            "files": files, "captions": meta.get("captions"),
            "download": {n: f"/api/projects/{pid}/file/{n}?download=1" for n in
                         ("voiceover.mp3", "voiceover.wav", "voiceover.flac", "captions.srt") if (d / n).exists()}}


def _finish_job(snap: dict, kind: str) -> dict:
    out = _job_view(snap)
    if snap["status"] == "done" and snap.get("result"):
        res = snap["result"]
        if kind == "render":
            out.update(_project_view(res))
        else:
            out["result"] = res
    return out


# --------------------------------------------------------------------------- tools
def build_tools(manager: JobManager) -> dict[str, tuple[dict, Callable[[dict], Any]]]:
    T: dict[str, tuple[dict, Callable[[dict], Any]]] = {}

    def tool(name: str, description: str, props: dict, required: Optional[list] = None, ro: bool = False):
        def deco(fn):
            T[name] = ({"name": name, "description": description,
                        "inputSchema": {"type": "object", "properties": props, "required": required or [],
                                        "additionalProperties": False},
                        "annotations": {"readOnlyHint": ro, "openWorldHint": False}}, fn)
            return fn
        return deco

    @tool("booth_status", "Check that Booth is working: version, whether the voice and speech models are ready, "
          "and which folders to use for files.", {}, ro=True)
    def booth_status(_a):
        return {"app": APP_NAME, "version": VERSION, "engine": engines.status(), "speech_recognition": transcribe.status(),
                "busy": manager.busy(), "inbox_folder": str(INBOX), "inbox_files": inbox_files(),
                "exports_folder": str(EXPORTS), "projects_folder": str(OUTPUT)}

    @tool("list_voices", "List the voices Booth can speak with. Pass an id (such as kokoro:af_heart) as `voice` to `speak`.",
          {}, ro=True)
    def list_voices(_a):
        return {"voices": [{k: v[k] for k in ("id", "name", "kind", "gender", "accent", "note") if k in v}
                           for v in voices.list_voices()]}

    @tool("reaction_tags", "List the reaction tags that can be written inside a script, with what each one does.", {}, ro=True)
    def reaction_tags(_a):
        c = reactions.catalog()
        c["usage"] = ("Write tags in square brackets in the script. Delivery tags (whisper, excited...) apply to the text "
                      "after them until [normal], another delivery tag, a closing tag like [/whisper], or the end of the "
                      "paragraph. Sound tags (laugh, sigh...) insert a sound at that point. Example: "
                      "\"I did not expect that. [gasp] [excited] It worked! [laugh] [normal] Anyway, next step.\"")
        return c

    @tool("speak", "Turn a script into spoken audio (MP3/WAV/FLAC) using a Booth voice, with optional reaction tags and "
          "subtitles. Short scripts return the finished files; long ones return a job_id for `get_job`.",
          {"script": {"type": "string", "description": "The text to speak. May contain [reaction] tags and [pause 1.5s]."},
           "voice": {"type": "string", "description": "Voice id from list_voices. Default kokoro:af_heart."},
           "speed": {"type": "number", "description": "0.5 to 2.0, default 1.0."},
           "reaction_strength": {"type": "number", "description": "0 turns reaction tags off, 1 is natural, up to 1.5."},
           "title": {"type": "string"},
           "formats": {"type": "array", "items": {"type": "string", "enum": ["mp3", "wav", "flac"]}},
           "captions": {"type": "boolean", "description": "Also write an SRT subtitle file."},
           "loudness_lufs": {"type": "number", "description": "Target loudness, -36 to -6. Default -16."},
           "wait_seconds": {"type": "number", "description": "How long to wait for the result, up to 600. Default 45."}},
          ["script"])
    def speak(a):
        script = str(a.get("script", "")).strip()
        if not script:
            raise ToolError("The script is empty.")
        if len(script) > 250_000:
            raise ToolError("That script is longer than 250,000 characters. Split it.")
        fm = a.get("formats") or ["mp3"]
        if not isinstance(fm, list) or any(f not in ("mp3", "wav", "flac") for f in fm):
            raise ToolError("formats can only contain mp3, wav and flac.")
        try:
            p = RenderParams(script=script, title=str(a.get("title", ""))[:120], voice=str(a.get("voice") or "kokoro:af_heart"),
                             speed=_num(a.get("speed"), "speed", 0.5, 2.0, 1.0),
                             reaction_strength=_num(a.get("reaction_strength"), "reaction_strength", 0, 1.5, 1.0),
                             loudness=_num(a.get("loudness_lufs"), "loudness_lufs", -36, -6, -16.0), formats=fm,
                             captions={"formats": ["srt"]} if a.get("captions") else None)
        except ValueError as e:
            raise ToolError(str(e))
        if voices.resolve(p.voice) is None:
            raise ToolError(f"Unknown voice '{p.voice}'. Call list_voices.")
        job = manager.submit(p)
        return _finish_job(_wait(job, _num(a.get("wait_seconds"), "wait_seconds", 0, 600, 45)), "render")

    @tool("get_job", "Check on (and optionally wait for) a running speak or transcribe_audio job.",
          {"job_id": {"type": "string"}, "wait_seconds": {"type": "number", "description": "Up to 600. Default 45."}},
          ["job_id"], ro=True)
    def get_job(a):
        job = manager.get(str(a.get("job_id", "")))
        if not job:
            raise ToolError("Unknown job_id (Booth only remembers the most recent jobs).")
        snap = _wait(job, _num(a.get("wait_seconds"), "wait_seconds", 0, 600, 45))
        return _finish_job(snap, job.kind)

    @tool("list_projects", "List recent voiceovers Booth has made (newest first).",
          {"limit": {"type": "integer", "description": "How many, default 10, max 50."}}, ro=True)
    def list_projects(a):
        from .config import read_json
        rows = []
        for d in OUTPUT.iterdir() if OUTPUT.exists() else []:
            m = read_json(d / "project.json", None) if d.is_dir() and PROJECT_ID.match(d.name) else None
            if m:
                rows.append({"project_id": m["id"], "title": m.get("title"), "created": m.get("created"),
                             "seconds": (m.get("stats") or {}).get("seconds")})
        rows.sort(key=lambda r: r["created"] or "", reverse=True)
        return {"projects": rows[: int(_num(a.get("limit"), "limit", 1, 50, 10))]}

    @tool("transcribe_audio", "Turn a recording into subtitles (SRT) with speech recognition running on this computer. "
          "Give exactly one of inbox_file, project_id or edit_id. Optionally add reaction tags to the result.",
          {"inbox_file": {"type": "string", "description": "File name inside the inbox folder."},
           "project_id": {"type": "string"}, "edit_id": {"type": "string"},
           "model": {"type": "string", "enum": sorted(transcribe.MODEL_IDS), "description": "Default small.en (English only)."},
           "language": {"type": "string", "description": "Two-letter code such as en, bn, hi; or auto. English models only do en."},
           "caption_style": {"type": "string", "enum": ["standard", "short", "sentence"]},
           "add_reactions": {"type": "boolean", "description": "Add suggested reaction tags to each subtitle line."},
           "reaction_density": {"type": "string", "enum": list(reactions.DENSITY)},
           "wait_seconds": {"type": "number", "description": "Default 45; long recordings need get_job."}})
    def transcribe_audio(a):
        if not transcribe.installed():
            raise ToolError("Transcription is not installed. Run Install.bat again to add it.")
        model, lang = str(a.get("model") or "small.en"), str(a.get("language") or "en")
        if model not in transcribe.MODEL_IDS:
            raise ToolError("Unknown model.")
        if lang != "auto" and not re.fullmatch(r"[a-z]{2,3}", lang):
            raise ToolError("language must be a two-letter code or auto.")
        if lang != "en" and model.endswith(".en"):
            raise ToolError("English-only models cannot transcribe other languages. Use model 'small' or larger.")
        style = a.get("caption_style") if a.get("caption_style") in captions.STYLES else "standard"
        src_path, name = _source(a)
        tid, d = transcribe.new_session_dir()
        src = d / f"in{src_path.suffix.lower() or '.wav'}"
        try:
            shutil.copy(src_path, src)
        except BaseException:
            shutil.rmtree(d, ignore_errors=True)
            raise
        want_react = bool(a.get("add_reactions"))
        density = a.get("reaction_density") if a.get("reaction_density") in reactions.DENSITY else "normal"

        def task(progress, cancel):
            try:
                r = transcribe.run(tid, src, name, model, None if lang == "auto" else lang, style, 42, 2, progress, cancel)
                if want_react:
                    progress("Adding reactions", 0.99, "")
                    transcribe.react(tid, density, True, False)
                return r
            except BaseException:
                shutil.rmtree(d, ignore_errors=True)
                raise

        job = manager.submit_task("transcribe", name or "Transcription", task)
        out = _wait(job, _num(a.get("wait_seconds"), "wait_seconds", 0, 600, 45))
        return _transcript_result(out)

    def _transcript_result(snap: dict) -> dict:
        view = _job_view(snap)
        if snap["status"] == "done" and snap.get("result"):
            tid = snap["result"]["id"]
            body, fname, _ = transcribe.export(tid, "srt", True, True)
            t = transcribe.load(tid)
            view.update({"transcript_id": tid, "language": t.get("language"), "seconds": t.get("duration"),
                         "cue_count": len(t["cues"]), "srt": body})
        return view

    @tool("get_transcript", "Fetch a finished transcript in a format: srt, vtt, txt, json or script (a Booth script "
          "that can be passed to `speak`).",
          {"transcript_id": {"type": "string"}, "format": {"type": "string", "enum": ["srt", "vtt", "txt", "json", "script"]},
           "with_tags": {"type": "boolean", "description": "Keep reaction tags in the text. Default true."}},
          ["transcript_id"], ro=True)
    def get_transcript(a):
        try:
            body, fname, _ = transcribe.export(str(a["transcript_id"]), a.get("format") or "srt", a.get("with_tags", True), True)
        except Exception as e:
            raise ToolError(str(e))
        return {"filename": fname, "text": body}

    @tool("add_reactions", "Add ElevenLabs-style reaction tags ([laugh], [whisper], [sigh]...) to subtitles or a script "
          "by reading the words and punctuation. Pass SRT/VTT text, or give inbox_file for an .srt/.vtt in the inbox. "
          "Returns the tagged text. These are suggestions from keywords, so review them.",
          {"srt": {"type": "string", "description": "SRT or VTT text."},
           "inbox_file": {"type": "string", "description": "An .srt or .vtt file name in the inbox."},
           "density": {"type": "string", "enum": list(reactions.DENSITY), "description": "low, normal or high."},
           "output": {"type": "string", "enum": ["srt", "script"], "description": "script gives a Booth script ready for `speak`."}})
    def add_reactions(a):
        if bool(a.get("srt")) == bool(a.get("inbox_file")):
            raise ToolError("Give either srt text or an inbox_file, not both.")
        if a.get("inbox_file"):
            p = _inbox_path(a["inbox_file"], {".srt", ".vtt"})
            raw = p.read_bytes()[:4_000_000]
            text = raw.decode("utf-8-sig", errors="replace")
            title = p.stem
        else:
            text, title = str(a["srt"])[:4_000_000], "subtitles"
        cues = captions.parse_srt(text)
        if not cues:
            raise ToolError("No subtitles were found. Pass valid SRT or VTT text.")
        density = a.get("density") if a.get("density") in reactions.DENSITY else "normal"
        t = transcribe.import_cues(title, cues)
        try:
            r = transcribe.react(t["id"], density, False, False)
            body, _, _ = transcribe.export(t["id"], "srt", True, True)
            script = transcribe.to_script(transcribe.load(t["id"])["cues"], True)
            n_ev = sum(1 for c in r["cues"] if c.get("event"))
            n_st = sum(1 for c in r["cues"] if c.get("style"))
            out = {"cue_count": len(r["cues"]), "sound_tags": n_ev, "delivery_tags": n_st}
            if a.get("output") == "script":
                out["script"] = script
            else:
                out["srt"] = body
            return out
        finally:
            transcribe.delete(t["id"])

    @tool("edit_audio", "Apply basic edits to an audio file and save the result in the exports folder. Give exactly one "
          "of inbox_file, project_id or edit_id. `ops` run in order. Times are seconds.",
          {"inbox_file": {"type": "string"}, "project_id": {"type": "string"}, "edit_id": {"type": "string"},
           "ops": {"type": "array", "minItems": 1, "maxItems": 20, "items": {
               "type": "object", "required": ["op"], "properties": {
                   "op": {"type": "string", "enum": list(editor.EditOp.model_fields["op"].annotation.__args__)},
                   "start": {"type": "number"}, "end": {"type": "number"}, "kind": {"type": "string", "enum": ["in", "out"]},
                   "db": {"type": "number"}, "lufs": {"type": "number"}, "peak_db": {"type": "number"},
                   "preset": {"type": "string", "enum": list(editor.EQ_PRESETS)}, "amount": {"type": "number"},
                   "factor": {"type": "number"}, "threshold_db": {"type": "number"}, "min_ms": {"type": "number"},
                   "keep_ms": {"type": "number"}, "at": {"type": "number"}, "seconds": {"type": "number"}}},
               "description": "Ops: trim/cut/silence (start,end), fade (kind in|out, seconds), gain (db), normalize "
                              "(lufs or peak_db), eq (preset), denoise (amount 0-1), speed (factor 0.5-2), "
                              "remove_silence, insert_silence (at, seconds), reverse, mono."},
           "format": {"type": "string", "enum": ["mp3", "wav", "flac"]}},
          ["ops"])
    def edit_audio(a):
        src_path, name = _source(a)
        try:
            ops = [editor.EditOp(**o) for o in a.get("ops", [])]
        except Exception as e:
            raise ToolError(f"Invalid edit: {e}")
        fmt = a.get("format") or "wav"
        if fmt not in ("mp3", "wav", "flac"):
            raise ToolError("format must be mp3, wav or flac.")
        try:
            x, sr = audio.load_any(src_path)
        except audio.DecodeError as e:
            raise ToolError(str(e))
        if x.shape[1] > 2:
            x = x[:, :2]
        if len(x) / sr > 3 * 3600:
            raise ToolError("That audio is longer than 3 hours. Split it first.")
        s = editor.create(name[:80], x, sr)
        steps = []
        try:
            for o in ops:
                s = editor.apply(s["id"], o)
                steps.append(s["history"][-1]["label"] if s.get("history") else o.op)
            data, ext = editor.export_bytes(s["id"], fmt, 192)
        except editor.EditError as e:
            editor.delete(s["id"])
            raise ToolError(f"{e} (applied before this: {', '.join(steps) or 'nothing'})")
        base = re.sub(r"[^A-Za-z0-9_-]+", "-", name).strip("-").lower() or "edited"
        out_name = f"{base}-edited-{int(time.time())}.{ext}"
        (EXPORTS / out_name).write_bytes(data)
        return {"file": str(EXPORTS / out_name), "name": out_name, "download": f"/api/exports/{out_name}",
                "applied": steps, "edit_id": s["id"], "seconds": round(len(x) / sr, 2)}

    return T


# --------------------------------------------------------------------------- JSON-RPC
def _ok(rid, result):
    return {"jsonrpc": "2.0", "id": rid, "result": result}


def _err(rid, code, msg):
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": msg}}


class Server:
    def __init__(self, manager: JobManager) -> None:
        self.tools = build_tools(manager)

    def handle(self, msg: Any) -> Optional[Any]:
        """One JSON-RPC message (or batch) in; the reply out, or None for notifications."""
        if isinstance(msg, list):
            outs = [r for r in (self.handle(m) for m in msg) if r is not None]
            return outs or None
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            return _err(None, -32600, "Invalid request.")
        rid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
        if "method" not in msg:                           # a response to something we never asked
            return None
        if rid is None:                                   # notification
            return None
        try:
            if method == "initialize":
                want = params.get("protocolVersion")
                return _ok(rid, {"protocolVersion": want if want in PROTOCOLS else PROTOCOLS[0],
                                 "capabilities": {"tools": {"listChanged": False}},
                                 "serverInfo": {"name": "booth", "title": APP_NAME, "version": VERSION},
                                 "instructions": INSTRUCTIONS})
            if method == "ping":
                return _ok(rid, {})
            if method == "tools/list":
                return _ok(rid, {"tools": [spec for spec, _ in self.tools.values()]})
            if method == "tools/call":
                return _ok(rid, self._call(params.get("name"), params.get("arguments") or {}))
            if method in ("resources/list", "prompts/list"):
                return _ok(rid, {"resources" if method.startswith("res") else "prompts": []})
            return _err(rid, -32601, f"Method not found: {method}")
        except Exception:
            log.exception("mcp request failed")
            return _err(rid, -32603, "Internal error.")

    def _call(self, name: Any, args: Any) -> dict:
        if name not in self.tools:
            return {"isError": True, "content": [{"type": "text", "text": f"Unknown tool '{name}'."}]}
        if not isinstance(args, dict):
            return {"isError": True, "content": [{"type": "text", "text": "Arguments must be an object."}]}
        try:
            res = self.tools[name][1](args)
            return {"content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False, indent=1)}],
                    "isError": False}
        except (ToolError, render.RenderError, editor.EditError, audio.DecodeError, transcribe.TranscribeError) as e:
            return {"isError": True, "content": [{"type": "text", "text": str(e)}]}
        except Exception as e:
            log.exception("tool %s failed", name)
            return {"isError": True, "content": [{"type": "text", "text": f"Something went wrong: {e}"}]}
