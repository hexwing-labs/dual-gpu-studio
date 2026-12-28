"""
Dual-GPU Productivity Studio
----------------------------
Utilizes both the discrete GPU (NVIDIA GeForce RTX 4060 Laptop GPU) and
integrated GPU (Intel UHD Graphics) on Windows 11 for:
  1. Live dual-GPU telemetry (utilization, memory, temp, power, engines, processes)
  2. Smart Windows per-app GPU routing via HKCU UserGpuPreferences
  3. Parallel dual-GPU batch media encoding via FFmpeg (NVENC + Intel QuickSync)
"""

import collections
import ctypes
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import winreg
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from flask import Flask, jsonify, request, send_from_directory

APP_VERSION = "3.0.0"
BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(exist_ok=True)
BACKUP_FILE = DATA_DIR / "gpu_prefs_backup.json"
PROFILE_FILE = DATA_DIR / "profile_config.json"
FG_STATUS_FILE = DATA_DIR / "framegen_status.json"
FG_STOP_FLAG = DATA_DIR / "framegen_stop.flag"
FG_WORKER_SCRIPT = BASE_DIR / "framegen_worker.py"
FG_HOST_EXE = BASE_DIR / "bin" / "framegen_host.exe"
DAEMON_SCRIPT = BASE_DIR / "auto_game_daemon.py"
DAEMON_STATUS_FILE = DATA_DIR / "auto_daemon_status.json"

REG_PATH = r"Software\Microsoft\DirectX\UserGpuPreferences"
VIDEO_EXTS = {".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v", ".ts", ".flv"}

# Known heavy games / 3D / CAD / AI apps that should ALWAYS get RTX 4060 (dGPU)
HEAVY_DGPU_EXES = {
    "blender.exe",
    "unrealengine.exe",
    "ue4editor.exe",
    "unrealeditor.exe",
    "unity.exe",
    "sldworks.exe",
    "acad.exe",
    "fusion360.exe",
    "resolve.exe",
    "afterfx.exe",
    "premiere.exe",
    "adobe premiere pro.exe",
    "photoshop.exe",
    "kicad.exe",
    "pcbnew.exe",
    "ollama.exe",
    "lm studio.exe",
    "python.exe",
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

# Apps that benefit from staying on the iGPU so the dGPU stays free for heavy work
LIGHT_PRODUCTIVITY_EXES = {
    "chrome.exe",
    "msedge.exe",
    "brave.exe",
    "firefox.exe",
    "opera.exe",
    "vivaldi.exe",
    "discord.exe",
    "slack.exe",
    "teams.exe",
    "ms-teams.exe",
    "spotify.exe",
    "code.exe",
    "notion.exe",
    "obsidian.exe",
    "telegram.exe",
    "whatsapp.exe",
    "zoom.exe",
    "vlc.exe",
    "wmplayer.exe",
    "notepad.exe",
    "windowsterminal.exe",
    "explorer.exe",
    "armourycratekeycontrol.exe",
    "asus_framework.exe",
    "steamwebhelper.exe",
    "epicgameslauncher.exe",
    "wallpaper64.exe",
    "wallpaper32.exe",
}

app = Flask(__name__, static_folder=str(STATIC_DIR), static_url_path="")

# ---------------------------------------------------------------------------
# Subprocess helper (hides console windows on Windows)
# ---------------------------------------------------------------------------
NO_WINDOW = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


def run_cmd(cmd: List[str], timeout: int = 12) -> Tuple[int, str, str]:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            creationflags=NO_WINDOW,
            encoding="utf-8",
            errors="replace",
        )
        return proc.returncode, proc.stdout or "", proc.stderr or ""
    except subprocess.TimeoutExpired:
        return -1, "", "Command timed out"
    except Exception as exc:
        return -1, "", str(exc)


def get_ram_usage() -> Dict[str, float]:
    """Zero-overhead Windows RAM query via GlobalMemoryStatusEx."""
    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_ulong),
            ("dwMemoryLoad", ctypes.c_ulong),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]
    try:
        stat = MEMORYSTATUSEX()
        stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat))
        total_gb = stat.ullTotalPhys / (1024 ** 3)
        used_gb = (stat.ullTotalPhys - stat.ullAvailPhys) / (1024 ** 3)
        return {
            "used_gb": round(used_gb, 1),
            "total_gb": round(total_gb, 1),
            "pct": float(stat.dwMemoryLoad),
        }
    except Exception:
        return {"used_gb": 0.0, "total_gb": 0.0, "pct": 0.0}


def get_thermal_status(temp_c: float) -> str:
    if temp_c <= 0:
        return "N/A"
    if temp_c >= 83:
        return "Hot"
    if temp_c >= 70:
        return "Warm"
    return "Cool"


def run_ps(script: str, timeout: int = 12) -> Tuple[int, str, str]:
    return run_cmd(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        timeout=timeout,
    )


