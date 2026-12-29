@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Please run install.ps1 first.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" main.py --simulate --calibration "calibrations\TEST_ONLY_七路模拟_CH1禁用.json" %*
if errorlevel 1 pause
