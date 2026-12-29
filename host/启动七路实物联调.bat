@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Please run install.ps1 first.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" main.py --real --calibration "calibrations\REAL_TRIAL_实物可用通道重建.json" %*
if errorlevel 1 pause