# ---------------------------------------------------------------------------
# Hardware Discovery (Adapters, FFmpeg Encoders)
# ---------------------------------------------------------------------------
class HardwareInfo:
    def __init__(self) -> None:
        self.dgpu_name = "Discrete GPU (dGPU)"
        self.igpu_name = "Integrated GPU (iGPU)"
        self.dgpu_vram_mb = 0
        self.igpu_vram_mb = 0
        self.ffmpeg_path = shutil.which("ffmpeg")
        self.ffprobe_path = shutil.which("ffprobe")
        self.nvidia_smi_path = shutil.which("nvidia-smi")
        self.nvenc_encoders: List[str] = []
        self.qsv_encoders: List[str] = []
        self.amf_encoders: List[str] = []
        self.dgpu_encoder_kind = "nvenc"  # "nvenc", "amf", "qsv"
        self.igpu_encoder_kind = "qsv"    # "qsv", "amf"
        self.dgpu_luid: Optional[str] = None
        self.igpu_luid: Optional[str] = None
        self.detect()

    @staticmethod
    def _classify_gpu(name: str) -> str:
        """Returns 'dgpu', 'igpu', or 'unknown' for any Windows GPU name."""
        low = name.lower()
        # NVIDIA consumer/workstation GPUs are always discrete
        if any(k in low for k in ("nvidia", "geforce", "rtx", "gtx", "quadro", "tesla")):
            return "dgpu"
        # Intel discrete Arc A/B series vs integrated UHD/Iris/HD
        if "intel" in low:
            if "arc" in low and not any(k in low for k in ("graphics", "igpu")):
                return "dgpu"
            return "igpu"
        # AMD discrete RX / Radeon Pro vs integrated Radeon Graphics / Vega / 780M / 680M
        if "amd" in low or "radeon" in low or "ati " in low:
            if any(k in low for k in ("rx ", "radeon pro", "w7", "w6", "w5", "firepro")):
                return "dgpu"
            if any(k in low for k in ("radeon(tm) graphics", "vega", "680m", "780m", "880m", "890m", "apu")):
                return "igpu"
            return "igpu"
        return "unknown"

    def detect(self) -> None:
        # Video controllers (works on Intel+NVIDIA, AMD+NVIDIA, Intel+AMD, AMD+AMD)
        code, out, _ = run_ps(
            "Get-CimInstance Win32_VideoController | "
            "Select-Object Name, AdapterRAM, DriverVersion, Status | ConvertTo-Json -Compress"
        )
        adapters = []
        if code == 0 and out.strip():
            try:
                data = json.loads(out)
                if isinstance(data, dict):
                    data = [data]
                adapters = data
                for item in data:
                    name = str(item.get("Name", "")).strip()
                    if not name:
                        continue
                    ram_bytes = int(item.get("AdapterRAM") or 0)
                    ram_mb = max(0, ram_bytes // (1024 * 1024))
                    kind = self._classify_gpu(name)
                    if kind == "dgpu":
                        self.dgpu_name = name
                        self.dgpu_vram_mb = ram_mb
                    elif kind == "igpu":
                        self.igpu_name = name
                        self.igpu_vram_mb = ram_mb
                # Fallback if two adapters were found without matching vendor keywords
                if len(adapters) >= 2 and self.dgpu_name.startswith("Discrete GPU"):
                    by_ram = sorted(adapters, key=lambda d: int(d.get("AdapterRAM") or 0), reverse=True)
                    self.dgpu_name = str(by_ram[0].get("Name", self.dgpu_name))
                    self.igpu_name = str(by_ram[-1].get("Name", self.igpu_name))
            except Exception:
                pass

        # Exact VRAM from nvidia-smi if available
        if self.nvidia_smi_path:
            code, out, _ = run_cmd(
                [
                    self.nvidia_smi_path,
                    "--query-gpu=name,memory.total",
                    "--format=csv,noheader,nounits",
                ]
            )
            if code == 0 and out.strip():
                parts = [p.strip() for p in out.strip().splitlines()[0].split(",")]
                if len(parts) >= 2:
                    self.dgpu_name = parts[0]
                    try:
                        self.dgpu_vram_mb = int(float(parts[1]))
                    except ValueError:
                        pass

        # Detect FFmpeg hardware encoders (NVIDIA NVENC, Intel QSV, AMD AMF)
        if self.ffmpeg_path:
            code, out, err = run_cmd([self.ffmpeg_path, "-hide_banner", "-encoders"])
            text = out + "\n" + err
            for enc in ("h264_nvenc", "hevc_nvenc", "av1_nvenc"):
                if re.search(rf"\b{enc}\b", text):
                    self.nvenc_encoders.append(enc)
            for enc in ("h264_qsv", "hevc_qsv", "av1_qsv", "vp9_qsv"):
                if re.search(rf"\b{enc}\b", text):
                    self.qsv_encoders.append(enc)
            for enc in ("h264_amf", "hevc_amf", "av1_amf"):
                if re.search(rf"\b{enc}\b", text):
                    self.amf_encoders.append(enc)

        # Pick best encoder kind for dGPU / iGPU dynamically
        d_low = self.dgpu_name.lower()
        i_low = self.igpu_name.lower()
        if any(k in d_low for k in ("nvidia", "geforce", "rtx", "gtx")):
            self.dgpu_encoder_kind = "nvenc"
        elif any(k in d_low for k in ("amd", "radeon")):
            self.dgpu_encoder_kind = "amf"
        else:
            self.dgpu_encoder_kind = "qsv"

        if "intel" in i_low:
            self.igpu_encoder_kind = "qsv"
        elif any(k in i_low for k in ("amd", "radeon")):
            self.igpu_encoder_kind = "amf"
        else:
            self.igpu_encoder_kind = "qsv"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "dgpu_name": self.dgpu_name,
            "igpu_name": self.igpu_name,
            "dgpu_vram_mb": self.dgpu_vram_mb,
            "igpu_vram_mb": self.igpu_vram_mb,
            "ffmpeg_available": bool(self.ffmpeg_path),
            "ffprobe_available": bool(self.ffprobe_path),
            "nvidia_smi_available": bool(self.nvidia_smi_path),
            "nvenc_encoders": self.nvenc_encoders,
            "qsv_encoders": self.qsv_encoders,
            "amf_encoders": self.amf_encoders,
            "dgpu_encoder_kind": self.dgpu_encoder_kind,
            "igpu_encoder_kind": self.igpu_encoder_kind,
            "dgpu_luid": self.dgpu_luid,
            "igpu_luid": self.igpu_luid,
        }


HW = HardwareInfo()


