@echo off
setlocal
cd /d "%~dp0"
title Subtitle helper - install

echo.
echo [1/4] Checking Python...
set "PY="
where py >nul 2>nul
if not errorlevel 1 set "PY=py -3"
if not defined PY (
  where python >nul 2>nul
  if not errorlevel 1 set "PY=python"
)
if not defined PY goto nopython
%PY% --version
if errorlevel 1 goto nopython

echo.
echo [2/4] Creating a private Python environment in this folder...
if not exist "venv\Scripts\python.exe" %PY% -m venv venv
if not exist "venv\Scripts\python.exe" goto novenv

echo.
echo [3/4] Installing packages. About 2 GB of downloads, this takes a while...
"venv\Scripts\python.exe" -m pip install --upgrade pip
"venv\Scripts\python.exe" -m pip install --upgrade -r requirements.txt
if errorlevel 1 goto nopip

echo.
echo [4/4] Downloading the translation model (about 2.5 GB)...
where ollama >nul 2>nul
if errorlevel 1 goto noollama
ollama pull hf.co/mlabonne/gemma-3-4b-it-abliterated-v2-GGUF:Q4_K_M
if errorlevel 1 goto noollama

echo.
echo ============================================================
echo  Install finished. Now run start.bat
echo ============================================================
pause
exit /b 0

:nopython
echo.
echo Python was not found.
echo Install Python 3.12 from https://www.python.org/downloads/
echo  (tick "Add python.exe to PATH" in the installer), then run install.bat again.
pause
exit /b 1

:novenv
echo.
echo Could not create the Python environment (venv).
pause
exit /b 1

:nopip
echo.
echo Package install failed. Check the internet connection and run install.bat again.
pause
exit /b 1

:noollama
echo.
echo Ollama is missing or the model download failed.
echo Install Ollama from https://ollama.com/download , make sure it is running,
echo then run install.bat again.
pause
exit /b 1
