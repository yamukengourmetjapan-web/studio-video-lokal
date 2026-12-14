@echo off
setlocal
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0windows_bootstrap.ps1" -Mode Start
set "STUDIO_EXIT=%ERRORLEVEL%"
if errorlevel 1 (
    echo.
    echo Studio belum berhasil dibuka. Baca pesan di atas.
)
echo.
pause
exit /b %STUDIO_EXIT%
