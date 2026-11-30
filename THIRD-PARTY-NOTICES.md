# Third-party components

Booth downloads and uses the following at install time. Each keeps its own licence; see the project pages for full text. The full list of Python packages, with exact versions and hashes, is in `requirements/*.lock.txt`.

| Component | Licence | Notes |
|---|---|---|
| Kokoro-82M (hexgrad) | Apache-2.0 | default voices, downloaded from Hugging Face |
| Chatterbox (Resemble AI) | MIT | optional voice cloning; generated audio carries Resemble's built-in watermark |
| faster-whisper | MIT | speech recognition |
| CTranslate2 | MIT | inference engine used by faster-whisper |
| OpenAI Whisper model weights | MIT | downloaded on first use |
| PyAV | BSD-3-Clause | bundles FFmpeg libraries under LGPL-2.1+; FFmpeg source and licence at ffmpeg.org |
| PyTorch | BSD-3-Clause | |
| spaCy and en_core_web_sm 3.8.0 | MIT | sentence splitting |
| FastAPI, Starlette, Uvicorn, Pydantic | MIT / BSD-3-Clause | web server |
| NumPy, SciPy, soundfile | BSD-3-Clause / BSD-2-Clause | audio processing |
| Archivo typeface | SIL Open Font Licence 1.1 | bundled in `app/web/fonts` |
| docopt 0.6.2 | MIT | bundled wheel in `setup/wheels`, installed by the installer |
| PyInstaller | GPL-2.0 with a bootloader exception that allows distributing the built exe under any licence | builds Booth.exe in CI only |
| uv (Astral) | MIT or Apache-2.0 | used only by the installer |

Model and voice licences are set by their authors. You are responsible for having the right to use any voice you clone and any content you process.
