@echo off
cd /d "%~dp0"
title Subtitle helper
chcp 65001 >nul
set PYTHONUTF8=1
if not exist "venv\Scripts\python.exe" (
  echo Run install.bat first.
  pause
  exit /b 1
)
"venv\Scripts\python.exe" server.py
echo.
echo The helper stopped.
pause
