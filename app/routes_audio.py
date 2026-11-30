"""HTTP routes for the audio editor, the transcriber (audio -> SRT) and reactions."""
from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from . import audio, captions, editor, reactions, transcribe
from .config import OUTPUT
from .jobs import JobManager

MAX_AUDIO_UPLOAD = 600 * 1024 * 1024
MAX_TEXT_UPLOAD = 4 * 1024 * 1024
AUDIO_EXT = {".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".oga", ".opus", ".webm", ".mp4", ".mov", ".mkv", ".wma", ".aiff", ".aif"}
PROJECT_ID = re.compile(r"^\d{8}-\d{6}-[a-z0-9][a-z0-9-]{0,60}$")


async def _save_upload(file: UploadFile, dest_dir: Path) -> Path:
    name = file.filename or "audio"
    ext = ("." + name.rsplit(".", 1)[-1].lower()) if "." in name else ""
    if ext not in AUDIO_EXT:
        raise HTTPException(400, "Use a WAV, MP3, M4A, FLAC, OGG or video file (MP4, MOV, MKV, WEBM).")
    dest = dest_dir / f"in{ext}"
    size = 0
    with dest.open("wb") as f:
        while True:
            chunk = await file.read(1 << 20)
            if not chunk:
                break
            size += len(chunk)
            if size > MAX_AUDIO_UPLOAD:
                f.close()
                dest.unlink(missing_ok=True)
                raise HTTPException(400, "That file is too large (limit 600 MB).")
            f.write(chunk)
    if size < 200:
        dest.unlink(missing_ok=True)
        raise HTTPException(400, "That file is empty.")
    return dest


def _project_audio(pid: str) -> Path:
    if not PROJECT_ID.match(pid):
        raise HTTPException(404, "Project not found.")
    d = (OUTPUT / pid).resolve()
    if d.parent != OUTPUT.resolve() or not d.is_dir():
        raise HTTPException(404, "Project not found.")
    for n in ("voiceover.wav", "voiceover.flac", "voiceover.mp3"):
        if (d / n).exists():
            return d / n
    raise HTTPException(404, "That project has no audio file.")


class CuesBody(BaseModel):
    cues: list[dict] = Field(max_length=5000)


class ReactBody(BaseModel):
    density: str = "normal"
    use_audio: bool = True
    keep_existing: bool = False


class ResegmentBody(BaseModel):
    style: str = "standard"
    max_chars: int = Field(42, ge=12, le=90)
    max_lines: int = Field(2, ge=1, le=3)


def make_router(manager: JobManager) -> APIRouter:
    r = APIRouter()

    # ----------------------------------------------------------------- reactions
    @r.get("/api/reactions")
    def get_reactions():
        return reactions.catalog()

    # ----------------------------------------------------------------- editor
    @r.post("/api/edit")
    async def edit_open(file: Optional[UploadFile] = File(None), project_id: str = Form(""), transcript_id: str = Form(""),
                        title: str = Form("")):
        tmp: Optional[Path] = None
        try:
            if file is not None:
                from .config import EDITS
                tmp_dir = EDITS / "_incoming"
                shutil.rmtree(tmp_dir, ignore_errors=True)
                tmp_dir.mkdir(parents=True)
                tmp = await _save_upload(file, tmp_dir)
                src, name = tmp, (file.filename or "audio").rsplit(".", 1)[0]
            elif project_id:
                src = _project_audio(project_id)
                name = project_id.split("-", 2)[-1].replace("-", " ")
            elif transcript_id:
                src = transcribe.session_dir(transcript_id) / "play.mp3"
                if not src.exists():
                    raise HTTPException(404, "That transcript has no audio.")
                name = transcribe.load(transcript_id)["title"]
            else:
                raise HTTPException(400, "Choose an audio file to edit.")
            try:
                x, sr = audio.load_any(src)
            except audio.DecodeError as e:
                raise HTTPException(400, str(e)) from e
            if x.shape[1] > 2:
                x = x[:, :2]
            if len(x) / sr > 3 * 3600:
                raise HTTPException(400, "That audio is longer than 3 hours. Split it first.")
            return editor.create((title or name).strip()[:80], x, sr)
        finally:
            if tmp is not None:
                shutil.rmtree(tmp.parent, ignore_errors=True)

    @r.get("/api/edit")
    def edit_list():
        return {"sessions": editor.list_sessions()}

    @r.get("/api/edit/{sid}")
    def edit_get(sid: str):
        _, meta = editor.load_meta(sid)
        return editor.summary(meta)

    @r.post("/api/edit/{sid}/op")
    def edit_op(sid: str, op: editor.EditOp):
        return editor.apply(sid, op)

    @r.post("/api/edit/{sid}/{where}")
    def edit_move(sid: str, where: str):
        if where not in ("undo", "redo", "revert"):
            raise HTTPException(404, "Unknown action.")
        return editor.move(sid, where)

    @r.get("/api/edit/{sid}/audio")
    def edit_audio(sid: str, v: int = 0):
        path, _ = editor.current_path(sid)
        return FileResponse(path, media_type="audio/wav")

    @r.get("/api/edit/{sid}/peaks")
    def edit_peaks(sid: str, start: float = 0.0, end: float = 0.0, n: int = 1600):
        return editor.peaks(sid, start, end, n)

    @r.get("/api/edit/{sid}/export")
    def edit_export(sid: str, format: str = "mp3", kbps: int = 192):
        data, ext = editor.export_bytes(sid, format, max(64, min(320, kbps)))
        _, meta = editor.load_meta(sid)
        base = re.sub(r"[^A-Za-z0-9_-]+", "-", meta["title"]).strip("-").lower() or "edited"
        mime = {"mp3": "audio/mpeg", "wav": "audio/wav", "flac": "audio/flac"}[ext]
        return Response(data, media_type=mime, headers={"Content-Disposition": f'attachment; filename="{base}-edited.{ext}"'})

    @r.delete("/api/edit/{sid}")
    def edit_delete(sid: str):
        editor.delete(sid)
        return {"ok": True}

    # ----------------------------------------------------------------- transcribe
    @r.get("/api/transcribe/models")
    def tr_models():
        return transcribe.status()

    @r.post("/api/transcribe")
    async def tr_start(file: Optional[UploadFile] = File(None), edit_id: str = Form(""), project_id: str = Form(""),
                       model: str = Form("small.en"), language: str = Form("en"), style: str = Form("standard"),
                       max_chars: int = Form(42), max_lines: int = Form(2), title: str = Form("")):
        if model not in transcribe.MODEL_IDS:
            raise HTTPException(400, "Choose one of the listed speech models.")
        if language != "auto" and not re.fullmatch(r"[a-z]{2,3}", language):
            raise HTTPException(400, "Unknown language.")
        if language != "en" and model.endswith(".en"):
            raise HTTPException(400, "English models only transcribe English. Choose a multilingual model.")
        if style not in captions.STYLES:
            style = "standard"
        max_chars, max_lines = max(12, min(90, max_chars)), max(1, min(3, max_lines))
        if not transcribe.installed():
            raise HTTPException(400, "Transcription is not installed. Run Install.bat again to add it.")
        tid, d = transcribe.new_session_dir()
        try:
            if file is not None:
                src = await _save_upload(file, d)
                name = (file.filename or "audio").rsplit(".", 1)[0]
            elif edit_id:
                path, meta = editor.current_path(edit_id)
                src, name = d / "in.wav", meta["title"]
                shutil.copy(path, src)
            elif project_id:
                p = _project_audio(project_id)
                src, name = d / f"in{p.suffix}", project_id.split("-", 2)[-1].replace("-", " ")
                shutil.copy(p, src)
            else:
                raise HTTPException(400, "Choose an audio file to transcribe.")
        except BaseException:
            shutil.rmtree(d, ignore_errors=True)
            raise
        lang = None if language == "auto" else language
        name = (title or name).strip()

        def task(progress, cancel):
            try:
                return transcribe.run(tid, src, name, model, lang, style, max_chars, max_lines, progress, cancel)
            except BaseException:
                shutil.rmtree(d, ignore_errors=True)
                raise

        job = manager.submit_task("transcribe", name or "Transcription", task)
        return job.snapshot(manager.position(job))

    @r.post("/api/transcripts/import")
    async def tr_import(file: UploadFile = File(...)):
        data = await file.read(MAX_TEXT_UPLOAD + 1)
        if len(data) > MAX_TEXT_UPLOAD:
            raise HTTPException(400, "That file is too large for subtitles (limit 4 MB).")
        name = file.filename or "subtitles"
        if not name.lower().endswith((".srt", ".vtt")):
            raise HTTPException(400, "Use an SRT or VTT file.")
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("latin-1")
        return transcribe.import_cues(name.rsplit(".", 1)[0], captions.parse_srt(text))

    @r.get("/api/transcripts")
    def tr_list():
        return {"transcripts": transcribe.list_sessions()}

    @r.get("/api/transcripts/{tid}")
    def tr_get(tid: str):
        return transcribe.public(transcribe.load(tid))

    @r.put("/api/transcripts/{tid}/cues")
    def tr_cues(tid: str, body: CuesBody):
        return transcribe.save_cues(tid, body.cues)

    @r.post("/api/transcripts/{tid}/resegment")
    def tr_reseg(tid: str, body: ResegmentBody):
        return transcribe.resegment(tid, body.style if body.style in captions.STYLES else "standard", body.max_chars, body.max_lines)

    @r.post("/api/transcripts/{tid}/react")
    def tr_react(tid: str, body: ReactBody):
        return transcribe.react(tid, body.density if body.density in reactions.DENSITY else "normal", body.use_audio, body.keep_existing)

    @r.post("/api/transcripts/{tid}/clear-reactions")
    def tr_clear(tid: str):
        return transcribe.clear_reactions(tid)

    @r.get("/api/transcripts/{tid}/export")
    def tr_export(tid: str, fmt: str = "srt", tags: int = 1, gaps: int = 1):
        body, name, mime = transcribe.export(tid, fmt, bool(tags), bool(gaps))
        return Response(body.encode("utf-8"), media_type=mime, headers={"Content-Disposition": f'attachment; filename="{name}"'})

    @r.get("/api/transcripts/{tid}/audio")
    def tr_audio(tid: str):
        p = transcribe.session_dir(tid) / "play.mp3"
        if not p.exists():
            raise HTTPException(404, "This transcript has no audio.")
        return FileResponse(p, media_type="audio/mpeg")

    @r.delete("/api/transcripts/{tid}")
    def tr_delete(tid: str):
        transcribe.delete(tid)
        return {"ok": True}

    return r
