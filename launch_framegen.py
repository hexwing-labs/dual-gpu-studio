"""Clean launcher for Open Frame Gen v2 (OpenGL 4.6 GLSL)."""
import os
import subprocess
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
WORKER = BASE_DIR / "framegen_worker.py"
STATUS_FILE = BASE_DIR / "data" / "framegen_status.json"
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
    "--gpu-target", "igpu",
]
subprocess.Popen(cmd, env=env, cwd=str(BASE_DIR))
