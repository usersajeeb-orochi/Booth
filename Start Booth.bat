@echo off
title Booth
cd /d "%~dp0"
if not exist "runtime\venv\Scripts\python.exe" (
  echo Booth is not installed yet. Double-click Install.bat first.
  pause
  exit /b 1
)
set "HF_HUB_DISABLE_TELEMETRY=1"
rem bootstrap.py applies a downloaded update before starting, and restarts Booth when an update asks for it.
"runtime\venv\Scripts\python.exe" "setup\bootstrap.py" run
if errorlevel 1 pause
