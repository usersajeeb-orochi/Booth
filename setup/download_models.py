"""Pre-download speech models so Booth works offline from the first launch.

    python setup/download_models.py --kokoro
    python setup/download_models.py --whisper small.en
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("BOOTH_HOME", str(ROOT))


def kokoro() -> None:
    from huggingface_hub import snapshot_download
    from app.config import MODELS
    print("Downloading the default voices (Kokoro-82M, about 330 MB)...", flush=True)
    snapshot_download("hexgrad/Kokoro-82M", allow_patterns=["config.json", "kokoro-v1_0.pth", "voices/*.pt"], cache_dir=str(MODELS / "hub"))


def whisper(name: str) -> None:
    from faster_whisper.utils import download_model
    from app.config import MODELS
    print(f"Downloading the speech recognition model {name}...", flush=True)
    download_model(name, cache_dir=str(MODELS / "whisper"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--kokoro", action="store_true")
    ap.add_argument("--whisper", action="append", default=[], metavar="MODEL")
    a = ap.parse_args()
    try:
        if a.kokoro:
            kokoro()
        for m in a.whisper:
            whisper(m)
    except Exception as e:  # network down, disk full, ...
        print(f"\nCould not download: {e}\nBooth will try again the first time you need it.", file=sys.stderr)
        return 1
    print("Done.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
