@echo off
cd /d "%~dp0"
where pythonw >nul 2>&1
if not errorlevel 1 (
    start "" pythonw "%~dp0auto_game_daemon.py"
) else (
    start "" /min python "%~dp0auto_game_daemon.py"
)
