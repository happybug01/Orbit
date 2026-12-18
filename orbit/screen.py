"""Capture d'écran et géométrie des écrans, sans dépendance externe en Python.

Le principe est le même sur les trois systèmes : un petit outil du système écrit
une image PNG dans un fichier temporaire, on la réduit à une largeur raisonnable,
et on renvoie les octets. Aucun module à installer ; si aucun outil n'est
disponible, la fonction le dit clairement au lieu d'échouer en silence.

Formats : **PNG**, parce que Tk l'affiche nativement (`tk.PhotoImage`) et que les
navigateurs aussi. La taille est réduite (1280 px par défaut) pour rester dans un
budget raisonnable sur le canal chiffré.
"""

from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

IS_MAC = sys.platform == "darwin"
IS_WIN = os.name == "nt"
IS_LINUX = sys.platform.startswith("linux")

DEFAULT_MAX_WIDTH = 1280
TIMEOUT = 8.0


@dataclass
class Frame:
    """Une image prête à être envoyée."""

    data: bytes
    width: int
    height: int
    captured_at: float
    scale: float = 1.0  # pixels de l'image / points de l'écran

    def as_message(self, seq: int) -> dict:
        import base64

        return {
            "t": "screen",
            "kind": "frame",
            "seq": seq,
            "w": self.width,
            "h": self.height,
            "scale": round(self.scale, 4),
            "at": round(self.captured_at, 3),
            "data": base64.b64encode(self.data).decode("ascii"),
        }


# ---------------------------------------------------------------------------
# Géométrie de l'écran (en points, pour convertir les clics)
# ---------------------------------------------------------------------------


def _mac_display() -> dict | None:
    try:
        cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
        cg.CGMainDisplayID.restype = ctypes.c_uint32
        cg.CGDisplayPixelsWide.restype = ctypes.c_size_t
        cg.CGDisplayPixelsHigh.restype = ctypes.c_size_t

        class CGPoint(ctypes.Structure):
            _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]

        class CGSize(ctypes.Structure):
            _fields_ = [("width", ctypes.c_double), ("height", ctypes.c_double)]

        class CGRect(ctypes.Structure):
            _fields_ = [("origin", CGPoint), ("size", CGSize)]

        cg.CGDisplayBounds.restype = CGRect
        cg.CGDisplayBounds.argtypes = [ctypes.c_uint32]
        display = cg.CGMainDisplayID()
        bounds = cg.CGDisplayBounds(display)
        width = cg.CGDisplayPixelsWide(display)
        height = cg.CGDisplayPixelsHigh(display)
        points_w = float(bounds.size.width) or float(width)
        points_h = float(bounds.size.height) or float(height)
        return {
            "points_w": points_w,
            "points_h": points_h,
            "pixel_w": int(width),
            "pixel_h": int(height),
            "scale": float(width) / points_w if points_w else 1.0,
        }
    except Exception:
        return None


def _win_display() -> dict | None:
    try:
        user32 = ctypes.windll.user32
        user32.SetProcessDPIAware()
        width = int(user32.GetSystemMetrics(0))
        height = int(user32.GetSystemMetrics(1))
        return {
            "points_w": float(width),
            "points_h": float(height),
            "pixel_w": width,
            "pixel_h": height,
            "scale": 1.0,
        }
    except Exception:
        return None


def _linux_display() -> dict | None:
    try:
        x11 = ctypes.CDLL("libX11.so.6")
        x11.XOpenDisplay.restype = ctypes.c_void_p
        display = x11.XOpenDisplay(None)
        if not display:
            return None
        x11.XDisplayWidth.restype = ctypes.c_int
        x11.XDisplayHeight.restype = ctypes.c_int
        width = int(x11.XDisplayWidth(ctypes.c_void_p(display), 0))
        height = int(x11.XDisplayHeight(ctypes.c_void_p(display), 0))
        return {
            "points_w": float(width),
            "points_h": float(height),
            "pixel_w": width,
            "pixel_h": height,
            "scale": 1.0,
        }
    except Exception:
        return None


def display_info(refresh: bool = False) -> dict:
    """Taille de l'écran principal : pixels et points (pour mapper les clics)."""
    global _display_cache
    now = time.time()
    if not refresh and _display_cache and now - _display_cache[0] < 20:
        return _display_cache[1]
    if IS_MAC:
        info = _mac_display()
    elif IS_WIN:
        info = _win_display()
    else:
        info = _linux_display()
    info = info or {"points_w": 1280.0, "points_h": 800.0, "pixel_w": 1280, "pixel_h": 800, "scale": 1.0}
    _display_cache = (now, info)
    return info


_display_cache: tuple[float, dict] | None = None


# ---------------------------------------------------------------------------
# Capture
# ---------------------------------------------------------------------------


def _has(command: str) -> bool:
    return shutil.which(command) is not None


def backend() -> str | None:
    """Nom du backend de capture disponible, ou None."""
    if IS_MAC:
        return "screencapture" if _has("screencapture") else None
    if IS_WIN:
        return "powershell" if (_has("powershell") or _has("pwsh")) else None
    for candidate in ("gnome-screenshot", "grim", "import", "scrot", "spectacle", "xwd"):
        if _has(candidate):
            return candidate
    return None


def available() -> tuple[bool, str]:
    """(disponible, explication lisible)."""
    name = backend()
    if name is None:
        if IS_LINUX:
            return False, "aucun outil de capture (installe gnome-screenshot, grim, ImageMagick ou scrot)"
        return False, "aucun outil de capture disponible sur ce système"
    if IS_MAC:
        return True, "screencapture (autorisation « Enregistrement de l'écran » requise)"
    if IS_WIN:
        return True, "PowerShell + System.Drawing"
    return True, name


