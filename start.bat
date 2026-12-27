@echo off
cd /d "%~dp0"
if exist ".venv\ready" goto run
echo First start: installing components, please wait...
python -m venv .venv || goto fail
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt || goto fail
echo ok> ".venv\ready"
:run
start "" ".venv\Scripts\pythonw.exe" "%~dp0ascii_video.py"
exit /b 0
:fail
echo.
echo Setup failed. Install Python 3.10+ from python.org (tick "Add to PATH") and try again.
pause
exit /b 1
