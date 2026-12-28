# Dual-GPU Productivity Studio

A lightweight, open-source Windows desktop app that puts **both your integrated GPU (iGPU) and discrete GPU (dGPU)** to work together for gaming, media encoding, and everyday multitasking.

Works on **any Windows 10/11 laptop or PC** with an iGPU + dGPU:
- **Intel + NVIDIA** (UHD/Iris + RTX/GTX)
- **AMD + NVIDIA** (Radeon Graphics / 680M–890M + RTX/GTX)
- **Intel + AMD** (UHD/Iris + Radeon RX)
- **AMD + AMD** (Radeon iGPU + Radeon RX)

---

## Features

1. **Game & Auto-Boost Orchestrator**
   - Automatically detects games across **Steam**, **Epic**, **Riot**, **Xbox**, **Battle.net**, **Ubisoft**, **EA**, and standalone `Games\` folders on all drives.
   - Pins games/3D/CAD/AI workloads to the **dGPU** while offloading browsers, chat, media, and overlays to the **iGPU**.
   - Optional **Auto-Guardian** mode watches continuously in the background.

2. **Open Frame Gen & Spatial Upscaler v2 (OpenGL GLSL)**
   - 100% original, from-scratch single-pass **OpenGL GLSL fragment shader** built with public Windows APIs (`gdi32.StretchBlt` + `WDA_EXCLUDEFROMCAPTURE`) and `PySide6`.
   - **2× Adaptive Motion-Weighted Interpolation**, **2× Linear Blend**, and **1× CAS-style Edge-Adaptive Sharpening**.
   - DPI-aware (`PER_MONITOR_AWARE_V2`) for sharp 1:1 capture on 100%–200% laptop displays.
   - Silent **Auto-Game Daemon** (`auto_game_daemon.py`) automatically displays the click-through overlay and top-left `FG +XX FPS` HUD badge when any game launches, and closes it when the game exits.

3. **Live Dual-GPU Monitor**
   - Real-time utilization %, VRAM / shared memory, temperature, power draw, active engine breakdown, rolling 60-sample SVG chart, and per-process GPU attribution.

4. **Smart Windows Per-App GPU Router**
   - Manages native `HKCU\Software\Microsoft\DirectX\UserGpuPreferences` (no admin rights required).
   - One-click **Free-dGPU Preset** plus automatic JSON backup & restore.

5. **Parallel Dual-GPU Batch Media Encoder**
   - Runs **FFmpeg** simultaneously across **NVIDIA NVENC**, **Intel QuickSync (QSV)**, and **AMD AMF** using dynamic work-stealing.
   - Supports H.264, HEVC, and AV1 (based on hardware support).
   - Built-in **Run Dual-GPU Benchmark** generates a synthetic 1080p60 test clip and measures live parallel speedup across both GPUs.

---

## Quick Start

1. **Clone or download** this repository.
2. Double-click **`setup.bat`** (installs `flask`, `numpy`, `PySide6`, checks `ffmpeg`, and adds the optional Auto-Game Daemon startup launcher).
3. Double-click **`launch.bat`** to open **Dual-GPU Productivity Studio** in a standalone desktop window.

### Manual Install
```powershell
pip install -r requirements.txt
python app.py
```
Then open `http://127.0.0.1:5055`.

### Optional: FFmpeg (for Dual-GPU Batch Encoder)
```powershell
winget install Gyan.FFmpeg
```

---

## Honest Note on Dual-GPU Gaming & MUX Switches

- Windows and most games render a single game's 3D frames on **one GPU**. The real performance gain comes from keeping **100% of the game on the dGPU** while offloading background apps, video decode, overlays, and encoding (**QuickSync / AMF**) onto the **iGPU**.
- On laptops with a **MUX switch** in *Ultimate / dGPU-only* mode (or when playing on an external monitor physically wired to the dGPU), OpenGL/DirectX swapchains present on the dGPU. Switch to **Standard / MSHybrid / Optimus** mode to route the Open Frame Gen shader and display presentation through the iGPU.
- **Open Frame Gen v2** is an educational/experimental spatial & motion-weighted interpolation prototype built solely on public APIs — it is not affiliated with or reverse engineered from any commercial software.

---

## License

[MIT](LICENSE)
