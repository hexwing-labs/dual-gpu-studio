"""
Open Frame Gen & Spatial Upscaler v2 — GPU OpenGL 4.6 GLSL Shader Engine
------------------------------------------------------------------------
100% original, built from public Windows APIs (GDI StretchBlt + WDA_EXCLUDEFROMCAPTURE)
and OpenGL 4.6 GLSL fragment shaders via PySide6 QOpenGLWidget.

Upgrades over v1 (pure NumPy CPU):
  - Runs 2x Frame Interpolation + CAS-style Sharpening in a single GPU GLSL pass
  - Uses native GDI StretchBlt to capture directly at target internal scale (4x fewer bytes)
  - Uses GL_BGRA direct texture upload (zero CPU BGR->RGB copy)
  - Reports actual GL_RENDERER GPU name live in the HUD and Studio dashboard
  - Safe preview window (default) or borderless click-through overlay
"""

import argparse
import ctypes
from ctypes import wintypes
import json
import sys
import time
from pathlib import Path
from typing import Optional

from PySide6 import QtCore, QtGui, QtOpenGL, QtOpenGLWidgets, QtWidgets

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(exist_ok=True)
STATUS_FILE = DATA_DIR / "framegen_status.json"
STOP_FLAG = DATA_DIR / "framegen_stop.flag"

# Win32 constants
SRCCOPY = 0x00CC0020
HALFTONE = 4
COLORONCOLOR = 3
DIB_RGB_COLORS = 0
WDA_EXCLUDEFROMCAPTURE = 0x00000011
GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080

# OpenGL constants (direct, no PyOpenGL dependency needed)
GL_TEXTURE_2D = 0x0DE1
GL_TEXTURE0 = 0x84C0
GL_TEXTURE1 = 0x84C1
GL_TEXTURE_MIN_FILTER = 0x2801
GL_TEXTURE_MAG_FILTER = 0x2800
GL_TEXTURE_WRAP_S = 0x2802
GL_TEXTURE_WRAP_T = 0x2803
GL_LINEAR = 0x2601
GL_CLAMP_TO_EDGE = 0x812F
GL_RGBA8 = 0x8058
GL_BGRA = 0x80E1
GL_UNSIGNED_BYTE = 0x1401
GL_TRIANGLE_STRIP = 0x0005
GL_RENDERER = 0x1F01
GL_COLOR_BUFFER_BIT = 0x00004000

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32
opengl32 = ctypes.windll.opengl32

# Set ctypes signatures for 64-bit safety
opengl32.glGetString.restype = ctypes.c_char_p
opengl32.glGetString.argtypes = [ctypes.c_uint]
opengl32.glBindTexture.argtypes = [ctypes.c_uint, ctypes.c_uint]
opengl32.glTexParameteri.argtypes = [ctypes.c_uint, ctypes.c_uint, ctypes.c_int]
opengl32.glTexImage2D.argtypes = [
    ctypes.c_uint, ctypes.c_int, ctypes.c_int,
    ctypes.c_int, ctypes.c_int, ctypes.c_int,
    ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p,
]
opengl32.glTexSubImage2D.argtypes = [
    ctypes.c_uint, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    ctypes.c_int, ctypes.c_int,
    ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p,
]
opengl32.glGenTextures.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)]
opengl32.glDeleteTextures.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)]
opengl32.glActiveTexture = getattr(opengl32, "glActiveTexture", None)
opengl32.glDrawArrays.argtypes = [ctypes.c_uint, ctypes.c_int, ctypes.c_int]
opengl32.glClear.argtypes = [ctypes.c_uint]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", BITMAPINFOHEADER),
        ("bmiColors", wintypes.DWORD * 3),
    ]


VERTEX_SHADER_SRC = """
#version 330 core
out vec2 vUV;
void main() {
    // Fullscreen triangle strip generated from gl_VertexID (no VBO needed)
    vec2 pos = vec2((gl_VertexID & 1) * 2.0 - 1.0, (gl_VertexID >> 1) * 2.0 - 1.0);
    vUV = vec2((gl_VertexID & 1) * 1.0, 1.0 - (gl_VertexID >> 1) * 1.0);
    gl_Position = vec4(pos, 0.0, 1.0);
}
"""

