@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

set "HF_HUB_DISABLE_SYMLINKS_WARNING=1"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

where python >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Python not found. Install Python 3.10+ first:
  echo         https://www.python.org/downloads/windows/
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo [1/3] Creating virtual environment...
  python -m venv .venv
  if errorlevel 1 (
    echo [ERROR] Failed to create virtual environment.
    pause
    exit /b 1
  )
)

set "VPY=.venv\Scripts\python.exe"

if not exist ".venv\.deps_ok" (
  echo [2/3] First run: installing dependencies, this may take a few minutes...
  "%VPY%" -m pip install --upgrade pip
  "%VPY%" -m pip install -r requirements.txt
  if errorlevel 1 (
    echo [ERROR] Dependency installation failed. Check network or proxy.
    pause
    exit /b 1
  )
  echo ok> ".venv\.deps_ok"
) else (
  echo [2/3] Dependencies already installed.
)

echo [3/3] Starting interview assistant...
"%VPY%" -m app.main
if errorlevel 1 pause
endlocal
