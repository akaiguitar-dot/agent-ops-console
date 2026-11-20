@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Agent Ops Console - offline demo (no network, nothing is installed)
echo.
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 -I -X utf8 demo_showcase.py
) else (
  where python >nul 2>nul
  if errorlevel 1 (
    echo Python 3.11+ was not found. Install it from https://www.python.org/downloads/ and tick "Add python.exe to PATH".
  ) else (
    python -I -X utf8 demo_showcase.py
  )
)
echo.
pause
