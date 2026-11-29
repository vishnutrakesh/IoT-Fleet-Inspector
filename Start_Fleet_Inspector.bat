@echo off
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" goto install
set "FLEET_BOOTSTRAP="
py -3.12 -V >nul 2>&1 && set "FLEET_BOOTSTRAP=py -3.12"
if not defined FLEET_BOOTSTRAP (
    py -3.11 -V >nul 2>&1 && set "FLEET_BOOTSTRAP=py -3.11"
)
if not defined FLEET_BOOTSTRAP (
    python -c "import sys;sys.exit(sys.version_info[:2] not in [(3,11),(3,12)])" >nul 2>&1 && set "FLEET_BOOTSTRAP=python"
)
if not defined FLEET_BOOTSTRAP (
    echo Install Python 3.12 or 3.11 for Windows, then run this file again.
    pause
    exit /b 1
)
%FLEET_BOOTSTRAP% -m venv ".venv" || goto failed
:install
".venv\Scripts\python.exe" -m pip --disable-pip-version-check install -r requirements.txt || goto failed
".venv\Scripts\python.exe" run.py
if errorlevel 1 goto failed
exit /b 0
:failed
echo Fleet Inspector could not start. Read the error above, then see README.md.
pause
exit /b 1
