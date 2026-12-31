@echo off
rem Double-click this file to show the hologram on your desktop. Start APEX-QUANTUM itself with start.bat.
cd /d "%~dp0"

if not exist start.bat (
  echo Unpack the whole zip file first: right-click it and choose "Extract All".
  echo Then double-click companion.bat in the new folder.
  pause
  exit /b 2
)

call start.bat --companion
exit /b %errorlevel%
