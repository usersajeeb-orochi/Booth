# Changelog

## 2.2.0
- Booth.exe: one file that sets Booth up on first run and starts it afterwards.
- Automatic updates: Booth checks GitHub for a new version, downloads it in the background, and installs it when you press "Restart and update". Each download is checked against a checksum first, and if the new version fails to start, Booth goes back to the old one by itself.
- New Settings > Updates panel and an "update ready" bar. Updates can be turned off.
- Start Booth.bat now starts Booth through setup\bootstrap.py (needed to apply updates).

## 2.1.0
- Connect Claude: API key, Claude Desktop and Claude Code setup, tool endpoint at /mcp.
- Installer: ready-made Windows packages only (no compiler needed).

## 2.0.0
- Audio editor, subtitles from audio (Transcribe), reaction tags, music beds, pronunciation lists.
