@echo off
rem Opens Orchestra Personnel in its own window (runs from source with Python).
cd /d "%~dp0"
if not exist .venv\Scripts\pythonw.exe (
  echo Setting up for the first time...
  python -m venv .venv || goto :err
  .venv\Scripts\python.exe -m pip install -r requirements.txt || goto :err
)
start "" .venv\Scripts\pythonw.exe desktop.py
exit /b
:err
echo Setup failed. Is Python 3.11+ installed?
pause
