@echo off
rem Remove auto-start and firewall rule (data is kept)
cd /d "%~dp0"
fltmc >nul 2>&1 || (
  echo Requesting administrator rights...
  powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)
cd /d "%~dp0"
title Test Request Form
if not exist "%~dp0python\python.exe" (
  echo [!!] python folder not found. Please extract the whole ZIP first, then run this file.
  pause
  exit /b 1
)
"%~dp0python\python.exe" "%~dp0app\setup.py" --uninstall
echo.
pause
