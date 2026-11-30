"""Request models shared by the render pipeline and the HTTP API."""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator


class CaptionOpts(BaseModel):
    style: Literal["standard", "short", "sentence"] = "standard"
    max_chars: int = Field(42, ge=16, le=90)
    max_lines: int = Field(2, ge=1, le=3)
    formats: list[Literal["srt", "vtt", "json", "txt"]] = ["srt"]


class MusicOpts(BaseModel):
    id: Optional[str] = None
    level_db: float = Field(-20.0, ge=-40, le=-6)
    duck_db: float = Field(9.0, ge=0, le=24)
    intro: float = Field(1.5, ge=0, le=12)
    outro: float = Field(2.5, ge=0, le=12)
    fade: float = Field(1.5, ge=0, le=8)


class RenderParams(BaseModel):
    script: str = Field(..., max_length=250_000)
    title: str = Field("", max_length=120)
    voice: str = "kokoro:af_heart"
    speed: float = Field(1.0, ge=0.5, le=2.0)
    pause_scale: float = Field(1.0, ge=0.0, le=3.0)
    loudness: Optional[float] = Field(-16.0, ge=-36, le=-6)
    eq: str = "neutral"
    leveler: float = Field(0.35, ge=0.0, le=1.0)
    ceiling_db: float = Field(-1.0, ge=-6.0, le=0.0)
    formats: list[Literal["mp3", "wav", "flac"]] = ["mp3"]
    mp3_kbps: Literal[128, 160, 192, 256, 320] = 192
    wav_bits: Literal[16, 24] = 16
    captions: Optional[CaptionOpts] = None
    music: Optional[MusicOpts] = None
    target_seconds: Optional[float] = Field(None, ge=3, le=3600)
    reaction_strength: float = Field(1.0, ge=0.0, le=1.5)      # 0 switches every [reaction] tag off

    @field_validator("formats")
    @classmethod
    def _formats(cls, v):
        out = list(dict.fromkeys(v))
        if not out:
            raise ValueError("Choose at least one audio format.")
        return out


class PreviewParams(BaseModel):
    text: str = Field(..., max_length=600)
    voice: str = "kokoro:af_heart"
    speed: float = Field(1.0, ge=0.5, le=2.0)
    eq: str = "neutral"
    parts: Optional[dict[str, float]] = None       # audition an unsaved blend
    reaction_strength: float = Field(1.0, ge=0.0, le=1.5)


class BlendParams(BaseModel):
    name: str = Field(..., min_length=1, max_length=48)
    parts: dict[str, float]
    note: str = Field("", max_length=120)
    slug: str = ""


class PronEntry(BaseModel):
    from_: str = Field(..., alias="from", min_length=1, max_length=60)
    to: str = Field(..., max_length=120)
    ci: bool = False
    on: bool = True

    model_config = {"populate_by_name": True}


class PronList(BaseModel):
    entries: list[PronEntry] = Field(default_factory=list, max_length=500)
