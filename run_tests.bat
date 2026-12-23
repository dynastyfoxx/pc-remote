@echo off
chcp 65001 >nul
echo Running PC Remote permission & server tests...
python -m unittest discover -s tests -v
if errorlevel 1 (
  echo.
  echo [FAIL] Tests failed. Do NOT release!
  pause
  exit /b 1
)
echo.
echo [PASS] All tests passed.
pause
