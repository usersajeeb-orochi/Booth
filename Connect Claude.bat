@echo off
title Connect Claude to Booth
cd /d "%~dp0"
if not exist "runtime\venv\Scripts\python.exe" (
  echo Booth is not installed yet. Double-click Install.bat first.
  pause
  exit /b 1
)
set "BOOTH_HOME=%~dp0"
"runtime\venv\Scripts\python.exe" -m app connect --claude-desktop
echo.
pause
