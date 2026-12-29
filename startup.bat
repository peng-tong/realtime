@echo off
setlocal EnableExtensions
title Realtime Voice Assistant Launcher
cd /d "%~dp0"
set "UV_LINK_MODE=copy"

rem One-click development launcher: check uv, create .env, start backend, open desktop.
echo.
echo ==========================================
echo   Realtime Voice Assistant
echo ==========================================
echo.

rem uv supplies both dependency synchronization and project entry points.
where uv >nul 2>nul
if errorlevel 1 (
    echo [ERROR] uv is not installed or not in PATH.
    echo         Install guide: https://docs.astral.sh/uv/getting-started/installation/
    echo.
    pause
    exit /b 1
)

rem Keep local credentials out of version control by creating .env on first run.
if not exist ".env" (
    if not exist ".env.example" (
        echo [ERROR] Missing .env and .env.example.
        echo.
        pause
        exit /b 1
    )
    copy /y ".env.example" ".env" >nul
    echo [INFO] Created .env from .env.example.
)

rem Allow the API key to come from either the current shell or .env.
if not defined DASHSCOPE_API_KEY (
    for /f "usebackq tokens=1,* delims==" %%A in (`findstr /b /c:"DASHSCOPE_API_KEY=" ".env" 2^>nul`) do (
        set "DASHSCOPE_API_KEY=%%B"
    )
)

if not defined DASHSCOPE_API_KEY (
    echo [WARN] DASHSCOPE_API_KEY is empty.
    echo        Edit: %~dp0.env
    echo        The desktop will still start, but it will show "API key not configured".
    echo        After editing, close the backend window and run this script again.
    echo.
)

rem Step 1: install the locked dependency set into the local virtual environment.
echo [1/3] Syncing Python dependencies...
call uv sync
if errorlevel 1 (
    echo.
    echo [ERROR] uv sync failed. See the error output above.
    pause
    exit /b 1
)

rem Step 2: reuse a healthy backend on port 8000, otherwise start it minimized.
echo [2/3] Checking backend...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ProgressPreference='SilentlyContinue'; try { $r = Invoke-WebRequest -UseBasicParsing -TimeoutSec 2 'http://127.0.0.1:8000/api/health'; if ($r.StatusCode -eq 200) { exit 0 } } catch { }; exit 1" >nul 2>nul
if not errorlevel 1 goto backend_ready

echo       Backend is not running. Starting it...
start "Realtime Assistant Backend" /min /d "%~dp0" cmd /k "uv run realtime-server"

rem Poll for at most 20 seconds while Uvicorn imports modules and binds the port.
set /a BACKEND_TRIES=0
:wait_backend
timeout /t 1 /nobreak >nul
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ProgressPreference='SilentlyContinue'; try { $r = Invoke-WebRequest -UseBasicParsing -TimeoutSec 2 'http://127.0.0.1:8000/api/health'; if ($r.StatusCode -eq 200) { exit 0 } } catch { }; exit 1" >nul 2>nul
if not errorlevel 1 goto backend_ready
set /a BACKEND_TRIES+=1
if %BACKEND_TRIES% lss 20 goto wait_backend

echo.
echo [ERROR] Backend did not become ready within 20 seconds.
echo         Check the minimized "Realtime Assistant Backend" window.
echo.
pause
exit /b 1

:backend_ready
echo       Backend ready: http://127.0.0.1:8000

rem Step 3: run the desktop in this window; the backend stays in its own console.
echo [3/3] Starting desktop...
echo.
call uv run realtime-desktop
if errorlevel 1 (
    echo.
    echo [ERROR] Desktop exited with an error. See the error output above.
    pause
    exit /b 1
)

echo.
echo Desktop closed.
echo The backend is still running in the minimized "Realtime Assistant Backend" window.
echo Close that window to stop the backend.
echo.
endlocal
exit /b 0
