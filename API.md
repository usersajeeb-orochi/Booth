# Booth API and Claude connection

Booth can be used by programs, including Claude, through an API key. It is **off until you turn it on** (Settings → Connect Claude, or `Connect Claude.bat`). Everything stays on your computer.

## 1. Connect Claude

**Claude Desktop (easiest).** Double-click `Connect Claude.bat`, then quit Claude Desktop completely and open it again. It adds Booth to Claude Desktop's config (a backup of your original is kept next to it) and creates the key. Booth starts by itself when Claude first uses it.

**Claude Code.** Run once in a terminal (Settings → Connect Claude shows the exact line for your folder):

```
claude mcp add booth -e BOOTH_HOME="E:\Booth" -e PYTHONPATH="E:\Booth" -- "E:\Booth\runtime\venv\Scripts\python.exe" -m app mcp
```

Or, with Booth already running: `claude mcp add --transport http booth http://127.0.0.1:7861/mcp --header "Authorization: Bearer <your key>"`.

**claude.ai in a browser** cannot reach a program on your computer, so it does not work with Booth.

### What Claude can do

| Tool | What it does |
|---|---|
| `booth_status` | Version, whether models are ready, inbox and exports folders |
| `list_voices`, `reaction_tags` | Voices; the tag list and how to use it |
| `speak` | Script → MP3/WAV/FLAC, with reaction tags and optional SRT |
| `get_job` | Wait for a long render or transcription |
| `list_projects` | Recent voiceovers |
| `transcribe_audio` | Recording → SRT, optionally with reaction tags added |
| `get_transcript` | A finished transcript as srt, vtt, txt, json or a Booth script |
| `add_reactions` | Add reaction tags to SRT/VTT text or a file (no audio needed) |
| `edit_audio` | Trim, cut, fade, gain, normalise, tone, denoise, speed, remove pauses, etc. |

Files go through two folders in the Booth folder: put audio in `inbox\` and refer to it by name (for example `interview.mp3`); edited audio is saved in `exports\`; voiceovers are in `output\`. Claude can only read files from the inbox, never from elsewhere on your computer.

Example requests: "Speak this script in a calm voice with [sigh] where it fits, then give me the MP3 path." · "Transcribe interview.mp3 and add reactions." · "Take interview.mp3, remove long pauses, normalise to -16 LUFS and save it as MP3."

## 2. The HTTP API

Send the key as `Authorization: Bearer <key>` (or `X-API-Key: <key>`). With a valid key a request may come from any host name, so Booth can sit behind a tunnel or on your network (`python -m app serve --host 0.0.0.0` makes it listen beyond this computer, and creates a key if there is none). Without a key, only the Booth window itself can use the API.

```
curl -H "Authorization: Bearer $KEY" http://127.0.0.1:7861/api/voices
curl -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
     -d '{"script":"Hello. [sigh] Well.","voice":"kokoro:af_heart"}' http://127.0.0.1:7861/api/jobs
curl -H "Authorization: Bearer $KEY" -F "file=@interview.mp3" http://127.0.0.1:7861/api/inbox
```

Main endpoints (JSON; errors are `{"error": "..."}`):

| Method and path | Purpose |
|---|---|
| `GET /api/status`, `/api/voices`, `/api/reactions` | State, voices, reaction tag catalogue |
| `POST /api/jobs` | Start a render (body: the Studio settings, e.g. `script`, `voice`, `speed`, `reaction_strength`, `formats`) |
| `GET /api/jobs/{id}` · `/events` (SSE) · `POST /cancel` | Progress, live stream, cancel |
| `GET /api/projects` · `/{id}` · `/{id}/file/{name}` · `/{id}/zip` | Finished voiceovers and their files |
| `POST /api/inbox` · `GET /api/inbox` | Upload or list files Claude can use |
| `GET /api/exports/{name}` | Download an edited file |
| `POST /api/transcribe` | Upload audio, start a transcription job |
| `GET /api/transcripts/{id}` · `/export?fmt=srt` · `POST /react` | Read, export, add reactions |
| `POST /api/edit` · `/api/edit/{id}/op` · `GET /api/edit/{id}/export` | Editor sessions |
| `POST /mcp` | The Claude tool endpoint (JSON-RPC, key required) |

A key cannot change or reveal itself, stop Booth, or open folders: those are for the Booth window only.

## 3. Key safety

- The key is stored in `data\api_key.json`, or set it with the `BOOTH_API_KEY` environment variable (16+ characters).
- `python -m app key` shows it, `--new` replaces it, `--off` turns API access off.
- Anyone with the key can use your voices and the inbox/exports files. Booth refuses guesses (12 wrong tries a minute per address), but keep the key private and do not post it.
- If you expose Booth to a network, put it behind HTTPS (a tunnel or reverse proxy): the key travels in a header.
