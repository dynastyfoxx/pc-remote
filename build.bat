@echo off
cd /d "%~dp0"
python --version >nul 2>&1
if errorlevel 1 (
  echo Python was not found. Install Python 3.10+ from python.org and tick "Add Python to PATH".
  pause
  exit /b 1
)
python -m pip install -r requirements.txt pyinstaller
if errorlevel 1 (
  echo.
  echo INSTALL FAILED. Copy the red lines above and send them. Your Python is:
  python --version
  pause
  exit /b 1
)
python -c "import app" 2> startup_error.txt
if errorlevel 1 (
  echo.
  echo THE PROGRAM HAS AN ERROR BEFORE BUILDING. Copy this and send it:
  type startup_error.txt
  pause
  exit /b 1
)
del startup_error.txt >nul 2>&1
python -m PyInstaller --noconsole --onefile --clean --name BridgeOne --icon icon.ico --add-data "icon.ico;." --add-data "icon.png;." --add-data "index.html;." --add-data "PRIVACY.md;." --add-data "CHANGELOG.json;." --add-data "SECURITY.md;." --hidden-import pystray._win32 --collect-all soundcard --collect-all pycaw --collect-all comtypes app.py
echo.
if exist dist\BridgeOne.exe (
  echo Done: dist\BridgeOne.exe
) else (
  echo BUILD FAILED - copy the red error lines above and send them.
)
pause
