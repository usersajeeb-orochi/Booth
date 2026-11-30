@echo off
title Booth
cd /d "%~dp0"
if not exist "runtime\venv\Scripts\python.exe" (
  echo Booth is not installed yet. Double-click Install.bat first.
  pause
  exit /b 1
)
set "HF_HUB_DISABLE_TELEMETRY=1"
"runtime\venv\Scripts\python.exe" -m app
if errorlevel 1 pause
