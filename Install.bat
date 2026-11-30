@echo off
title Booth setup
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "setup\install.ps1" -Speech
if errorlevel 1 ( echo. & echo Setup did not finish. & pause & exit /b 1 )
echo.
pause
