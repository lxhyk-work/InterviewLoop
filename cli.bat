@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

if not exist ".venv\Scripts\python.exe" (
  echo [ERROR] Run start.bat first to install dependencies.
  pause
  exit /b 1
)

".venv\Scripts\python.exe" -m app.cli %*
if errorlevel 1 pause
endlocal