# ---------------------------------------------------------------------------
# Background Telemetry Collector (Real dGPU + iGPU metrics)
# ---------------------------------------------------------------------------
class TelemetryCollector:
    def __init__(self, max_history: int = 60) -> None:
        self.lock = threading.Lock()
        self.history: collections.deque = collections.deque(maxlen=max_history)
        self.latest: Dict[str, Any] = {
            "timestamp": time.time(),
            "dgpu": {
                "name": HW.dgpu_name,
                "util_pct": 0.0,
                "mem_util_pct": 0.0,
                "vram_used_mb": 0.0,
                "vram_total_mb": float(HW.dgpu_vram_mb),
                "temp_c": 0.0,
                "power_w": 0.0,
                "engines": {},
            },
            "igpu": {
                "name": HW.igpu_name,
                "util_pct": 0.0,
                "shared_mem_mb": 0.0,
                "dedicated_mem_mb": 0.0,
                "engines": {},
            },
            "balance_score": 100,
            "top_processes": [],
        }
        self._proc_name_cache: Dict[int, str] = {}
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def _get_proc_name(self, pid: int, name_map: Dict[int, str]) -> str:
        if pid in name_map:
            return name_map[pid]
        return self._proc_name_cache.get(pid, f"PID {pid}")

    def _poll_nvidia(self) -> Dict[str, Any]:
        result = {
            "util_pct": 0.0,
            "mem_util_pct": 0.0,
            "vram_used_mb": 0.0,
            "vram_total_mb": float(HW.dgpu_vram_mb),
            "temp_c": 0.0,
            "power_w": 0.0,
        }
        if not HW.nvidia_smi_path:
            return result
        code, out, _ = run_cmd(
            [
                HW.nvidia_smi_path,
                "--query-gpu=utilization.gpu,utilization.memory,memory.used,memory.total,temperature.gpu,power.draw",
                "--format=csv,noheader,nounits",
            ],
            timeout=5,
        )
        if code == 0 and out.strip():
            parts = [p.strip() for p in out.strip().splitlines()[0].split(",")]
            if len(parts) >= 6:
                try:
                    result["util_pct"] = float(parts[0])
                    result["mem_util_pct"] = float(parts[1])
                    result["vram_used_mb"] = float(parts[2])
                    result["vram_total_mb"] = float(parts[3])
                    result["temp_c"] = float(parts[4])
                    result["power_w"] = float(parts[5]) if parts[5] not in ("[N/A]", "") else 0.0
                except ValueError:
                    pass
        return result

    def _poll_windows_gpu_counters(self) -> Dict[str, Any]:
        ps_script = r"""
$mem = Get-CimInstance Win32_PerfFormattedData_GPUPerformanceCounters_GPUAdapterMemory -ErrorAction SilentlyContinue |
    Select-Object Name, DedicatedUsage, SharedUsage
$eng = Get-CimInstance Win32_PerfFormattedData_GPUPerformanceCounters_GPUEngine -ErrorAction SilentlyContinue |
    Where-Object { $_.UtilizationPercentage -gt 0 } |
    Select-Object Name, UtilizationPercentage
$pids = @($eng | ForEach-Object { if ($_.Name -match '^pid_(\d+)_') { [int]$matches[1] } } | Select-Object -Unique)
$pmap = @{}
if ($pids.Count -gt 0) {
    Get-Process -Id $pids -ErrorAction SilentlyContinue | ForEach-Object {
        $pmap[[string]$_.Id] = $_.ProcessName
    }
}
[PSCustomObject]@{
    mem = @($mem)
    eng = @($eng)
    pmap = $pmap
} | ConvertTo-Json -Depth 4 -Compress
"""
        code, out, _ = run_ps(ps_script, timeout=8)
        if code != 0 or not out.strip():
            return {"mem": [], "eng": [], "pmap": {}}
        try:
            return json.loads(out)
        except Exception:
            return {"mem": [], "eng": [], "pmap": {}}

    def _poll_once(self) -> None:
        nv = self._poll_nvidia()
        wc = self._poll_windows_gpu_counters()

        mem_list = wc.get("mem") or []
        eng_list = wc.get("eng") or []
        pmap_raw = wc.get("pmap") or {}
        pmap = {int(k): str(v) for k, v in pmap_raw.items() if str(k).isdigit()}
        self._proc_name_cache.update(pmap)

        # Map LUIDs: adapter with largest DedicatedUsage is dGPU;
        # next adapter with SharedUsage > 1 MB (or most active non-dGPU LUID) is iGPU
        adapters: Dict[str, Dict[str, float]] = {}
        for item in mem_list:
            name = str(item.get("Name", ""))
            m = re.search(r"(luid_0x[0-9A-Fa-f]+_0x[0-9A-Fa-f]+)", name)
            if not m:
                continue
            luid = m.group(1)
            ded = float(item.get("DedicatedUsage") or 0) / (1024 * 1024)
            shd = float(item.get("SharedUsage") or 0) / (1024 * 1024)
            adapters[luid] = {"dedicated_mb": ded, "shared_mb": shd}

        dgpu_luid = HW.dgpu_luid
        igpu_luid = HW.igpu_luid
        if adapters:
            by_ded = sorted(adapters.items(), key=lambda kv: kv[1]["dedicated_mb"], reverse=True)
            if by_ded[0][1]["dedicated_mb"] > 64:
                dgpu_luid = by_ded[0][0]
            others = [kv for kv in by_ded if kv[0] != dgpu_luid]
            if others:
                others_by_shared = sorted(others, key=lambda kv: kv[1]["shared_mb"], reverse=True)
                igpu_luid = others_by_shared[0][0]
            HW.dgpu_luid = dgpu_luid
            HW.igpu_luid = igpu_luid

        dgpu_engines: Dict[str, float] = {}
        igpu_engines: Dict[str, float] = {}
        proc_usage: Dict[Tuple[int, str], Dict[str, Any]] = {}

        for item in eng_list:
            name = str(item.get("Name", ""))
            pct = float(item.get("UtilizationPercentage") or 0)
            m = re.match(r"pid_(\d+)_(luid_0x[0-9A-Fa-f]+_0x[0-9A-Fa-f]+)_phys_\d+_eng_\d+_engtype_(.+)$", name)
            if not m:
                continue
            pid = int(m.group(1))
            luid = m.group(2)
            engtype = m.group(3)

            if luid == dgpu_luid:
                dgpu_engines[engtype] = dgpu_engines.get(engtype, 0.0) + pct
                gpu_label = "dGPU"
            elif luid == igpu_luid:
                igpu_engines[engtype] = igpu_engines.get(engtype, 0.0) + pct
                gpu_label = "iGPU"
            else:
                continue

            key = (pid, gpu_label)
            if key not in proc_usage:
                proc_usage[key] = {
                    "pid": pid,
                    "name": self._get_proc_name(pid, pmap),
                    "gpu": gpu_label,
                    "util_pct": 0.0,
                    "engines": set(),
                }
            proc_usage[key]["util_pct"] += pct
            proc_usage[key]["engines"].add(engtype)

        # Clamp engine percentages to 100
        dgpu_engines = {k: round(min(v, 100.0), 1) for k, v in dgpu_engines.items()}
        igpu_engines = {k: round(min(v, 100.0), 1) for k, v in igpu_engines.items()}

        igpu_util = max(igpu_engines.values()) if igpu_engines else 0.0
        dgpu_util = nv["util_pct"] if HW.nvidia_smi_path else (max(dgpu_engines.values()) if dgpu_engines else 0.0)

        igpu_mem = adapters.get(igpu_luid or "", {"dedicated_mb": 0.0, "shared_mb": 0.0})

        # Compute dual-GPU balance score (how evenly both GPUs share active load)
        total_load = dgpu_util + igpu_util
        if total_load < 5:
            balance_score = 100
        else:
            diff_ratio = abs(dgpu_util - igpu_util) / max(total_load, 1.0)
            balance_score = int(round((1.0 - diff_ratio) * 100))

        top_procs = sorted(
            [
                {
                    "pid": p["pid"],
                    "name": p["name"],
                    "gpu": p["gpu"],
                    "util_pct": round(min(p["util_pct"], 100.0), 1),
                    "engines": sorted(p["engines"]),
                }
                for p in proc_usage.values()
            ],
            key=lambda x: x["util_pct"],
            reverse=True,
        )[:14]

        now = time.time()
        ram = get_ram_usage()
        temp_c = round(nv["temp_c"], 1)
        snapshot = {
            "timestamp": now,
            "time_str": datetime.datetime.now().strftime("%H:%M:%S"),
            "dgpu": {
                "name": HW.dgpu_name,
                "util_pct": round(dgpu_util, 1),
                "mem_util_pct": round(nv["mem_util_pct"], 1),
                "vram_used_mb": round(nv["vram_used_mb"], 0),
                "vram_total_mb": round(nv["vram_total_mb"], 0),
                "temp_c": temp_c,
                "thermal_status": get_thermal_status(temp_c),
                "power_w": round(nv["power_w"], 1),
                "engines": dgpu_engines,
            },
            "system": {
                "ram_used_gb": ram["used_gb"],
                "ram_total_gb": ram["total_gb"],
                "ram_pct": ram["pct"],
            },
            "igpu": {
                "name": HW.igpu_name,
                "util_pct": round(igpu_util, 1),
                "shared_mem_mb": round(igpu_mem["shared_mb"], 1),
                "dedicated_mem_mb": round(igpu_mem["dedicated_mb"], 1),
                "engines": igpu_engines,
            },
            "balance_score": balance_score,
            "top_processes": top_procs,
        }

        with self.lock:
            self.latest = snapshot
            self.history.append(
                {
                    "t": snapshot["time_str"],
                    "dgpu": snapshot["dgpu"]["util_pct"],
                    "igpu": snapshot["igpu"]["util_pct"],
                }
            )

    def _loop(self) -> None:
        while self._running:
            start = time.time()
            try:
                self._poll_once()
            except Exception:
                pass
            elapsed = time.time() - start
            time.sleep(max(0.4, 2.0 - elapsed))

    def get_state(self) -> Dict[str, Any]:
        with self.lock:
            return {
                "latest": self.latest,
                "history": list(self.history),
            }


