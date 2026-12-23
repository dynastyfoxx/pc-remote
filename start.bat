@echo off
cd /d "%~dp0"
python --version >nul 2>&1
if errorlevel 1 (
  echo Python was not found. Install Python 3.10+ from python.org and tick "Add Python to PATH".
  pause
  exit /b 1
)
if not exist .deps_v5 (
  echo Installing requirements - first run only, needs internet...
  python -m pip install -r requirements.txt
  if errorlevel 1 (
    echo.
    echo INSTALL FAILED. Copy the red lines above and send them. Your Python is:
    python --version
    pause
    exit /b 1
  )
  echo ok> .deps_v5
)
python -c "import app" 2> startup_error.txt
if errorlevel 1 (
  echo.
  echo THE PROGRAM COULD NOT START. Copy this error and send it:
  echo.
  type startup_error.txt
  pause
  exit /b 1
)
del startup_error.txt >nul 2>&1
start "" pythonw app.py
