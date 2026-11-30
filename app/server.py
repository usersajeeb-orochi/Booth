"""HTTP API + static UI. Local only: binds to 127.0.0.1 and refuses requests that did not come from this app's page."""
from __future__ import annotations

import asyncio
import io
import json
import logging
import mimetypes
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

import numpy as np
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from starlette.staticfiles import StaticFiles

from . import access, audio, bedgen, editor, engines, importers, mcp, pron, render, textproc, transcribe, voices
from .config import (APP_DIR, APP_NAME, DEFAULT_SETTINGS, EXPORTS, INBOX, MUSIC, OUTPUT, PREVIEWS, ROOT, VERSION, WEB_DIR, read_json,
                     settings, slugify, write_json)
from . import updater as upd
from .jobs import JobManager
from .routes_audio import make_router
from .schemas import BlendParams, PreviewParams, PronList, RenderParams

log = logging.getLogger("booth")
mimetypes.add_type("font/woff2", ".woff2")
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/css", ".css")

PROJECT_ID = re.compile(r"^\d{8}-\d{6}-[a-z0-9][a-z0-9-]{0,60}$")
PREVIEW_NAME = re.compile(r"^[0-9a-f]{40}\.mp3$")
MUSIC_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,47}$")
PROJECT_FILES = {"voiceover.mp3", "voiceover.wav", "voiceover.flac", "captions.srt", "captions.vtt", "words.json",
                 "transcript.txt", "script.txt", "timeline.json", "project.json"}
MAX_UPLOAD = 60 * 1024 * 1024

manager = JobManager()
MANAGED = os.environ.get("BOOTH_MANAGED") == "1"          # started by setup/bootstrap.py, which can apply updates
updater = upd.Updater(ROOT, VERSION, os.environ.get("BOOTH_UPDATE_REPO", upd.DEFAULT_REPO),
                      lambda: bool(settings.all().get("auto_update", True)), MANAGED)


# --------------------------------------------------------------------------- security
class Guard:
    """Pure-ASGI middleware.

    * Host allow-list: stops DNS-rebinding (a web page reaching this server through its own hostname).
    * Same-origin check + a custom header on every state-changing request: stops other websites from driving the app.
    * Security headers on every response (no inline script, no framing, no sniffing, no referrer).
    """

    CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; "
           "font-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")

    def __init__(self, app, allowed_hosts):
        self.app = app
        self.allowed_hosts = allowed_hosts      # callable -> set[str]

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers: dict[str, str] = {}
        for k, v in scope["headers"]:
            headers.setdefault(k.decode("latin-1").lower(), v.decode("latin-1"))
        host = headers.get("host", "").lower()
        path = scope["path"]
        keyed = False
        if path.startswith("/api/") or path == "/mcp":
            # Programs authenticate with the API key. A website cannot do this: it does not have the key, and the
            # browser will not let it add an Authorization header without our permission (we never grant CORS).
            who = (scope.get("client") or ("",))[0]
            verdict = access.check(headers, who)
            if verdict == "bad":
                return await self._deny(send, "Invalid API key.", 401)
            if verdict == "ok":
                keyed = True
                scope.setdefault("state", {})["via_key"] = True
            elif path == "/mcp":
                msg = ("API access is off. Open Booth, go to Settings, and create an API key." if not access.current()
                       else "Send your API key as 'Authorization: Bearer <key>'.")
                return await self._deny(send, msg, 401, {b"www-authenticate": b'Bearer realm="booth"'})
        if not keyed and host not in self.allowed_hosts():
            return await self._deny(send, "Blocked: unexpected host name.")
        if not keyed and scope["method"] not in ("GET", "HEAD", "OPTIONS"):
            site = headers.get("sec-fetch-site")
            origin = headers.get("origin")
            if site and site not in ("same-origin", "none"):
                return await self._deny(send, "Blocked: cross-site request.")
            if origin and urlparse(origin).netloc.lower() != host:
                return await self._deny(send, "Blocked: cross-origin request.")
            if headers.get("x-booth-client") != "web":
                return await self._deny(send, "Blocked: missing client header.")

        async def send_wrapped(message):
            if message["type"] == "http.response.start":
                h = message.setdefault("headers", [])
                extra = {
                    b"content-security-policy": self.CSP.encode(),
                    b"x-content-type-options": b"nosniff",
                    b"referrer-policy": b"no-referrer",
                    b"cross-origin-resource-policy": b"same-origin",
                    b"x-frame-options": b"DENY",
                    b"permissions-policy": b"camera=(), microphone=(), geolocation=()",
                }
                if scope["path"].startswith("/api/") and not any(k.lower() == b"cache-control" for k, _ in h):
                    extra[b"cache-control"] = b"no-store"
                for k, v in extra.items():
                    h.append((k, v))
            await send(message)

        await self.app(scope, receive, send_wrapped)

    @staticmethod
    async def _deny(send, msg: str, status: int = 403, extra: Optional[dict] = None):
        body = json.dumps({"error": msg}).encode()
        hdrs = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]
        hdrs += list((extra or {}).items())
        await send({"type": "http.response.start", "status": status, "headers": hdrs})
        await send({"type": "http.response.body", "body": body})