TELEMETRY = TelemetryCollector()


# ---------------------------------------------------------------------------
# Windows Per-App GPU Preference Router (HKCU\Software\Microsoft\DirectX\UserGpuPreferences)
# ---------------------------------------------------------------------------
def parse_gpu_pref(value: str) -> int:
    m = re.search(r"GpuPreference=(\d+)", str(value))
    return int(m.group(1)) if m else 0


def read_gpu_prefs() -> Dict[str, int]:
    prefs: Dict[str, int] = {}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_PATH, 0, winreg.KEY_READ) as key:
            idx = 0
            while True:
                try:
                    name, val, _ = winreg.EnumValue(key, idx)
                    if name and name.lower().endswith(".exe"):
                        prefs[name] = parse_gpu_pref(str(val))
                    idx += 1
                except OSError:
                    break
    except FileNotFoundError:
        pass
    return prefs


def write_gpu_pref(exe_path: str, pref: int) -> None:
    """pref: 0 = remove/auto, 1 = Power Saving (iGPU), 2 = High Performance (dGPU)"""
    exe_path = exe_path.strip()
    if not exe_path:
        raise ValueError("Executable path is empty")
    with winreg.CreateKeyEx(
        winreg.HKEY_CURRENT_USER, REG_PATH, 0, winreg.KEY_SET_VALUE | winreg.KEY_READ
    ) as key:
        if pref == 0:
            try:
                winreg.DeleteValue(key, exe_path)
            except FileNotFoundError:
                pass
        else:
            existing = ""
            try:
                existing, _ = winreg.QueryValueEx(key, exe_path)
            except FileNotFoundError:
                pass
            if "GpuPreference=" in existing:
                new_val = re.sub(r"GpuPreference=\d+", f"GpuPreference={pref}", existing)
            else:
                sep = "" if (not existing or existing.endswith(";")) else ";"
                new_val = f"{existing}{sep}GpuPreference={pref};"
            winreg.SetValueEx(key, exe_path, 0, winreg.REG_SZ, new_val)


def discover_running_exes() -> List[Dict[str, str]]:
    script = (
        "Get-Process | Where-Object { $_.Path -and $_.Path -like '*.exe' } | "
        "Select-Object -Property ProcessName, Path -Unique | ConvertTo-Json -Compress"
    )
    code, out, _ = run_ps(script, timeout=8)
    if code != 0 or not out.strip():
        return []
    try:
        data = json.loads(out)
        if isinstance(data, dict):
            data = [data]
        return [
            {"name": str(d.get("ProcessName", "")), "path": str(d.get("Path", ""))}
            for d in data
            if d.get("Path")
        ]
    except Exception:
        return []


