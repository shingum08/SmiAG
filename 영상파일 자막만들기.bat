@echo off
cd /d "%~dp0helper"
title SmiAG - subtitles for video files
chcp 65001 >nul
set PYTHONUTF8=1
if not exist "venv\Scripts\python.exe" (
  echo Run helper\install.bat first.
  pause
  exit /b 1
)
"venv\Scripts\python.exe" file_subs.py %*
echo.
pause