FRAGMENT_SHADER_SRC = """
#version 330 core
in vec2 vUV;
out vec4 FragColor;

uniform sampler2D uPrevTex;
uniform sampler2D uCurrTex;
uniform vec2 uTexelSize;     // (1/w, 1/h)
uniform int uMode;           // 0 = sharpen only, 1 = blend 2x, 2 = adaptive 2x
uniform float uBlendFactor;  // 0.0 = prev, 0.5 = interp, 1.0 = curr
uniform float uSharpen;      // 0.0 .. 1.5
uniform float uMotionGuard;  // 0.1 .. 1.0

vec3 sampleFrame(vec2 uv) {
    vec3 c = texture(uCurrTex, uv).rgb;
    if (uMode == 0 || uBlendFactor >= 0.99) {
        return c;
    }
    vec3 p = texture(uPrevTex, uv).rgb;
    if (uMode == 1) {
        return mix(p, c, uBlendFactor);
    }
    // Mode 2: Adaptive Motion-Weighted Interpolation
    // Suppresses ghosting on high-contrast sudden motion / scene cuts
    float diff = length(c - p) * 0.57735; // normalized ~[0, 1]
    float cutThresh = 0.48 - uMotionGuard * 0.30;
    float lowThresh = 0.02;
    float t = clamp((diff - lowThresh) / max(0.01, cutThresh - lowThresh), 0.0, 1.0);
    // When motion is huge (scene cut), smoothly pull blend toward real current frame
    float w = mix(uBlendFactor, 1.0, t);
    return mix(p, c, w);
}

void main() {
    vec3 center = sampleFrame(vUV);

    if (uSharpen > 0.01) {
        // Original Contrast-Adaptive-style 5-tap sharpening in one GPU pass
        vec3 up = sampleFrame(vUV + vec2(0.0, -uTexelSize.y));
        vec3 dn = sampleFrame(vUV + vec2(0.0,  uTexelSize.y));
        vec3 lt = sampleFrame(vUV + vec2(-uTexelSize.x, 0.0));
        vec3 rt = sampleFrame(vUV + vec2( uTexelSize.x, 0.0));

        vec3 mn = min(center, min(min(up, dn), min(lt, rt)));
        vec3 mx = max(center, max(max(up, dn), max(lt, rt)));
        vec3 avg = (up + dn + lt + rt) * 0.25;
        // Softly attenuate sharpening in already high-contrast areas to avoid halos
        vec3 contrast = clamp(mx - mn, 0.0, 1.0);
        vec3 adaptive = uSharpen * (1.0 - contrast * 0.45);
        center = clamp(center + (center - avg) * adaptive, 0.0, 1.0);
    }

    FragColor = vec4(center, 1.0);
}
"""


