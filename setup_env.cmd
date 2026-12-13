@echo off
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1
set MODELSCOPE_CACHE=%CD%\output\models
set HF_HOME=%CD%\output\huggingface
if not exist ".venv\Scripts\python.exe" py -3.10 -m venv .venv
if errorlevel 1 exit /b 1
".venv\Scripts\python.exe" -m pip install -r requirements.lock.txt
if errorlevel 1 exit /b 1
".venv\Scripts\python.exe" -m playwright install chromium --no-shell
pause