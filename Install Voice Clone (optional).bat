@echo off
title Booth voice clone setup
cd /d "%~dp0"
echo This adds the voice cloning engine (about 2 GB more). Press Ctrl+C to cancel.
pause
powershell -NoProfile -ExecutionPolicy Bypass -File "setup\install.ps1" -Clone
if errorlevel 1 ( echo. & echo Setup did not finish. & pause & exit /b 1 )
echo.
pause