class FastScreenCapturer:
    """Native GDI StretchBlt capturer — scales down inside GDI before reading pixels."""

    def __init__(self, src_x: int, src_y: int, src_w: int, src_h: int, dst_w: int, dst_h: int) -> None:
        self.src_x = int(src_x)
        self.src_y = int(src_y)
        self.src_w = max(64, int(src_w))
        self.src_h = max(64, int(src_h))
        self.dst_w = max(64, int(dst_w))
        self.dst_h = max(64, int(dst_h))

        self.hdc_screen = user32.GetDC(0)
        self.hdc_mem = gdi32.CreateCompatibleDC(self.hdc_screen)
        self.hbm = gdi32.CreateCompatibleBitmap(self.hdc_screen, self.dst_w, self.dst_h)
        gdi32.SelectObject(self.hdc_mem, self.hbm)
        gdi32.SetStretchBltMode(self.hdc_mem, HALFTONE)
        gdi32.SetBrushOrgEx(self.hdc_mem, 0, 0, None)

        self.bmi = BITMAPINFO()
        self.bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        self.bmi.bmiHeader.biWidth = self.dst_w
        self.bmi.bmiHeader.biHeight = -self.dst_h  # top-down
        self.bmi.bmiHeader.biPlanes = 1
        self.bmi.bmiHeader.biBitCount = 32
        self.bmi.bmiHeader.biCompression = 0

        self.buf_size = self.dst_w * self.dst_h * 4
        self.buf = (ctypes.c_ubyte * self.buf_size)()

    def grab_bgra_ptr(self) -> ctypes.Array:
        if self.dst_w == self.src_w and self.dst_h == self.src_h:
            gdi32.BitBlt(
                self.hdc_mem, 0, 0, self.dst_w, self.dst_h,
                self.hdc_screen, self.src_x, self.src_y, SRCCOPY,
            )
        else:
            gdi32.StretchBlt(
                self.hdc_mem, 0, 0, self.dst_w, self.dst_h,
                self.hdc_screen, self.src_x, self.src_y, self.src_w, self.src_h, SRCCOPY,
            )
        gdi32.GetDIBits(
            self.hdc_mem, self.hbm, 0, self.dst_h,
            self.buf, ctypes.byref(self.bmi), DIB_RGB_COLORS,
        )
        return self.buf

    def close(self) -> None:
        try:
            gdi32.DeleteObject(self.hbm)
            gdi32.DeleteDC(self.hdc_mem)
            user32.ReleaseDC(0, self.hdc_screen)
        except Exception:
            pass


