# Changelog

## v3.0.0
- Added **Auto-Game Daemon control panel** directly inside the **Game & Auto-Boost** tab (`/api/daemon/state`, `/api/daemon/start`, `/api/daemon/stop`).
- Added live **System RAM usage** (`GlobalMemoryStatusEx`, zero subprocess overhead) and **dGPU Thermal Status badge** (`Cool` / `Warm` / `Hot ≥83 °C`) in **Live Monitor**.
- Added `/api/version` endpoint and **`v3.0`** header badge.
- Cleaned up remaining hardcoded GPU strings in the dashboard UI for full portability across Intel + NVIDIA, AMD + NVIDIA, Intel + AMD, and AMD + AMD laptops/PCs.

## v2.0.0
- Upgraded **Open Frame Gen & Spatial Upscaler** to a single-pass **OpenGL 4.6 GLSL** GPU shader (`framegen_worker.py`) with `StretchBlt` capture, `PER_MONITOR_AWARE_V2` DPI handling, and dynamic GPU HUD naming.
- Added universal **AMD AMF** encoder support alongside **NVIDIA NVENC** and **Intel QuickSync (QSV)**.
- Added silent **Auto-Game Daemon** (`auto_game_daemon.py`) and portable **`setup.bat`**.

## v1.0.0
- Initial release with live dual-GPU monitor, Windows `UserGpuPreferences` app router, and parallel FFmpeg NVENC + QSV batch encoder.