def backup_gpu_prefs() -> None:
    prefs = read_gpu_prefs()
    BACKUP_FILE.write_text(
        json.dumps(
            {
                "timestamp": datetime.datetime.now().isoformat(),
                "preferences": prefs,
            },
            indent=2,
        ),
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# Parallel Dual-GPU Batch Media Encoder (FFmpeg NVENC + Intel QSV)
# ---------------------------------------------------------------------------
class DualGPUEncoder:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.jobs: List[Dict[str, Any]] = []
        self.running = False
        self.mode = "dual"  # "dual", "nvenc", "qsv"
        self.codec = "h264"  # "h264", "hevc", "av1"
        self.quality = 23
        self.started_at: Optional[float] = None
        self.finished_at: Optional[float] = None
        self.worker_threads: List[threading.Thread] = []

    def _probe_duration(self, path: str) -> float:
        if not HW.ffprobe_path:
            return 0.0
        code, out, _ = run_cmd(
            [
                HW.ffprobe_path,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                path,
            ],
            timeout=10,
        )
        if code == 0 and out.strip():
            try:
                return float(out.strip())
            except ValueError:
                return 0.0
        return 0.0

    def add_files(self, paths: List[str], output_dir: Optional[str] = None) -> List[Dict[str, Any]]:
        added = []
        with self.lock:
            for raw in paths:
                p = Path(raw.strip().strip('"'))
                if not p.exists() or not p.is_file():
                    continue
                if p.suffix.lower() not in VIDEO_EXTS:
                    continue
                out_folder = Path(output_dir) if output_dir else p.parent / "encoded_dual_gpu"
                out_file = out_folder / f"{p.stem}_{self.codec}.mp4"
                job = {
                    "id": uuid.uuid4().hex[:8],
                    "input": str(p),
                    "filename": p.name,
                    "output": str(out_file),
                    "status": "queued",  # queued, running, done, error, cancelled
                    "gpu": "",
                    "encoder": "",
                    "progress": 0.0,
                    "fps": 0.0,
                    "speed": "",
                    "elapsed_s": 0.0,
                    "duration_s": self._probe_duration(str(p)),
                    "error": "",
                    "size_in_mb": round(p.stat().st_size / (1024 * 1024), 2),
                    "size_out_mb": 0.0,
                }
                self.jobs.append(job)
                added.append(job)
        return added

    def scan_folder(self, folder: str, output_dir: Optional[str] = None) -> List[Dict[str, Any]]:
        root = Path(folder.strip().strip('"'))
        if not root.exists() or not root.is_dir():
            return []
        files = [str(p) for p in sorted(root.iterdir()) if p.is_file() and p.suffix.lower() in VIDEO_EXTS]
        return self.add_files(files, output_dir=output_dir)

    def clear_completed(self) -> None:
        with self.lock:
            self.jobs = [j for j in self.jobs if j["status"] in ("queued", "running")]

    def _pick_encoder(self, worker_kind: str) -> Optional[str]:
        enc_name = f"{self.codec}_{worker_kind}"
        if worker_kind == "nvenc":
            pool = HW.nvenc_encoders
        elif worker_kind == "amf":
            pool = HW.amf_encoders
        else:
            pool = HW.qsv_encoders
        if enc_name in pool:
            return enc_name
        fallback = f"h264_{worker_kind}"
        if fallback in pool:
            return fallback
        return pool[0] if pool else None

    def _build_ffmpeg_cmd(self, job: Dict[str, Any], worker_kind: str, encoder: str) -> List[str]:
        out_path = Path(job["output"])
        out_path.parent.mkdir(parents=True, exist_ok=True)
        # Update output suffix to reflect GPU encoder for clarity
        out_file = out_path.with_name(f"{Path(job['input']).stem}_{encoder}.mp4")
        job["output"] = str(out_file)

        cmd = [HW.ffmpeg_path or "ffmpeg", "-y", "-hide_banner", "-progress", "pipe:1", "-i", job["input"]]
        if worker_kind == "nvenc":
            cmd += [
                "-c:v", encoder, "-preset", "p4", "-cq", str(self.quality),
                "-c:a", "aac", "-b:a", "160k", str(out_file),
            ]
        elif worker_kind == "amf":
            cmd += [
                "-c:v", encoder, "-quality", "speed", "-rc", "cqp",
                "-qp_i", str(self.quality), "-qp_p", str(self.quality),
                "-c:a", "aac", "-b:a", "160k", str(out_file),
            ]
        else:
            cmd += [
                "-c:v", encoder, "-preset", "fast", "-global_quality", str(self.quality),
                "-c:a", "aac", "-b:a", "160k", str(out_file),
            ]
        return cmd

    def _claim_next_job(self) -> Optional[Dict[str, Any]]:
        with self.lock:
            for job in self.jobs:
                if job["status"] == "queued":
                    job["status"] = "running"
                    return job
        return None

    def _worker_loop(self, worker_kind: str) -> None:
        encoder = self._pick_encoder(worker_kind)
        if not encoder:
            return
        if worker_kind == "nvenc":
            gpu_label = f"{HW.dgpu_name} (NVENC)"
        elif worker_kind == "amf":
            amf_owner = HW.dgpu_name if HW.dgpu_encoder_kind == "amf" else HW.igpu_name
            gpu_label = f"{amf_owner} (AMF)"
        else:
            gpu_label = f"{HW.igpu_name} (QSV)"

        while self.running:
            job = self._claim_next_job()
            if job is None:
                break

            start_t = time.time()
            with self.lock:
                job["gpu"] = gpu_label
                job["encoder"] = encoder
                job["progress"] = 1.0

            cmd = self._build_ffmpeg_cmd(job, worker_kind, encoder)
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    creationflags=NO_WINDOW,
                    encoding="utf-8",
                    errors="replace",
                )
                duration = job["duration_s"] or 0.0
                if proc.stdout:
                    for line in proc.stdout:
                        line = line.strip()
                        if line.startswith("out_time_us="):
                            try:
                                us = int(line.split("=", 1)[1])
                                if duration > 0:
                                    pct = min(99.0, (us / 1_000_000.0) / duration * 100.0)
                                    with self.lock:
                                        job["progress"] = round(pct, 1)
                            except ValueError:
                                pass
                        elif line.startswith("fps="):
                            try:
                                with self.lock:
                                    job["fps"] = round(float(line.split("=", 1)[1]), 1)
                            except ValueError:
                                pass
                        elif line.startswith("speed="):
                            with self.lock:
                                job["speed"] = line.split("=", 1)[1].strip()
                        elif line == "progress=end":
                            with self.lock:
                                job["progress"] = 100.0
                        with self.lock:
                            job["elapsed_s"] = round(time.time() - start_t, 2)

                _, stderr_text = proc.communicate(timeout=30)
                with self.lock:
                    job["elapsed_s"] = round(time.time() - start_t, 2)
                    if proc.returncode == 0 and Path(job["output"]).exists():
                        job["status"] = "done"
                        job["progress"] = 100.0
                        job["size_out_mb"] = round(Path(job["output"]).stat().st_size / (1024 * 1024), 2)
                    else:
                        job["status"] = "error"
                        tail = (stderr_text or "").strip().splitlines()[-3:]
                        job["error"] = " | ".join(tail) if tail else f"FFmpeg exited {proc.returncode}"
            except Exception as exc:
                with self.lock:
                    job["status"] = "error"
                    job["error"] = str(exc)

    def start(self, mode: str = "dual", codec: str = "h264", quality: int = 23) -> Dict[str, Any]:
        if self.running:
            return {"ok": False, "message": "Encoder is already running"}
        if not HW.ffmpeg_path:
            return {"ok": False, "message": "FFmpeg not found on PATH"}

        with self.lock:
            has_queued = any(j["status"] == "queued" for j in self.jobs)
            if not has_queued:
                return {"ok": False, "message": "No queued jobs to encode"}
            self.mode = mode
            self.codec = codec
            self.quality = max(12, min(40, int(quality)))
            self.running = True
            self.started_at = time.time()
            self.finished_at = None

        workers = []
        if mode in ("dual", "nvenc", "dgpu"):
            if HW.dgpu_encoder_kind == "nvenc" and HW.nvenc_encoders:
                workers.append("nvenc")
            elif HW.dgpu_encoder_kind == "amf" and HW.amf_encoders:
                workers.append("amf")
        if mode in ("dual", "qsv", "igpu"):
            if HW.igpu_encoder_kind == "qsv" and HW.qsv_encoders and "qsv" not in workers:
                workers.append("qsv")
            elif HW.igpu_encoder_kind == "amf" and HW.amf_encoders and "amf" not in workers:
                workers.append("amf")
        # Fallback: enable any available hardware encoder in dual mode
        if mode == "dual" and not workers:
            if HW.nvenc_encoders:
                workers.append("nvenc")
            if HW.qsv_encoders:
                workers.append("qsv")
            if HW.amf_encoders:
                workers.append("amf")
        if not workers:
            self.running = False
            return {"ok": False, "message": f"No compatible hardware encoders for mode '{mode}'"}

        def coordinator() -> None:
            threads = [threading.Thread(target=self._worker_loop, args=(w,), daemon=True) for w in workers]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            with self.lock:
                self.running = False
                self.finished_at = time.time()

        t = threading.Thread(target=coordinator, daemon=True)
        self.worker_threads = [t]
        t.start()
        return {"ok": True, "workers": workers}

    def run_benchmark(self) -> Dict[str, Any]:
        """Generates a synthetic 1080p clip and queues 4 jobs across NVENC + QSV."""
        if self.running:
            return {"ok": False, "message": "Encoder is already running"}
        if not HW.ffmpeg_path:
            return {"ok": False, "message": "FFmpeg not found"}

        bench_dir = Path(tempfile.gettempdir()) / "dual_gpu_studio_bench"
        bench_dir.mkdir(exist_ok=True)
        src = bench_dir / "sample_1080p_10s.mp4"

        if not src.exists() or src.stat().st_size < 100_000:
            code, _, err = run_cmd(
                [
                    HW.ffmpeg_path,
                    "-y",
                    "-hide_banner",
                    "-f",
                    "lavfi",
                    "-i",
                    "testsrc=duration=10:size=1920x1080:rate=60",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=440:duration=10",
                    "-c:v",
                    "libx264",
                    "-preset",
                    "ultrafast",
                    "-pix_fmt",
                    "yuv420p",
                    "-c:a",
                    "aac",
                    str(src),
                ],
                timeout=45,
            )
            if code != 0:
                return {"ok": False, "message": f"Failed to generate benchmark clip: {err[-200:]}"}

        # Create 4 distinct queued jobs referencing the synthetic clip
        with self.lock:
            self.jobs = []
            for i in range(1, 5):
                out_file = bench_dir / f"bench_job_{i}.mp4"
                self.jobs.append(
                    {
                        "id": uuid.uuid4().hex[:8],
                        "input": str(src),
                        "filename": f"benchmark_1080p60_#{i}.mp4",
                        "output": str(out_file),
                        "status": "queued",
                        "gpu": "",
                        "encoder": "",
                        "progress": 0.0,
                        "fps": 0.0,
                        "speed": "",
                        "elapsed_s": 0.0,
                        "duration_s": 10.0,
                        "error": "",
                        "size_in_mb": round(src.stat().st_size / (1024 * 1024), 2),
                        "size_out_mb": 0.0,
                    }
                )

        return self.start(mode="dual", codec="h264", quality=23)

    def get_state(self) -> Dict[str, Any]:
        with self.lock:
            done_jobs = [j for j in self.jobs if j["status"] == "done"]
            nvenc_done = sum(1 for j in done_jobs if "nvenc" in j["encoder"])
            qsv_done = sum(1 for j in done_jobs if "qsv" in j["encoder"])
            sum_job_time = sum(j["elapsed_s"] for j in done_jobs)
            wall_time = 0.0
            if self.started_at:
                end = self.finished_at or time.time()
                wall_time = round(end - self.started_at, 2)
            speedup = round(sum_job_time / wall_time, 2) if wall_time > 0.2 and sum_job_time > 0 else 1.0
            return {
                "running": self.running,
                "mode": self.mode,
                "codec": self.codec,
                "quality": self.quality,
                "wall_time_s": wall_time,
                "total_job_time_s": round(sum_job_time, 2),
                "parallel_speedup": speedup,
                "nvenc_completed": nvenc_done,
                "qsv_completed": qsv_done,
                "jobs": list(self.jobs),
            }