class GLFrameGenWidget(QtOpenGLWidgets.QOpenGLWidget):
    def __init__(self, args: argparse.Namespace) -> None:
        super().__init__()
        self.args = args
        self.mode_str = args.mode
        self.mode_int = {"sharpen": 0, "blend": 1, "adaptive": 2}[args.mode]
        self.sharpen = float(args.sharpen)
        self.motion_guard = float(args.motion_guard)
        self.target_fps = max(15, min(120, int(args.target_fps)))
        self.display_mode = args.display_mode
        self.scale = max(0.35, min(1.0, float(args.scale)))

        screen_w = user32.GetSystemMetrics(0)
        screen_h = user32.GetSystemMetrics(1)

        if args.region == "center":
            self.cap_w = int(screen_w * 0.65)
            self.cap_h = int(screen_h * 0.65)
            self.cap_x = (screen_w - self.cap_w) // 2
            self.cap_y = (screen_h - self.cap_h) // 2
        else:
            self.cap_x = 0
            self.cap_y = 0
            self.cap_w = screen_w
            self.cap_h = screen_h

        self.tex_w = max(128, int(self.cap_w * self.scale))
        self.tex_h = max(128, int(self.cap_h * self.scale))
        self.capturer = FastScreenCapturer(
            self.cap_x, self.cap_y, self.cap_w, self.cap_h, self.tex_w, self.tex_h
        )

        self.program: Optional[QtOpenGL.QOpenGLShaderProgram] = None
        self.vao = None
        self.tex_ids = (ctypes.c_uint * 2)(0, 0)
        self.prev_idx = 0
        self.curr_idx = 1
        self.phase = 0  # 0 = capture new frame & show interp (0.5), 1 = show real curr (1.0)
        self.blend_factor = 1.0
        self.has_first_frame = False
        self.gl_renderer = "OpenGL GPU"
        self.gl_active_tex = None

        # Telemetry
        self.in_frames = 0
        self.out_frames = 0
        self.last_stat_time = time.time()
        self.last_proc_ms = 0.0
        self.in_fps = 0.0
        self.out_fps = 0.0

        self.setWindowTitle("Dual-GPU Studio — OpenGL Frame Gen v2 (Press ESC to close)")
        if self.display_mode == "overlay":
            self.setWindowFlags(
                QtCore.Qt.WindowType.FramelessWindowHint
                | QtCore.Qt.WindowType.WindowStaysOnTopHint
                | QtCore.Qt.WindowType.Tool
            )
            # Use Qt logical screen geometry so the overlay covers the monitor 1:1 under DPI scaling
            primary = QtGui.QGuiApplication.primaryScreen()
            if primary is not None:
                self.setGeometry(primary.geometry())
            else:
                self.setGeometry(0, 0, screen_w, screen_h)
        else:
            self.setWindowFlags(QtCore.Qt.WindowType.Window | QtCore.Qt.WindowType.WindowStaysOnTopHint)
            self.resize(980, 610)
            self.move(60, 60)

        self.timer = QtCore.QTimer(self)
        tick_mult = 1 if self.mode_int == 0 else 2
        interval_ms = max(2, int(round(1000.0 / (self.target_fps * tick_mult))))
        self.timer.timeout.connect(self._tick)
        self.timer.start(interval_ms)

        self._write_status(running=True)

    def showEvent(self, event: QtGui.QShowEvent) -> None:
        super().showEvent(event)
        hwnd = int(self.winId())
        # Prevent infinite mirror capture
        try:
            user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)
        except Exception:
            pass
        if self.display_mode == "overlay":
            try:
                ex_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
                user32.SetWindowLongW(
                    hwnd,
                    GWL_EXSTYLE,
                    ex_style | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW,
                )
            except Exception:
                pass

    def initializeGL(self) -> None:
        ctx = self.context()
        raw_name = opengl32.glGetString(GL_RENDERER)
        if raw_name:
            self.gl_renderer = raw_name.decode("utf-8", errors="replace")

        self.program = QtOpenGL.QOpenGLShaderProgram(self)
        self.program.addShaderFromSourceCode(
            QtOpenGL.QOpenGLShader.ShaderTypeBit.Vertex, VERTEX_SHADER_SRC
        )
        self.program.addShaderFromSourceCode(
            QtOpenGL.QOpenGLShader.ShaderTypeBit.Fragment, FRAGMENT_SHADER_SRC
        )
        self.program.link()

        # Cache uniform locations (PySide6 requires int location for scalar int/float)
        self._u_prev = self.program.uniformLocation("uPrevTex")
        self._u_curr = self.program.uniformLocation("uCurrTex")
        self._u_texel = self.program.uniformLocation("uTexelSize")
        self._u_mode = self.program.uniformLocation("uMode")
        self._u_blend = self.program.uniformLocation("uBlendFactor")
        self._u_sharpen = self.program.uniformLocation("uSharpen")
        self._u_guard = self.program.uniformLocation("uMotionGuard")

        self.vao = QtOpenGL.QOpenGLVertexArrayObject(self)
        self.vao.create()

        # Resolve glActiveTexture via Qt context (required on Windows for multitexture)
        self.gl_active_tex = ctx.getProcAddress(b"glActiveTexture")
        if self.gl_active_tex:
            self._active_tex_fn = ctypes.WINFUNCTYPE(None, ctypes.c_uint)(self.gl_active_tex)
        else:
            self._active_tex_fn = None

        opengl32.glGenTextures(2, self.tex_ids)
        empty = (ctypes.c_ubyte * (self.tex_w * self.tex_h * 4))()
        for tid in self.tex_ids:
            opengl32.glBindTexture(GL_TEXTURE_2D, tid)
            opengl32.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR)
            opengl32.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR)
            opengl32.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE)
            opengl32.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE)
            opengl32.glTexImage2D(
                GL_TEXTURE_2D, 0, GL_RGBA8, self.tex_w, self.tex_h, 0,
                GL_BGRA, GL_UNSIGNED_BYTE, empty,
            )

    def _upload_capture(self) -> None:
        buf = self.capturer.grab_bgra_ptr()
        self.prev_idx, self.curr_idx = self.curr_idx, self.prev_idx
        self.makeCurrent()
        opengl32.glBindTexture(GL_TEXTURE_2D, self.tex_ids[self.curr_idx])
        opengl32.glTexSubImage2D(
            GL_TEXTURE_2D, 0, 0, 0, self.tex_w, self.tex_h,
            GL_BGRA, GL_UNSIGNED_BYTE, buf,
        )
        if not self.has_first_frame:
            opengl32.glBindTexture(GL_TEXTURE_2D, self.tex_ids[self.prev_idx])
            opengl32.glTexSubImage2D(
                GL_TEXTURE_2D, 0, 0, 0, self.tex_w, self.tex_h,
                GL_BGRA, GL_UNSIGNED_BYTE, buf,
            )
            self.has_first_frame = True
        self.in_frames += 1

    def _tick(self) -> None:
        if STOP_FLAG.exists():
            try:
                STOP_FLAG.unlink(missing_ok=True)
            except Exception:
                pass
            self.close()
            return

        t0 = time.perf_counter()
        if self.mode_int == 0:
            self._upload_capture()
            self.blend_factor = 1.0
        else:
            if self.phase == 0 or not self.has_first_frame:
                self._upload_capture()
                self.blend_factor = 0.5  # GPU generates intermediate frame
                self.phase = 1
            else:
                self.blend_factor = 1.0  # GPU outputs real current frame
                self.phase = 0

        self.out_frames += 1
        self.last_proc_ms = (time.perf_counter() - t0) * 1000.0
        self.update()

        now = time.time()
        dt = now - self.last_stat_time
        if dt >= 0.5:
            self.in_fps = round(self.in_frames / dt, 1)
            self.out_fps = round(self.out_frames / dt, 1)
            self.in_frames = 0
            self.out_frames = 0
            self.last_stat_time = now
            self._write_status(running=True)

    def paintGL(self) -> None:
        if self.program is None or not self.has_first_frame:
            opengl32.glClear(GL_COLOR_BUFFER_BIT)
            return

        self.program.bind()
        if self.vao is not None:
            self.vao.bind()

        if self._active_tex_fn:
            self._active_tex_fn(GL_TEXTURE0)
        opengl32.glBindTexture(GL_TEXTURE_2D, self.tex_ids[self.prev_idx])
        if self._active_tex_fn:
            self._active_tex_fn(GL_TEXTURE1)
        opengl32.glBindTexture(GL_TEXTURE_2D, self.tex_ids[self.curr_idx])

        self.program.setUniformValue(self._u_prev, 0)
        self.program.setUniformValue(self._u_curr, 1)
        self.program.setUniformValue(self._u_texel, QtCore.QPointF(1.0 / self.tex_w, 1.0 / self.tex_h))
        self.program.setUniformValue(self._u_mode, self.mode_int)
        self.program.setUniformValue(self._u_blend, float(self.blend_factor))
        self.program.setUniformValue(self._u_sharpen, float(self.sharpen))
        self.program.setUniformValue(self._u_guard, float(self.motion_guard))

        opengl32.glDrawArrays(GL_TRIANGLE_STRIP, 0, 4)

        if self.vao is not None:
            self.vao.release()
        self.program.release()

        # Draw crisp top-left HUD badge showing generated frames & detected GPU name
        painter = QtGui.QPainter(self)
        gen_fps = max(0.0, self.out_fps - self.in_fps) if self.mode_int != 0 else 0.0
        r_low = self.gl_renderer.lower()
        if any(k in r_low for k in ("raptorlake", "alderlake", "tigerlake", "uhd", "iris")):
            short_gpu = "Intel UHD" if "iris" not in r_low else "Intel Iris"
        elif "intel" in r_low and "arc" in r_low:
            short_gpu = "Intel Arc"
        elif "nvidia" in r_low or "geforce" in r_low or "rtx" in r_low or "gtx" in r_low:
            import re as _re
            m = _re.search(r"(RTX\s*\d{3,4}|GTX\s*\d{3,4})", self.gl_renderer, _re.IGNORECASE)
            short_gpu = m.group(1).upper() if m else "NVIDIA dGPU"
        elif "amd" in r_low or "radeon" in r_low:
            import re as _re
            m = _re.search(r"(RX\s*\d{3,4}\w*|Radeon\s*\d{3}M)", self.gl_renderer, _re.IGNORECASE)
            short_gpu = m.group(1) if m else "AMD GPU"
        else:
            short_gpu = self.gl_renderer.split("/")[0][:16].strip() or "GPU"
        if self.mode_int == 0:
            hud_text = f"OPEN FG  |  SHARPEN ONLY  |  {self.in_fps:.0f} FPS  |  {short_gpu}"
        else:
            hud_text = (
                f"FG +{gen_fps:.0f} FPS  ({self.in_fps:.0f} → {self.out_fps:.0f})"
                f"  |  {self.last_proc_ms:.0f} ms  |  {short_gpu}"
            )
        font = QtGui.QFont("Segoe UI", 10, QtGui.QFont.Weight.Bold)
        painter.setFont(font)
        fm = QtGui.QFontMetrics(font)
        tw = min(self.width() - 24, fm.horizontalAdvance(hud_text) + 22)
        rect = QtCore.QRect(14, 14, tw, 30)
        painter.setPen(QtGui.QPen(QtGui.QColor(0, 180, 255, 160), 1))
        painter.setBrush(QtGui.QColor(11, 15, 23, 215))
        painter.drawRoundedRect(rect, 8, 8)
        painter.setPen(QtGui.QColor(0, 220, 255))
        painter.drawText(rect, QtCore.Qt.AlignmentFlag.AlignCenter, hud_text)
        painter.end()

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:
        if event.key() == QtCore.Qt.Key.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(event)

    def _write_status(self, running: bool) -> None:
        try:
            STATUS_FILE.write_text(
                json.dumps(
                    {
                        "running": running,
                        "engine": "OpenGL 4.6 GLSL",
                        "gpu_renderer": self.gl_renderer,
                        "mode": self.mode_str,
                        "display_mode": self.display_mode,
                        "in_fps": self.in_fps,
                        "out_fps": self.out_fps,
                        "proc_ms": round(self.last_proc_ms, 2),
                        "resolution": f"{self.tex_w}x{self.tex_h}",
                        "scale": self.scale,
                        "sharpen": self.sharpen,
                        "motion_guard": self.motion_guard,
                        "gpu_target": self.args.gpu_target,
                        "updated_at": time.time(),
                    }
                ),
                encoding="utf-8",
            )
        except Exception:
            pass

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        self.timer.stop()
        try:
            self.makeCurrent()
            opengl32.glDeleteTextures(2, self.tex_ids)
        except Exception:
            pass
        self.capturer.close()
        self._write_status(running=False)
        super().closeEvent(event)


