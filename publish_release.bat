@echo off
chcp 65001 >nul
cd /d "%~dp0"
set /p VER=Enter version (example 5.0.2): 
if "%VER%"=="" (
  echo Version cannot be empty.
  pause
  exit /b 1
)
git add .
git commit -m "PC Remote v%VER%"
git tag -f v%VER%
git push origin main
git push -f origin v%VER%
echo.
echo Done! GitHub Actions is now building Windows (.exe) and macOS (.dmg).
echo Open: https://github.com/dynastyfoxx/pc-remote/actions
pause
