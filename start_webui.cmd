@echo off
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1
set MODELSCOPE_CACHE=%CD%\output\models
set HF_HOME=%CD%\output\huggingface
set PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION=python
if not exist ".venv\Scripts\python.exe" (
  echo Python environment missing. Run setup_env.cmd first.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" webui\server.py %*
pause