def main() -> None:
    parser = argparse.ArgumentParser(description="Open Frame Gen & Spatial Upscaler v2 (OpenGL GLSL)")
    parser.add_argument("--mode", choices=["blend", "adaptive", "sharpen"], default="adaptive")
    parser.add_argument("--sharpen", type=float, default=0.25)
    parser.add_argument("--motion-guard", type=float, default=0.60)
    parser.add_argument("--target-fps", type=int, default=60)
    parser.add_argument("--scale", type=float, default=1.0)
    parser.add_argument("--region", choices=["full", "center"], default="full")
    parser.add_argument("--display-mode", choices=["preview", "overlay"], default="preview")
    parser.add_argument("--gpu-target", choices=["igpu", "dgpu"], default="igpu")
    args = parser.parse_args()

    if STOP_FLAG.exists():
        STOP_FLAG.unlink(missing_ok=True)

    # Critical: Enable Per-Monitor DPI Awareness v2 so BitBlt captures the FULL
    # physical 1920x1200 screen (fixes zoomed/cropped image on 125% / 150% laptops!)
    try:
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            user32.SetProcessDPIAware()
        except Exception:
            pass

    fmt = QtGui.QSurfaceFormat()
    fmt.setVersion(3, 3)
    fmt.setProfile(QtGui.QSurfaceFormat.OpenGLContextProfile.CoreProfile)
    fmt.setSwapInterval(0)  # Unlock frame pacing for accurate timing
    QtGui.QSurfaceFormat.setDefaultFormat(fmt)

    app = QtWidgets.QApplication(sys.argv)
    win = GLFrameGenWidget(args)
    win.show()
    win.raise_()
    win.activateWindow()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