ENCODER = DualGPUEncoder()


# ---------------------------------------------------------------------------
# Auto-Boost Dual-GPU Orchestrator (Game Mode & Everything Mode)
# ---------------------------------------------------------------------------
class AutoBoostOrchestrator:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.profile = "auto"  # "auto", "gaming", "work", "battery"
        self.guardian_enabled = False
        self.last_scan: Optional[str] = None
        self.detected_heavy: List[str] = []
        self.auto_routed_log: collections.deque = collections.deque(maxlen=25)
        self.total_offloaded = 0
        self._load_config()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def _load_config(self) -> None:
        if PROFILE_FILE.exists():
            try:
                cfg = json.loads(PROFILE_FILE.read_text(encoding="utf-8"))
                self.profile = cfg.get("profile", "auto")
                self.guardian_enabled = bool(cfg.get("guardian_enabled", False))
            except Exception:
                pass

    def _save_config(self) -> None:
        PROFILE_FILE.write_text(
            json.dumps(
                {"profile": self.profile, "guardian_enabled": self.guardian_enabled},
                indent=2,
            ),
            encoding="utf-8",
        )

    def set_profile(self, profile: str) -> Dict[str, Any]:
        if profile not in ("auto", "gaming", "work", "battery"):
            return {"ok": False, "message": "Invalid profile"}
        with self.lock:
            self.profile = profile
            self._save_config()
        res = self.scan_and_apply(apply_changes=True)
        return {"ok": True, "profile": profile, "scan": res}

    def set_guardian(self, enabled: bool) -> Dict[str, Any]:
        with self.lock:
            self.guardian_enabled = bool(enabled)
            self._save_config()
        if enabled:
            self.scan_and_apply(apply_changes=True)
        return {"ok": True, "guardian_enabled": self.guardian_enabled}

    def scan_and_apply(self, apply_changes: bool = True) -> Dict[str, Any]:
        running = discover_running_exes()
        prefs = read_gpu_prefs()
        prefs_lower = {k.lower(): (k, v) for k, v in prefs.items()}

        heavy_found: List[str] = []
        changed: List[Dict[str, Any]] = []

        # Also check Steam/Epic/common game folder heuristic
        def is_likely_game(path: str) -> bool:
            low = path.lower()
            name = Path(path).name.lower()
            if name in HEAVY_DGPU_EXES:
                return True
            if name in LIGHT_PRODUCTIVITY_EXES:
                return False
            game_markers = (
                "\\steamapps\\common\\",
                "\\epic games\\",
                "\\riot games\\",
                "\\xboxgames\\",
                "\\battle.net\\",
                "\\ubisoft game launcher\\",
                "\\ea games\\",
                "\\games\\",
            )
            if any(m in low for m in game_markers):
                skip = (
                    "crashhandler", "launcher", "helper", "webhelper", "updater",
                    "installer", "redist", "vc_redist", "quicksfv", "rapidcrc",
                    "language selector", "adventure guide", "artbook", "bb-probe",
                    "bb-gpu-capabilities", "start_protected_game",
                )
                if not any(s in name for s in skip):
                    return True
            return False

        for r in running:
            path = r["path"]
            exe = Path(path).name
            low_exe = exe.lower()
            cur_pref = prefs_lower.get(path.lower(), (path, 0))[1]

            if is_likely_game(path):
                heavy_found.append(exe)
                if apply_changes and self.profile in ("auto", "gaming", "work") and cur_pref != 2:
                    try:
                        write_gpu_pref(path, 2)
                        entry = {
                            "time": datetime.datetime.now().strftime("%H:%M:%S"),
                            "exe": exe,
                            "target": "dGPU (RTX 4060)",
                            "reason": "Game / Heavy 3D detected",
                        }
                        changed.append(entry)
                        with self.lock:
                            self.auto_routed_log.appendleft(entry)
                    except Exception:
                        pass

            elif low_exe in LIGHT_PRODUCTIVITY_EXES:
                target_pref = 1  # Always offload light apps to Intel UHD iGPU
                if apply_changes and cur_pref != target_pref:
                    try:
                        write_gpu_pref(path, target_pref)
                        entry = {
                            "time": datetime.datetime.now().strftime("%H:%M:%S"),
                            "exe": exe,
                            "target": "iGPU (Intel UHD)",
                            "reason": f"Background offload ({self.profile} mode)",
                        }
                        changed.append(entry)
                        with self.lock:
                            self.auto_routed_log.appendleft(entry)
                    except Exception:
                        pass

        # Battery mode also checks already-registered light apps
        if apply_changes and self.profile == "battery":
            for path, cur_pref in prefs.items():
                exe = Path(path).name
                if exe.lower() in LIGHT_PRODUCTIVITY_EXES and cur_pref != 1:
                    try:
                        write_gpu_pref(path, 1)
                    except Exception:
                        pass

        with self.lock:
            self.last_scan = datetime.datetime.now().strftime("%H:%M:%S")
            self.detected_heavy = sorted(set(heavy_found))
            self.total_offloaded = sum(1 for _, v in read_gpu_prefs().items() if v == 1)

        return {
            "detected_heavy": sorted(set(heavy_found)),
            "changed_count": len(changed),
            "changed": changed,
        }

    def _loop(self) -> None:
        while True:
            time.sleep(10)
            if self.guardian_enabled:
                try:
                    self.scan_and_apply(apply_changes=True)
                except Exception:
                    pass

    def get_state(self) -> Dict[str, Any]:
        with self.lock:
            tel = TELEMETRY.get_state()["latest"]
            dgpu_util = tel["dgpu"]["util_pct"]
            igpu_util = tel["igpu"]["util_pct"]
            return {
                "profile": self.profile,
                "guardian_enabled": self.guardian_enabled,
                "last_scan": self.last_scan,
                "detected_heavy": list(self.detected_heavy),
                "total_offloaded": self.total_offloaded,
                "both_active": dgpu_util >= 3 and igpu_util >= 1,
                "dgpu_role": (
                    f"Active Heavy Load ({', '.join(self.detected_heavy[:2])})"
                    if self.detected_heavy
                    else ("Active 3D / Compute" if dgpu_util > 15 else "Ready for Games & 3D")
                ),
                "igpu_role": (
                    "Offloading background apps & video"
                    if self.total_offloaded > 0 or igpu_util > 1
                    else "Standby (click Boost to offload apps)"
                ),
                "log": list(self.auto_routed_log),
            }


