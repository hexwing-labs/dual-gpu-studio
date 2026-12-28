@echo off
title Dual-GPU Productivity Studio
cd /d "%~dp0"

set "APP_URL=http://127.0.0.1:5055"

:: Start backend silently if not already running
powershell -NoProfile -Command "try { Invoke-WebRequest -UseBasicParsing -TimeoutSec 1 '%APP_URL%/api/hardware' | Out-Null; exit 0 } catch { exit 1 }" >nul 2>&1
if errorlevel 1 (
    where pythonw >nul 2>&1
    if not errorlevel 1 (
        start "" pythonw "%~dp0app.py"
    ) else (
        start "" /min python "%~dp0app.py"
    )
    timeout /t 2 /nobreak >nul
)

:: Open in standalone desktop app window (no tabs or URL bar)
if exist "C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe" (
    start "" "C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe" --app=%APP_URL% --window-size=1280,820
) else if exist "C:\Program Files\Microsoft\Edge\Application\msedge.exe" (
    start "" "C:\Program Files\Microsoft\Edge\Application\msedge.exe" --app=%APP_URL% --window-size=1280,820
) else if exist "C:\Program Files\Google\Chrome\Application\chrome.exe" (
    start "" "C:\Program Files\Google\Chrome\Application\chrome.exe" --app=%APP_URL% --window-size=1280,820
) else (
    start "" "%APP_URL%"
)
