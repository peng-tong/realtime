@echo off
setlocal EnableExtensions
cd /d "%~dp0"

echo [hospital] Opening SSH tunnel to the remote pgvector database...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\hospital_tunnel.ps1" -Action start
if errorlevel 1 (
    echo [ERROR] Cannot open the hospital database tunnel.
    pause
    exit /b 1
)

call "%~dp0startup.bat"
set "APP_EXIT=%ERRORLEVEL%"

echo [hospital] Closing SSH tunnel...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\hospital_tunnel.ps1" -Action stop >nul
exit /b %APP_EXIT%

