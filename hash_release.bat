@echo off
chcp 65001 >nul
echo Generating SHA256 checksums for release files...
> SHA256SUMS.txt (
  if exist dist\PCRemote.exe (
    echo --- dist\PCRemote.exe ---
    certutil -hashfile dist\PCRemote.exe SHA256
  )
  if exist Output\PCRemote-Setup.exe (
    echo --- Output\PCRemote-Setup.exe ---
    certutil -hashfile Output\PCRemote-Setup.exe SHA256
  )
)
echo Done. Written to SHA256SUMS.txt
echo.
echo Optional Code Signing command (requires your EV/OV certificate):
echo   signtool sign /fd SHA256 /tr http://timestamp.digicert.com /td SHA256 /a Output\PCRemote-Setup.exe
pause