BOOST = AutoBoostOrchestrator()


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------
@app.route("/")
def index():
    return send_from_directory(STATIC_DIR, "index.html")


@app.route("/api/hardware")
def api_hardware():
    return jsonify(HW.to_dict())


@app.route("/api/telemetry")
def api_telemetry():
    return jsonify(TELEMETRY.get_state())


@app.route("/api/router/apps")
def api_router_apps():
    prefs = read_gpu_prefs()
    running = discover_running_exes()
    running_map = {r["path"].lower(): r for r in running}

    rows: Dict[str, Dict[str, Any]] = {}
    for path, pref in prefs.items():
        exe = Path(path).name.lower()
        rows[path.lower()] = {
            "name": Path(path).stem,
            "exe": Path(path).name,
            "path": path,
            "pref": pref,
            "running": path.lower() in running_map,
            "recommended_igpu": exe in LIGHT_PRODUCTIVITY_EXES,
        }

    for r in running:
        key = r["path"].lower()
        if key not in rows:
            exe = Path(r["path"]).name.lower()
            rows[key] = {
                "name": r["name"],
                "exe": Path(r["path"]).name,
                "path": r["path"],
                "pref": 0,
                "running": True,
                "recommended_igpu": exe in LIGHT_PRODUCTIVITY_EXES,
            }

    sorted_rows = sorted(
        rows.values(),
        key=lambda x: (not x["recommended_igpu"], not x["running"], x["pref"] == 0, x["name"].lower()),
    )
    return jsonify({"apps": sorted_rows, "has_backup": BACKUP_FILE.exists()})


@app.route("/api/router/set", methods=["POST"])
def api_router_set():
    data = request.get_json(force=True) or {}
    path = str(data.get("path", "")).strip()
    pref = int(data.get("pref", 0))
    if pref not in (0, 1, 2):
        return jsonify({"ok": False, "message": "Invalid GPU preference"}), 400
    try:
        write_gpu_pref(path, pref)
        return jsonify({"ok": True, "path": path, "pref": pref})
    except Exception as exc:
        return jsonify({"ok": False, "message": str(exc)}), 500


@app.route("/api/router/preset/efficiency", methods=["POST"])
def api_router_preset_efficiency():
    backup_gpu_prefs()
    running = discover_running_exes()
    prefs = read_gpu_prefs()
    targets = set()
    for r in running:
        if Path(r["path"]).name.lower() in LIGHT_PRODUCTIVITY_EXES:
            targets.add(r["path"])
    for path in prefs:
        if Path(path).name.lower() in LIGHT_PRODUCTIVITY_EXES:
            targets.add(path)

    updated = []
    for path in sorted(targets):
        try:
            write_gpu_pref(path, 1)  # iGPU / Power Saving
            updated.append(Path(path).name)
        except Exception:
            pass
    return jsonify({"ok": True, "count": len(updated), "updated": updated})


@app.route("/api/router/restore", methods=["POST"])
def api_router_restore():
    if not BACKUP_FILE.exists():
        return jsonify({"ok": False, "message": "No backup file found"}), 404
    data = json.loads(BACKUP_FILE.read_text(encoding="utf-8"))
    old_prefs = data.get("preferences") or {}
    cur_prefs = read_gpu_prefs()
    for path in list(cur_prefs.keys()):
        if path not in old_prefs:
            write_gpu_pref(path, 0)
    for path, pref in old_prefs.items():
        write_gpu_pref(path, int(pref))
    return jsonify({"ok": True, "restored": len(old_prefs)})


@app.route("/api/encoder/state")
def api_encoder_state():
    return jsonify(ENCODER.get_state())


@app.route("/api/encoder/add", methods=["POST"])
def api_encoder_add():
    data = request.get_json(force=True) or {}
    folder = str(data.get("folder", "")).strip()
    files = data.get("files") or []
    output_dir = str(data.get("output_dir", "")).strip() or None
    added = []
    if folder:
        added.extend(ENCODER.scan_folder(folder, output_dir=output_dir))
    if files:
        added.extend(ENCODER.add_files(files, output_dir=output_dir))
    return jsonify({"ok": True, "added": len(added), "state": ENCODER.get_state()})


@app.route("/api/encoder/start", methods=["POST"])
def api_encoder_start():
    data = request.get_json(force=True) or {}
    mode = str(data.get("mode", "dual"))
    codec = str(data.get("codec", "h264"))
    quality = int(data.get("quality", 23))
    res = ENCODER.start(mode=mode, codec=codec, quality=quality)
    return jsonify(res), (200 if res.get("ok") else 400)


@app.route("/api/encoder/benchmark", methods=["POST"])
def api_encoder_benchmark():
    res = ENCODER.run_benchmark()
    return jsonify(res), (200 if res.get("ok") else 400)


@app.route("/api/encoder/clear", methods=["POST"])
def api_encoder_clear():
    ENCODER.clear_completed()
    return jsonify({"ok": True, "state": ENCODER.get_state()})


@app.route("/api/boost/state")
def api_boost_state():
    return jsonify(BOOST.get_state())


@app.route("/api/boost/profile", methods=["POST"])
def api_boost_profile():
    data = request.get_json(force=True) or {}
    profile = str(data.get("profile", "auto"))
    res = BOOST.set_profile(profile)
    return jsonify(res), (200 if res.get("ok") else 400)


@app.route("/api/boost/guardian", methods=["POST"])
def api_boost_guardian():
    data = request.get_json(force=True) or {}
    enabled = bool(data.get("enabled", False))
    return jsonify(BOOST.set_guardian(enabled))


@app.route("/api/boost/scan", methods=["POST"])
def api_boost_scan():
    res = BOOST.scan_and_apply(apply_changes=True)
    return jsonify({"ok": True, **res, "state": BOOST.get_state()})


