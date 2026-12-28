"""
Auto-Game Background Daemon for Dual-GPU Productivity Studio
------------------------------------------------------------
Runs silently in the background (pythonw) with zero browser or UI needed.
  - Watches for any game starting (Steam, Epic, Riot, Xbox, EA, Ubisoft, Battle.net,
    plus known game executables).
  - When a game starts: automatically launches Open Frame Gen v2 in borderless
    click-through OVERLAY mode with a top-left HUD showing generated FPS (+XX FPS).
  - When the game closes: automatically stops Frame Gen cleanly so desktop stays 0% load.
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(exist_ok=True)
WORKER = BASE_DIR / "framegen_worker.py"
STOP_FLAG = DATA_DIR / "framegen_stop.flag"
STATUS_FILE = DATA_DIR / "framegen_status.json"
DAEMON_STATUS = DATA_DIR / "auto_daemon_status.json"

NO_WINDOW = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0

KNOWN_GAMES = {
    "valorant-win64-shipping.exe",
    "cs2.exe",
    "gta5.exe",
    "cyberpunk2077.exe",
    "eldenring.exe",
    "fortniteclient-win64-shipping.exe",
    "cod.exe",
    "overwatch.exe",
    "apex.exe",
    "r5apex.exe",
    "minecraft.windows.exe",
    "javaw.exe",
    "dota2.exe",
    "rocketleague.exe",
    "rdr2.exe",
    "witcher3.exe",
    "bg3.exe",
    "bg3_dx11.exe",
    "starfield.exe",
    "helldivers2.exe",
    "palworld-win64-shipping.exe",
}

GAME_FOLDER_MARKERS = (
    "\\steamapps\\common\\",
    "\\epic games\\",
    "\\riot games\\",
    "\\xboxgames\\",
    "\\battle.net\\",
    "\\ubisoft game launcher\\",
    "\\ea games\\",
    "\\games\\",
)

SKIP_EXES = (
    "crashhandler",
    "launcher",
    "helper",
    "webhelper",
    "updater",
    "installer",
    "redist",
    "vc_redist",
    "wallpaper",
    "overlay",
    "steam.exe",
    "epicgameslauncher.exe",
    "quicksfv",
    "rapidcrc",
    "language selector",
    "adventure guide",
    "artbook",
    "bb-probe",
    "bb-gpu-capabilities",
    "start_protected_game",
)


def find_running_game() -> Optional[str]:
    script = (
        "Get-Process | Where-Object { $_.Path -and $_.Path -like '*.exe' } | "
        "Select-Object -ExpandProperty Path -Unique | ConvertTo-Json -Compress"
    )
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            timeout=6,
            creationflags=NO_WINDOW,
            encoding="utf-8",
            errors="replace",
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return None
        paths = json.loads(proc.stdout)
        if isinstance(paths, str):
            paths = [paths]
        for p in paths:
            low = str(p).lower()
            name = Path(p).name.lower()
            if any(skip in name for skip in SKIP_EXES):
                continue
            if name in KNOWN_GAMES:
                return Path(p).name
            if any(m in low for m in GAME_FOLDER_MARKERS):
                return Path(p).name
    except Exception:
        pass
    return None


def write_daemon_status(active_game: Optional[str], fg_running: bool) -> None:
    try:
        DAEMON_STATUS.write_text(
            json.dumps(
                {
                    "daemon_running": True,
                    "pid": os.getpid(),
                    "active_game": active_game,
                    "framegen_running": fg_running,
                    "updated_at": time.time(),
                }
            ),
            encoding="utf-8",
        )
    except Exception:
        pass


def main() -> None:
    fg_proc: Optional[subprocess.Popen] = None
    last_game: Optional[str] = None

    while True:
        game = find_running_game()
        is_fg_alive = fg_proc is not None and fg_proc.poll() is None

        if game and not is_fg_alive:
            # Game started! Launch Open Frame Gen v2 click-through overlay with top-left HUD
            if STOP_FLAG.exists():
                STOP_FLAG.unlink(missing_ok=True)
            if STATUS_FILE.exists():
                STATUS_FILE.unlink(missing_ok=True)
            env = os.environ.copy()
            env["SHIM_MCCOMPAT"] = "0x800000000"  # Route OpenGL shader to Intel UHD iGPU
            cmd = [
                sys.executable,
                str(WORKER),
                "--mode", "adaptive",
                "--scale", "1.0",
                "--sharpen", "0.25",
                "--target-fps", "60",
                "--display-mode", "overlay",
                "--gpu-target", "igpu",
            ]
            try:
                fg_proc = subprocess.Popen(cmd, env=env, cwd=str(BASE_DIR), creationflags=NO_WINDOW)
                last_game = game
            except Exception:
                fg_proc = None

        elif not game and is_fg_alive:
            # Game closed! Stop overlay cleanly
            try:
                STOP_FLAG.write_text("stop", encoding="utf-8")
                fg_proc.wait(timeout=3.0)
            except Exception:
                try:
                    fg_proc.terminate()
                except Exception:
                    pass
            fg_proc = None
            last_game = None

        write_daemon_status(last_game if (fg_proc and fg_proc.poll() is None) else game, bool(fg_proc and fg_proc.poll() is None))
        time.sleep(3.0)


if __name__ == "__main__":
    main()
