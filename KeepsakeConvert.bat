@echo off
cd /d "%~dp0"
if not exist "runtime\pythonw.exe" (
  echo KeepsakeConvert is not set up yet.
  echo Right-click setup.ps1 and choose "Run with PowerShell", then try again.
  pause
  exit /b 1
)
start "" "runtime\pythonw.exe" -B -m keepsakeconvert