def screen_size() -> tuple[int, int]:
    info = display_info()
    return int(info["pixel_w"]), int(info["pixel_h"])


def capture(max_width: int = DEFAULT_MAX_WIDTH, timeout: float = TIMEOUT) -> Frame | None:
    """Capture l'écran principal en PNG, réduit à ``max_width`` pixels de large."""
    if backend() is None:
        return None
    with tempfile.TemporaryDirectory(prefix="orbit-screen-") as folder:
        raw = Path(folder) / "raw.png"
        small = Path(folder) / "small.png"
        ok = False
        if IS_MAC:
            ok = _capture_mac(raw, timeout)
        elif IS_WIN:
            ok = _capture_windows(raw, timeout)
        else:
            ok = _capture_linux(raw, timeout)
        if not ok or not raw.exists() or raw.stat().st_size < 100:
            return None
        size = _resize(raw, small, max_width)
        target = small if small.exists() else raw
        try:
            data = target.read_bytes()
        except OSError:
            return None
        if not size:
            size = _png_size(data)
        width, height = size
        info = display_info(refresh=True)
        scale = (width / info["points_w"]) if info["points_w"] else 1.0
        return Frame(data=data, width=width, height=height, captured_at=time.time(), scale=scale)


def _capture_mac(target: Path, timeout: float) -> bool:
    return _run(["screencapture", "-x", "-t", "png", str(target)], timeout) == 0


def _capture_windows(target: Path, timeout: float) -> bool:
    shell = shutil.which("powershell") or shutil.which("pwsh") or "powershell"
    script = (
        "Add-Type -AssemblyName System.Windows.Forms,System.Drawing;"
        "$b=[System.Windows.Forms.SystemInformation]::VirtualScreen;"
        "$bmp=New-Object System.Drawing.Bitmap $b.Width,$b.Height;"
        "$g=[System.Drawing.Graphics]::FromImage($bmp);"
        "$g.CopyFromScreen($b.X,$b.Y,0,0,$bmp.Size);"
        f"$bmp.Save('{target}',[System.Drawing.Imaging.ImageFormat]::Png);"
        "$g.Dispose();$bmp.Dispose()"
    )
    return _run([shell, "-NoProfile", "-NonInteractive", "-Command", script], timeout) == 0


def _capture_linux(target: Path, timeout: float) -> bool:
    name = backend()
    if name == "gnome-screenshot":
        return _run(["gnome-screenshot", "-f", str(target)], timeout) == 0
    if name == "grim":
        return _run(["grim", str(target)], timeout) == 0
    if name == "scrot":
        return _run(["scrot", "-o", str(target)], timeout) == 0
    if name == "spectacle":
        return _run(["spectacle", "-b", "-n", "-o", str(target)], timeout) == 0
    if name == "import":
        return _run(["import", "-window", "root", str(target)], timeout) == 0
    if name == "xwd":
        if not _has("convert"):
            return False
        if _run(["xwd", "-root", "-silent", "-out", str(target)], timeout) != 0:
            return False
        converted = target.with_suffix(".converted.png")
        if _run(["convert", str(target), str(converted)], timeout) != 0:
            return False
        os.replace(converted, target)
        return True
    return False


def _resize(source: Path, target: Path, max_width: int) -> tuple[int, int] | None:
    """Réduit l'image et renvoie ses dimensions finales."""
    max_width = max(320, int(max_width))
    if IS_MAC and _has("sips"):
        if _run(["sips", "-Z", str(max_width), str(source), "--out", str(target)], 10.0) == 0:
            return _png_size(target.read_bytes())
    if _has("convert"):
        if _run(["convert", str(source), "-resize", f"{max_width}x>", str(target)], 10.0) == 0:
            return _png_size(target.read_bytes())
    if not target.exists():
        shutil.copy2(source, target)
    return _png_size(target.read_bytes())


def png_size(data: bytes) -> tuple[int, int] | None:
    """Dimensions d'un PNG (None si ce n'en est pas un)."""
    return _png_size(data)


def _png_size(data: bytes) -> tuple[int, int] | None:
    """Largeur et hauteur lues dans l'en-tête IHDR d'un PNG."""
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        return None
    width = int.from_bytes(data[16:20], "big")
    height = int.from_bytes(data[20:24], "big")
    if width <= 0 or height <= 0:
        return None
    return width, height


def _run(command: list[str], timeout: float) -> int:
    try:
        done = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
        )
        return done.returncode
    except (OSError, subprocess.SubprocessError):
        return -1


# ---------------------------------------------------------------------------
# Boucle de partage (utilisée par le nœud)
# ---------------------------------------------------------------------------


class Capturer:
    """Capture en série, au rythme demandé, avec saut de trame si l'on est en retard.

    Une seule capture à la fois : la cadence réelle est celle du système, et la
    boucle ne s'empile jamais.
    """

    def __init__(self, max_width: int = DEFAULT_MAX_WIDTH, fps: float = 3.0):
        self.max_width = max(320, min(3840, int(max_width)))
        self.fps = max(0.5, min(30.0, float(fps)))
        self._lock = threading.Lock()
        self.frames = 0
        self.last_error = ""

    @property
    def interval(self) -> float:
        return 1.0 / self.fps

    def grab(self) -> Frame | None:
        if not self._lock.acquire(blocking=False):
            return None
        try:
            frame = capture(self.max_width)
            if frame is None:
                self.last_error = "capture impossible (autorisation ou outil absent)"
            else:
                self.frames += 1
                self.last_error = ""
            return frame
        finally:
            self._lock.release()

    def summary(self) -> dict:
        ok, reason = available()
        return {
            "available": ok,
            "backend": backend() or "",
            "reason": reason,
            "fps": self.fps,
            "max_width": self.max_width,
            "frames": self.frames,
            "error": self.last_error,
        }
