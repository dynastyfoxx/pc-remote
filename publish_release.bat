@echo off
chcp 65001 >nul
cd /d "%~dp0"
set /p VER=Enter BridgeOne version (example 6.0): 
if "%VER%"=="" (
  echo Version cannot be empty.
  pause
  exit /b 1
)
git add .
git commit -m "BridgeOne v%VER%"
git tag -f v%VER%
git push -f origin main
git push -f origin v%VER%
echo.
echo Done! GitHub Actions is building BridgeOne.exe and BridgeOne-macOS.dmg.
echo Open: https://github.com/dynastyfoxx/pc-remote/actions
pause
