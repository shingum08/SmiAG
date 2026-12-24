@echo off
cd /d "%~dp0helper"
if not exist "venv\Scripts\pythonw.exe" (
  echo Run helper\install.bat first.
  pause
  exit /b 1
)
start "" "venv\Scripts\pythonw.exe" float_subs.py %*
