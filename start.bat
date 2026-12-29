@echo off
rem Double-click this file to start JARVIS TRADER. Close the window to stop it.
title JARVIS TRADER
cd /d "%~dp0"
set "PYTHONUTF8=1"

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
echo Python 3.11 or newer is not installed.
echo Get it from https://www.python.org/downloads/ and tick "Add python.exe to PATH" while installing.
echo Then double-click this file again.
pause
exit /b 2

:finished
set "RESULT=%errorlevel%"
if not "%RESULT%"=="0" pause
exit /b %RESULT%
