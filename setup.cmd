@echo off
rem Avite setup for Windows: double-click this file. No administrator rights needed.
rem It creates .venv (pinned packages), checks the model files, asks before any download,
rem and adds Start Menu shortcuts. Your data is never changed. Options: setup.cmd --help
setlocal
cd /d "%~dp0"

set "PY="
py -3.12 -c "import sys" >nul 2>&1 && set "PY=py -3.12" && goto found
py -3.13 -c "import sys" >nul 2>&1 && set "PY=py -3.13" && goto found
python -c "import sys; sys.exit(0 if sys.version_info[:2] in ((3, 12), (3, 13)) else 1)" >nul 2>&1 && set "PY=python" && goto found
goto nopython

:found
echo Using %PY%
%PY% -m install.installer %*
set "CODE=%ERRORLEVEL%"
echo.
if "%CODE%"=="0" goto done
echo Setup did not finish. Read the message above; details are in setup.log in this folder.
goto end

:nopython
echo Avite needs 64-bit Python 3.12 [recommended] or 3.13, and none was found.
echo Install it for free from https://www.python.org/downloads/
echo   or open a terminal and run:  winget install Python.Python.3.12
echo Then double-click setup.cmd again.
set "CODE=2"
goto end

:done
echo Setup finished. Start Avite from the Start Menu: Avite ^> Avite

:end
if not "%AVITE_SETUP_NO_PAUSE%"=="1" pause
exit /b %CODE%
