@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Please run install.ps1 first.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" main.py --simulate %*
if errorlevel 1 pause
