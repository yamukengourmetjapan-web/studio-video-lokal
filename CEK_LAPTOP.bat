@echo off
setlocal
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0windows_bootstrap.ps1" -Mode Check
set "STUDIO_EXIT=%ERRORLEVEL%"
echo.
echo Jika pemeriksaan selesai, lihat file CEK_LAPTOP.json di folder ini.
pause
exit /b %STUDIO_EXIT%