@app.route("/api/app/shortcut", methods=["POST"])
def api_app_shortcut():
    """Creates a Desktop shortcut launching Dual-GPU Studio as a standalone app window."""
    launch_bat = str(BASE_DIR / "launch.bat")
    ps_script = f"""
$ws = New-Object -ComObject WScript.Shell
$desktop = [Environment]::GetFolderPath('Desktop')
$lnk = $ws.CreateShortcut((Join-Path $desktop 'Dual-GPU Studio.lnk'))
$lnk.TargetPath = '{launch_bat}'
$lnk.WorkingDirectory = '{BASE_DIR}'
$lnk.Description = 'Dual-GPU Productivity Studio'
$lnk.IconLocation = 'shell32.dll,12'
$lnk.Save()
Write-Output (Join-Path $desktop 'Dual-GPU Studio.lnk')
"""
    code, out, err = run_ps(ps_script, timeout=8)
    if code == 0:
        return jsonify({"ok": True, "path": out.strip()})
    return jsonify({"ok": False, "message": err.strip() or "Failed to create shortcut"}), 500


# ---------------------------------------------------------------------------
# Original Frame Gen & Spatial Upscaler Prototype Controller
# ---------------------------------------------------------------------------
FG_PROC: Optional[subprocess.Popen] = None


def _fg_is_running() -> bool:
    global FG_PROC
    if FG_PROC is not None and FG_PROC.poll() is None:
        return True
    FG_PROC = None
    return False


@app.route("/api/framegen/state")
def api_framegen_state():
    running = _fg_is_running()
    data: Dict[str, Any] = {
        "running": running,
        "mode": "adaptive",
        "display_mode": "preview",
        "in_fps": 0.0,
        "out_fps": 0.0,
        "proc_ms": 0.0,
        "resolution": "--",
        "scale": 0.5,
        "sharpen": 0.45,
        "motion_guard": 0.55,
        "gpu_target": "igpu",
    }
    if FG_STATUS_FILE.exists():
        try:
            saved = json.loads(FG_STATUS_FILE.read_text(encoding="utf-8"))
            data.update(saved)
            data["running"] = running
        except Exception:
            pass
    return jsonify(data)


@app.route("/api/framegen/start", methods=["POST"])
def api_framegen_start():
    global FG_PROC
    if _fg_is_running():
        return jsonify({"ok": False, "message": "Frame Gen is already running"}), 400
    if not FG_WORKER_SCRIPT.exists():
        return jsonify({"ok": False, "message": "framegen_worker.py not found"}), 500

    cfg = request.get_json(force=True) or {}
    mode = str(cfg.get("mode", "adaptive"))
    sharpen = float(cfg.get("sharpen", 0.45))
    motion_guard = float(cfg.get("motion_guard", 0.55))
    target_fps = int(cfg.get("target_fps", 30))
    scale = float(cfg.get("scale", 0.5))
    region = str(cfg.get("region", "full"))
    display_mode = str(cfg.get("display_mode", "preview"))
    gpu_target = str(cfg.get("gpu_target", "igpu"))

    if FG_STOP_FLAG.exists():
        FG_STOP_FLAG.unlink(missing_ok=True)
    if FG_STATUS_FILE.exists():
        FG_STATUS_FILE.unlink(missing_ok=True)

    env = os.environ.copy()
    # Explicitly select Intel UHD iGPU (0x800000000) or RTX 4060 dGPU (0x800000001)
    env["SHIM_MCCOMPAT"] = "0x800000000" if gpu_target == "igpu" else "0x800000001"
    launcher_exe = sys.executable if "python" in Path(sys.executable).name.lower() else "python"
    # Note: Windows Store Python (WindowsApps) restricts external DLL loading,
    # so we launch directly with sys.executable for guaranteed OpenGL 4.6 startup.
    pref_val = 1 if gpu_target == "igpu" else 2
    try:
        if launcher_exe and Path(launcher_exe).exists():
            write_gpu_pref(launcher_exe, pref_val)
    except Exception:
        pass

    cmd = [
        launcher_exe,
        str(FG_WORKER_SCRIPT),
        "--mode",
        mode,
        "--sharpen",
        str(sharpen),
        "--motion-guard",
        str(motion_guard),
        "--target-fps",
        str(target_fps),
        "--scale",
        str(scale),
        "--region",
        region,
        "--display-mode",
        display_mode,
        "--gpu-target",
        gpu_target,
    ]
    try:
        FG_PROC = subprocess.Popen(cmd, env=env, creationflags=NO_WINDOW)
        return jsonify({
            "ok": True,
            "pid": FG_PROC.pid,
            "launcher": Path(launcher_exe).name,
            "gpu_target": gpu_target,
        })
    except Exception as exc:
        return jsonify({"ok": False, "message": str(exc)}), 500


@app.route("/api/framegen/stop", methods=["POST"])
def api_framegen_stop():
    global FG_PROC
    try:
        FG_STOP_FLAG.write_text("stop", encoding="utf-8")
    except Exception:
        pass
    if FG_PROC is not None:
        try:
            FG_PROC.wait(timeout=2.0)
        except Exception:
            try:
                FG_PROC.terminate()
            except Exception:
                pass
        FG_PROC = None
    return jsonify({"ok": True})


@app.route("/api/version")
def api_version():
    return jsonify({"version": APP_VERSION, "name": "Dual-GPU Productivity Studio"})


@app.route("/api/daemon/state")
def api_daemon_state():
    data: Dict[str, Any] = {
        "daemon_running": False,
        "pid": None,
        "active_game": None,
        "framegen_running": False,
    }
    if DAEMON_STATUS_FILE.exists():
        try:
            saved = json.loads(DAEMON_STATUS_FILE.read_text(encoding="utf-8"))
            age = time.time() - float(saved.get("updated_at", 0))
            data.update(saved)
            data["daemon_running"] = age < 15.0
        except Exception:
            pass
    return jsonify(data)


@app.route("/api/daemon/start", methods=["POST"])
def api_daemon_start():
    if not DAEMON_SCRIPT.exists():
        return jsonify({"ok": False, "message": "auto_game_daemon.py not found"}), 500
    py_exe = shutil.which("pythonw") or sys.executable
    try:
        proc = subprocess.Popen([py_exe, str(DAEMON_SCRIPT)], cwd=str(BASE_DIR), creationflags=NO_WINDOW)
        return jsonify({"ok": True, "pid": proc.pid})
    except Exception as exc:
        return jsonify({"ok": False, "message": str(exc)}), 500


@app.route("/api/daemon/stop", methods=["POST"])
def api_daemon_stop():
    ps = (
        "Get-CimInstance Win32_Process | "
        "Where-Object { $_.Name -like 'python*' -and $_.CommandLine -like '*auto_game_daemon.py*' } | "
        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
    )
    run_ps(ps, timeout=8)
    try:
        if DAEMON_STATUS_FILE.exists():
            DAEMON_STATUS_FILE.unlink(missing_ok=True)
    except Exception:
        pass
    return jsonify({"ok": True})


if __name__ == "__main__":
    port = int(os.environ.get("DUAL_GPU_PORT", "5055"))
    print(f"Dual-GPU Productivity Studio running at http://127.0.0.1:{port}")
    app.run(host="127.0.0.1", port=port, debug=False, threaded=True)