def _allowed_hosts() -> set[str]:
    port = getattr(app.state, "port", None)
    if not port:
        return set()
    return {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}


# --------------------------------------------------------------------------- app
@asynccontextmanager
async def lifespan(_app):
    _ensure_beds()
    editor.prune(30)
    transcribe.prune(30)
    threading.Thread(target=_warm_engine, name="booth-warm", daemon=True).start()
    if os.environ.get("BOOTH_NO_UPDATE") != "1" and os.environ.get("BOOTH_ENGINE") != "mock":
        upd.start_background(updater)
    yield


def _warm_engine() -> None:
    """Load the speech model in the background so the first render does not wait for it."""
    try:
        k = engines.get_engine("kokoro")
        if k.available() or engines.forced_kind() == "mock":
            k.load()
    except Exception as e:                       # the UI shows engine state; a failure here is retried at render time
        log.warning("model warm-up failed: %s", e)


app = FastAPI(title=APP_NAME, version=VERSION, docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.state.port = None
app.state.shutdown = None
app.state.exit_code = 0
app.add_middleware(Guard, allowed_hosts=_allowed_hosts)


@app.exception_handler(render.RenderError)
async def _render_error(_r: Request, e: render.RenderError):
    return JSONResponse({"error": str(e)}, status_code=400)


@app.exception_handler(editor.EditError)
async def _edit_error(_r: Request, e: editor.EditError):
    return JSONResponse({"error": str(e)}, status_code=400)


@app.exception_handler(audio.DecodeError)
async def _decode_error(_r: Request, e: audio.DecodeError):
    return JSONResponse({"error": str(e)}, status_code=400)


@app.exception_handler(importers.ImportError_)
async def _import_error(_r: Request, e):
    return JSONResponse({"error": str(e)}, status_code=400)


@app.exception_handler(ValueError)
async def _value_error(_r: Request, e: ValueError):
    return JSONResponse({"error": str(e)}, status_code=400)


@app.exception_handler(RequestValidationError)
async def _validation(_r: Request, e: RequestValidationError):
    first = e.errors()[0] if e.errors() else {}
    where = ".".join(str(p) for p in first.get("loc", []) if p != "body")
    return JSONResponse({"error": f"Invalid {where or 'request'}: {first.get('msg', 'bad value')}"}, status_code=422)


@app.exception_handler(HTTPException)
async def _http(_r: Request, e: HTTPException):
    return JSONResponse({"error": e.detail if isinstance(e.detail, str) else "Request failed."}, status_code=e.status_code)


# --------------------------------------------------------------------------- misc / status
@app.get("/api/ping")
def ping():
    return {"ok": True, "app": APP_NAME, "version": VERSION}


@app.get("/api/status")
def status():
    return {"app": APP_NAME, "version": VERSION, "engine": engines.status(), "cache": render.cache_stats(),
            "busy": manager.busy(), "output_dir": str(OUTPUT), "root": str(ROOT),
            "python": platform.python_version(), "platform": platform.system(),
            "eq_presets": [{"id": k, **v} for k, v in audio.EQ_PRESETS.items()]}


def _clean_settings(patch: dict) -> dict:
    out: dict = {}
    for k, v in patch.items():
        if k not in DEFAULT_SETTINGS:
            continue
        d = DEFAULT_SETTINGS[k]
        if k == "theme" and v in ("system", "light", "dark"):
            out[k] = v
        elif k == "device" and v in ("auto", "cpu", "cuda"):
            out[k] = v
        elif k == "formats" and isinstance(v, list):
            f = [x for x in v if x in ("mp3", "wav", "flac")]
            if f:
                out[k] = list(dict.fromkeys(f))
        elif k == "eq" and v in audio.EQ_PRESETS:
            out[k] = v
        elif k == "caption_style" and v in ("standard", "short", "sentence"):
            out[k] = v
        elif k == "voice" and isinstance(v, str) and len(v) < 80:
            out[k] = v
        elif k == "loudness" and (v is None or isinstance(v, (int, float))):
            out[k] = None if v is None else max(-36, min(-6, float(v)))
        elif k in ("speed", "pause_scale", "leveler") and isinstance(v, (int, float)):
            lim = {"speed": (0.5, 2.0), "pause_scale": (0.0, 3.0), "leveler": (0.0, 1.0)}[k]
            out[k] = max(lim[0], min(lim[1], float(v)))
        elif k in ("mp3_kbps", "caption_max_chars", "cache_limit_mb") and isinstance(v, int):
            lim = {"mp3_kbps": (96, 320), "caption_max_chars": (16, 90), "cache_limit_mb": (64, 20000)}[k]
            out[k] = max(lim[0], min(lim[1], v))
        elif k in ("open_browser", "auto_update") and isinstance(v, bool):
            out[k] = v
    return out


@app.get("/api/settings")
def get_settings():
    return settings.all()


@app.put("/api/settings")
async def put_settings(request: Request):
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(400, "Settings must be an object.")
    before = settings.all().get("device")
    new = settings.update(_clean_settings(body))
    if new.get("device") != before:
        engines.unload_all()
    return new


# --------------------------------------------------------------------------- script tools
_norm_cache: dict = {"key": None, "norm": None}


def _normalizer() -> textproc.Normalizer:
    try:
        key = pron.FILE.stat().st_mtime_ns
    except OSError:
        key = 0
    if _norm_cache["key"] != key or _norm_cache["norm"] is None:
        _norm_cache.update(key=key, norm=textproc.Normalizer(pron.load()))
    return _norm_cache["norm"]


@app.post("/api/analyze")
async def analyze(request: Request):
    body = await request.json()
    script = str(body.get("script", ""))[:250_000]
    res = textproc.analyze(script, resolve_voice=lambda n: voices.resolve(n) is not None)
    norm = _normalizer()
    for s in res["segments"]:
        if s["kind"] == "speech":
            s["spoken"] = norm.apply(textproc.strip_unsupported(s["text"])[0])
    return res


@app.post("/api/import")
async def import_file(file: UploadFile = File(...)):
    data = await file.read(importers.MAX_BYTES + 1)
    return {"text": importers.to_text(file.filename or "", data), "name": file.filename}


# --------------------------------------------------------------------------- voices & pronunciations
@app.get("/api/voices")
def get_voices():
    return {"voices": voices.list_voices(), "clone_installed": voices.clone_available()}


@app.post("/api/voices/blend")
def post_blend(p: BlendParams):
    return voices.save_blend(p.name, p.parts, note=p.note, slug=p.slug)


@app.delete("/api/voices/{kind}/{slug}")
def delete_voice(kind: str, slug: str):
    if kind not in ("blend", "clone") or not voices.delete_voice(f"{kind}:{slug}"):
        raise HTTPException(404, "That voice does not exist or cannot be deleted.")
    return {"ok": True}


@app.post("/api/voices/clone")
async def post_clone(name: str = Form(...), exaggeration: float = Form(0.5), cfg: float = Form(0.5),
                     file: UploadFile = File(...)):
    data = await file.read(MAX_UPLOAD + 1)
    return voices.add_clone(name, data, exaggeration, cfg)


@app.get("/api/pronunciations")
def get_pron():
    return {"entries": pron.load()}


@app.put("/api/pronunciations")
def put_pron(p: PronList):
    return {"entries": pron.save([{"from": e.from_, "to": e.to, "ci": e.ci, "on": e.on} for e in p.entries])}


@app.post("/api/preview")
def post_preview(p: PreviewParams):
    if manager.busy():
        raise HTTPException(409, "A render is running. Previews come back when it finishes.")
    path = render.preview(p)
    return {"url": f"/api/previews/{path.name}"}


@app.get("/api/previews/{name}")
def get_preview(name: str):
    if not PREVIEW_NAME.match(name) or not (PREVIEWS / name).exists():
        raise HTTPException(404, "Preview not found.")
    return FileResponse(PREVIEWS / name, media_type="audio/mpeg")


# --------------------------------------------------------------------------- jobs
@app.post("/api/jobs")
def create_job(p: RenderParams):
    if p.music and p.music.id and render.music_path(p.music.id) is None:
        raise HTTPException(400, "The selected music track no longer exists.")
    job = manager.submit(p)
    return job.snapshot(manager.position(job))


@app.get("/api/jobs")
def list_jobs():
    return {"jobs": manager.recent()}


@app.get("/api/jobs/{jid}")
def get_job(jid: str):
    job = manager.get(jid)
    if not job:
        raise HTTPException(404, "Unknown job.")
    return job.snapshot(manager.position(job))


@app.get("/api/jobs/{jid}/events")
async def job_events(jid: str):
    job = manager.get(jid)
    if not job:
        raise HTTPException(404, "Unknown job.")

    async def gen():
        ver = -1
        while True:
            ver = await asyncio.to_thread(job.wait, ver, 2.0)
            yield f"data: {json.dumps(job.snapshot(manager.position(job)))}\n\n"
            if job.status not in ("queued", "running"):
                break

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/jobs/{jid}/cancel")
def cancel_job(jid: str):
    if not manager.cancel(jid):
        raise HTTPException(404, "That job is not running.")
    return {"ok": True}


# --------------------------------------------------------------------------- music
def _music_index() -> dict:
    return read_json(MUSIC / "index.json", {}) or {}


def _ensure_beds() -> None:
    idx = _music_index()
    changed = False
    for mid, (label, fn) in bedgen.BEDS.items():
        f = MUSIC / f"{mid}.flac"
        if mid not in idx or not f.exists():
            try:
                x = fn()
                f.write_bytes(audio.flac_bytes(x, audio.SR))
                idx[mid] = {"label": label, "ext": ".flac", "seconds": round(len(x) / audio.SR, 1), "builtin": True}
                changed = True
            except Exception as e:                # music is optional; never block startup
                log.warning("could not create bed %s: %s", mid, e)
    if changed:
        write_json(MUSIC / "index.json", idx)


@app.get("/api/music")
def list_music():
    idx = _music_index()
    return {"tracks": [{"id": k, "label": v["label"], "seconds": v.get("seconds", 0), "builtin": bool(v.get("builtin"))}
                       for k, v in idx.items() if (MUSIC / f"{k}{v['ext']}").exists()]}


@app.post("/api/music")
async def upload_music(file: UploadFile = File(...)):
    import soundfile as sf
    data = await file.read(MAX_UPLOAD + 1)
    if len(data) > MAX_UPLOAD:
        raise HTTPException(400, "That file is too large (limit 60 MB).")
    name = file.filename or "track"
    ext = ("." + name.rsplit(".", 1)[-1].lower()) if "." in name else ""
    if ext not in (".mp3", ".wav", ".flac", ".ogg"):
        raise HTTPException(400, "Music must be MP3, WAV, FLAC or OGG.")
    try:
        info = sf.info(io.BytesIO(data))
    except Exception:
        raise HTTPException(400, "Could not read that audio file.") from None
    if info.duration < 3:
        raise HTTPException(400, "That track is too short to use as a music bed (under 3 seconds).")
    idx = _music_index()
    base = slugify(name.rsplit(".", 1)[0], "track", 40)
    mid, n = base, 2
    while mid in idx:
        mid = f"{base}-{n}"
        n += 1
    (MUSIC / f"{mid}{ext}").write_bytes(data)
    idx[mid] = {"label": name.rsplit(".", 1)[0][:60], "ext": ext, "seconds": round(info.duration, 1), "builtin": False}
    write_json(MUSIC / "index.json", idx)
    return {"id": mid}


@app.delete("/api/music/{mid}")
def delete_music(mid: str):
    idx = _music_index()
    if not MUSIC_ID.match(mid) or mid not in idx:
        raise HTTPException(404, "Unknown track.")
    if idx[mid].get("builtin"):
        raise HTTPException(400, "Built-in tracks cannot be removed.")
    try:
        (MUSIC / f"{mid}{idx[mid]['ext']}").unlink()
    except OSError:
        pass
    del idx[mid]
    write_json(MUSIC / "index.json", idx)
    return {"ok": True}


@app.get("/api/music/{mid}/file")
def music_file(mid: str):
    idx = _music_index()
    if not MUSIC_ID.match(mid) or mid not in idx:
        raise HTTPException(404, "Unknown track.")
    p = MUSIC / f"{mid}{idx[mid]['ext']}"
    if not p.exists():
        raise HTTPException(404, "Unknown track.")
    return FileResponse(p)


# --------------------------------------------------------------------------- projects (library)
def _project_dir(pid: str) -> Path:
    if not PROJECT_ID.match(pid):
        raise HTTPException(404, "Project not found.")
    d = (OUTPUT / pid).resolve()
    if d.parent != OUTPUT.resolve() or not d.is_dir():
        raise HTTPException(404, "Project not found.")
    return d


@app.get("/api/projects")
def list_projects():
    rows = []
    for d in OUTPUT.iterdir() if OUTPUT.exists() else []:
        if not (d.is_dir() and PROJECT_ID.match(d.name)):
            continue
        m = read_json(d / "project.json", None)
        if not m:
            continue
        rows.append({"id": m["id"], "title": m.get("title", d.name), "created": m.get("created", ""),
                     "stats": m.get("stats", {}), "voices": m.get("voices", []), "files": m.get("files", {}),
                     "captions": m.get("captions", {}), "music": bool(m.get("music"))})
    rows.sort(key=lambda r: r["created"], reverse=True)
    return {"projects": rows}


@app.get("/api/projects/{pid}")
def get_project(pid: str):
    d = _project_dir(pid)
    meta = read_json(d / "project.json", None)
    if not meta:
        raise HTTPException(404, "Project not found.")
    return {"meta": meta, "timeline": read_json(d / "timeline.json", {"segments": [], "words": []})}


@app.get("/api/projects/{pid}/file/{name}")
def project_file(pid: str, name: str, download: int = 0):
    d = _project_dir(pid)
    if name not in PROJECT_FILES or not (d / name).is_file():
        raise HTTPException(404, "File not found.")
    stem = pid.split("-", 2)[2] if pid.count("-") >= 2 else pid
    return FileResponse(d / name, filename=f"{stem}-{name}" if download else None)


@app.get("/api/projects/{pid}/zip")
def project_zip(pid: str):
    d = _project_dir(pid)
    spool = tempfile.SpooledTemporaryFile(max_size=64 * 1024 * 1024)
    with zipfile.ZipFile(spool, "w", zipfile.ZIP_DEFLATED) as z:
        for name in sorted(PROJECT_FILES - {"timeline.json"}):
            if (d / name).is_file():
                z.write(d / name, name)
    size = spool.tell()
    spool.seek(0)

    def chunks():
        try:
            while True:
                b = spool.read(1 << 20)
                if not b:
                    break
                yield b
        finally:
            spool.close()

    return StreamingResponse(chunks(), media_type="application/zip",
                             headers={"Content-Length": str(size), "Content-Disposition": f'attachment; filename="{pid}.zip"'})


@app.post("/api/projects/{pid}/rename")
async def rename_project(pid: str, request: Request):
    d = _project_dir(pid)
    title = str((await request.json()).get("title", "")).strip()[:120]
    if not title:
        raise HTTPException(400, "Give the project a title.")
    meta = read_json(d / "project.json", {})
    meta["title"] = title
    write_json(d / "project.json", meta)
    return {"ok": True, "title": title}


@app.delete("/api/projects/{pid}")
def delete_project(pid: str):
    shutil.rmtree(_project_dir(pid), ignore_errors=True)
    return {"ok": True}


@app.post("/api/projects/{pid}/open-folder")
def open_folder(pid: str, request: Request):
    _ui_only(request)
    d = _project_dir(pid)
    if os.environ.get("BOOTH_NO_OPEN"):
        return {"ok": True}
    try:
        if sys.platform.startswith("win"):
            os.startfile(str(d))                                   # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(d)])
        else:
            subprocess.Popen(["xdg-open", str(d)])
    except Exception:
        raise HTTPException(500, "Could not open the folder. It is at: " + str(d)) from None
    return {"ok": True}


# --------------------------------------------------------------------------- maintenance
@app.post("/api/cache/clear")
def clear_cache():
    freed = render.cache_clear()
    return {"freed": freed, "cache": render.cache_stats()}


@app.post("/api/engine/unload")
def unload_engine():
    if manager.busy():
        raise HTTPException(409, "A render is running.")
    engines.unload_all()
    transcribe.unload()
    return {"ok": True}


@app.post("/api/quit")
def quit_app(request: Request):
    _ui_only(request)
    cb = app.state.shutdown
    if cb:
        threading.Timer(0.3, cb).start()
    return {"ok": True}


# --------------------------------------------------------------------------- updates
@app.get("/api/update")
def update_status():
    return updater.status()


@app.post("/api/update/check")
def update_check(request: Request):
    _ui_only(request)
    return updater.check()


@app.post("/api/update/download")
def update_download(request: Request):
    _ui_only(request)
    try:
        return updater.download()
    except upd.UpdateError as e:
        raise HTTPException(400, str(e))


@app.post("/api/update/restart")
def update_restart(request: Request):
    """Close Booth with the 'restart me' code; setup/bootstrap.py swaps the staged files in and starts it again."""
    _ui_only(request)
    if not MANAGED:
        raise HTTPException(400, "This copy was not started by Start Booth.bat, so it cannot restart itself. Close it and open Start Booth.bat.")
    if not updater.status()["ready"]:
        raise HTTPException(400, "No update is ready to install.")
    if manager.busy():
        raise HTTPException(409, "A render is running. Wait for it to finish, then restart.")
    app.state.exit_code = 75
    cb = app.state.shutdown
    if cb:
        threading.Timer(0.4, cb).start()
    return {"ok": True}


# --------------------------------------------------------------------------- API access (keys, inbox, MCP)
def _ui_only(request: Request) -> None:
    """Some things only the Booth window may do, never a program holding the key."""
    if getattr(request.state, "via_key", False):
        raise HTTPException(403, "Only the Booth window can do that.")


def _launch_spec() -> dict:
    return {"command": sys.executable, "args": ["-m", "app", "mcp"],
            "env": {"BOOTH_HOME": str(ROOT), "PYTHONPATH": str(APP_DIR.parent)}}


@app.get("/api/access")
def get_access(request: Request):
    _ui_only(request)
    key = access.current()
    host = request.headers.get("host", f"127.0.0.1:{app.state.port}")
    return {"enabled": bool(key), "source": access.source(), "masked": access.mask(key), "key": key,
            "base_url": f"http://{host}", "mcp_url": f"http://{host}/mcp", "launch": _launch_spec(),
            "inbox": str(INBOX), "exports": str(EXPORTS), "python": sys.executable, "root": str(ROOT)}


@app.post("/api/access/enable")
def enable_access(request: Request):
    _ui_only(request)
    access.create(replace=False)
    return get_access(request)


@app.post("/api/access/regenerate")
def regenerate_access(request: Request):
    _ui_only(request)
    if access.source() == "environment":
        raise HTTPException(400, "The key is set by the BOOTH_API_KEY environment variable. Change it there.")
    access.create(replace=True)
    return get_access(request)


@app.post("/api/access/disable")
def disable_access(request: Request):
    _ui_only(request)
    if access.source() == "environment":
        raise HTTPException(400, "The key is set by the BOOTH_API_KEY environment variable. Remove it there.")
    access.revoke()
    return get_access(request)


INBOX_EXT = {".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".oga", ".opus", ".webm", ".mp4", ".mov", ".mkv", ".wma",
             ".aiff", ".aif", ".srt", ".vtt", ".txt"}


@app.get("/api/inbox")
def list_inbox():
    return {"folder": str(INBOX), "files": mcp.inbox_files()}


@app.post("/api/inbox")
async def put_inbox(file: UploadFile = File(...)):
    raw = (file.filename or "file").replace("\\", "/").rsplit("/", 1)[-1]
    stem, dot, ext = raw.rpartition(".")
    ext = ("." + ext.lower()) if dot else ""
    if ext not in INBOX_EXT:
        raise HTTPException(400, "Use an audio or video file, or an SRT, VTT or TXT file.")
    stem = re.sub(r"[^\w .()\-]+", "-", stem).strip(" .-")[:100] or "file"
    dest = INBOX / f"{stem}{ext}"
    n = 1
    while dest.exists():
        n += 1
        dest = INBOX / f"{stem} ({n}){ext}"
    limit = 4 * 1024 * 1024 if ext in (".srt", ".vtt", ".txt") else 600 * 1024 * 1024
    size = 0
    try:
        with dest.open("wb") as f:
            while True:
                chunk = await file.read(1 << 20)
                if not chunk:
                    break
                size += len(chunk)
                if size > limit:
                    raise HTTPException(400, "That file is too large.")
                f.write(chunk)
    except BaseException:
        dest.unlink(missing_ok=True)
        raise
    if size == 0:
        dest.unlink(missing_ok=True)
        raise HTTPException(400, "That file is empty.")
    return {"name": dest.name, "bytes": size}


EXPORT_NAME = re.compile(r"^[\w][\w.\-]{0,150}\.(mp3|wav|flac)$")


@app.get("/api/exports/{name}")
def get_export(name: str):
    if not EXPORT_NAME.match(name) or not (EXPORTS / name).is_file():
        raise HTTPException(404, "File not found.")
    mime = {"mp3": "audio/mpeg", "wav": "audio/wav", "flac": "audio/flac"}[name.rsplit(".", 1)[-1]]
    return FileResponse(EXPORTS / name, media_type=mime, filename=name)


_mcp_server = mcp.Server(manager)


@app.post("/mcp")
async def mcp_post(request: Request):
    try:
        msg = json.loads((await request.body()) or b"null")
    except ValueError:
        return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error."}}, status_code=400)
    out = await asyncio.to_thread(_mcp_server.handle, msg)
    if out is None:
        from starlette.responses import Response
        return Response(status_code=202)
    return JSONResponse(out)


@app.api_route("/mcp", methods=["GET", "DELETE"])
def mcp_other():
    raise HTTPException(405, "This server answers POST requests only.")


app.include_router(make_router(manager))


# --------------------------------------------------------------------------- UI
class _Static(StaticFiles):
    async def get_response(self, path, scope):
        r = await super().get_response(path, scope)
        r.headers["Cache-Control"] = "no-cache"
        return r


app.mount("/", _Static(directory=str(WEB_DIR), html=True), name="ui")
