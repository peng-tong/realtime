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

rem 后端由 startup.bat 独立托管，可能在桌面端退出后继续运行。
rem 隧道必须与后端同生命周期，否则下次复用后端时会出现 15432 连接被拒绝。
echo.
echo [hospital] Desktop closed. The backend and its SSH tunnel keep running.
echo            Stop the backend window first, then run:
echo            powershell -File scripts\hospital_tunnel.ps1 -Action stop
exit /b %APP_EXIT%

