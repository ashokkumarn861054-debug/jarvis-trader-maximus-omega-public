@echo off
rem Double-click this file to go back to a backup that APEX-QUANTUM made by itself. Close APEX-QUANTUM first.
cd /d "%~dp0"

if not exist start.bat (
  echo Unpack the whole zip file first: right-click it and choose "Extract All".
  echo Then double-click restore-backup.bat in the new folder.
  pause
  exit /b 2
)

call start.bat --restore
exit /b %errorlevel%
