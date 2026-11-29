@echo off
rem Start the Avite desktop window without a console (after setup.cmd).
if not exist "%~dp0.venv\Scripts\pythonw.exe" (
  echo Avite is not set up yet. Double-click setup.cmd first.
  pause
  exit /b 1
)
start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0app.py" --gui --ai
