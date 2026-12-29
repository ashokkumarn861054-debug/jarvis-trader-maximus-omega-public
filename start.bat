@echo off
rem Double-click this file to start JARVIS TRADER. Close the window to stop it.
title JARVIS TRADER
cd /d "%~dp0"
set "PYTHONUTF8=1"

if not exist start.py (
  echo Unpack the whole zip file first: right-click it and choose "Extract All".
  echo Then double-click start.bat in the new folder.
  pause
  exit /b 2
)

echo Starting JARVIS TRADER. If Windows has to fetch Python first, this takes a few minutes.
py -3 -c "import sys; sys.exit(sys.version_info < (3, 11))" >nul 2>nul
if not errorlevel 1 (
  py -3 start.py %*
  goto finished
)
python -c "import sys; sys.exit(sys.version_info < (3, 11))" >nul 2>nul
if not errorlevel 1 (
  python start.py %*
  goto finished
)
echo.
echo Python 3.11 or newer is missing. Install it from https://www.python.org/downloads/
echo Then double-click this file again.
start "" https://www.python.org/downloads/
pause
exit /b 2

:finished
set "RESULT=%errorlevel%"
if not "%RESULT%"=="0" pause
exit /b %RESULT%
