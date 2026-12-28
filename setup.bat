@echo off
chcp 65001 >nul
title Dual-GPU Productivity Studio — Setup
cd /d "%~dp0"

echo ================================================
echo   Dual-GPU Productivity Studio — Universal Setup
echo   Supports Intel + NVIDIA, AMD + NVIDIA,
echo   Intel + AMD, and AMD + AMD Windows laptops/PCs
echo ================================================
echo.

where python >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python 3.10+ is required. Install from https://www.python.org/
    pause
    exit /b 1
)

echo [1/3] Installing Python packages (flask, numpy, PySide6)...
python -m pip install --upgrade flask numpy PySide6

echo.
echo [2/3] Checking FFmpeg (optional, for Dual-GPU Video Encoder)...
where ffmpeg >nul 2>&1
if errorlevel 1 (
    echo [INFO] FFmpeg not found. Install via: winget install Gyan.FFmpeg
) else (
    echo [OK] FFmpeg detected.
)

echo.
echo [3/3] Creating Windows Startup launcher for Auto-Game Daemon...
set "STARTUP=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup"
> "%STARTUP%\Dual-GPU Auto-Game Daemon.bat" (
    echo @echo off
    echo chcp 65001 ^>nul
    echo start "" pythonw "%~dp0auto_game_daemon.py"
)
echo [OK] Startup auto-launcher ready.

echo.
echo Setup complete! Run launch.bat to open Dual-GPU Productivity Studio.
pause
