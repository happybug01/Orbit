"""Contrôle d'un appareil à distance : souris et clavier injectés localement.

Sur macOS et Windows, tout passe par ``ctypes`` et les bibliothèques du système
(CoreGraphics, user32) : aucune dépendance à installer. Sur Linux, l'injection
passe par ``xdotool`` ou, à défaut, par XTest via ``ctypes``.

Rien de tout cela n'est actif par défaut : le contrôle n'est possible qu'après
un accord explicite de la personne devant l'appareil (voir ``node.py``), et
macOS exige en plus l'autorisation « Accessibilité » pour Orbit.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import os
import shutil
import subprocess
import sys
import time

IS_MAC = sys.platform == "darwin"
IS_WIN = os.name == "nt"
IS_LINUX = sys.platform.startswith("linux")

# ---------------------------------------------------------------------------
# Disponibilité et autorisations
# ---------------------------------------------------------------------------

_last_error = ""


def last_error() -> str:
    return _last_error


def _fail(message: str) -> bool:
    global _last_error
    _last_error = message
    return False


def _ok() -> bool:
    global _last_error
    _last_error = ""
    return True


def permission() -> tuple[bool, str]:
    """(autorisé, explication). Sur macOS : autorisation « Accessibilité »."""
    if IS_MAC:
        try:
            services = ctypes.CDLL(
                "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices"
            )
            services.AXIsProcessTrusted.restype = ctypes.c_bool
            trusted = bool(services.AXIsProcessTrusted())
        except Exception:
            return False, "API d'accessibilité indisponible"
        if not trusted:
            return False, (
                "autorise Orbit dans Réglages Système ▸ Confidentialité et sécurité ▸ Accessibilité"
            )
        return True, "autorisation « Accessibilité » accordée"
    if IS_WIN:
        try:
            ctypes.windll.user32
        except Exception:
            return False, "user32 indisponible"
        return True, "injection Win32 (user32)"
    if IS_LINUX:
        backend = _linux_backend()
        if backend == "ydotool":
            return True, "ydotool (Wayland ou X11)"
        if backend == "xdotool":
            return True, "xdotool (X11)"
        if backend == "xtest":
            return True, "XTest (X11)"
        if backend == "wtype":
            return True, "wtype (Wayland : clavier seulement, pas la souris)"
        return False, "installe ydotool (Wayland) ou xdotool (X11)"
    return False, "système non pris en charge"


def available() -> tuple[bool, str]:
    ok, reason = permission()
    return ok, reason


# ---------------------------------------------------------------------------
# macOS : CoreGraphics
# ---------------------------------------------------------------------------

_mac_lib = None
_mac_ready = False

# boutons CoreGraphics
_LEFT, _RIGHT, _CENTER = 0, 1, 2
_EV_MOVED = 5
_EV_LEFT_DOWN, _EV_LEFT_UP = 1, 2
_EV_RIGHT_DOWN, _EV_RIGHT_UP = 3, 4
_EV_OTHER_DOWN, _EV_OTHER_UP = 25, 26
_EV_SCROLL = 22
_EV_KEY_DOWN, _EV_KEY_UP = 10, 11
_FLAG_SHIFT = 1 << 17
_FLAG_CONTROL = 1 << 18
_FLAG_OPTION = 1 << 19
_FLAG_COMMAND = 1 << 20

# codes clavier macOS (US) pour les touches utiles au contrôle
_MAC_KEYS = {
    "return": 36, "enter": 36, "tab": 48, "space": 49, " ": 49, "delete": 51,
    "backspace": 51, "escape": 53, "esc": 53, "left": 123, "right": 124,
    "down": 125, "up": 126, "home": 115, "end": 119, "pageup": 116,
    "pagedown": 121, "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96,
    "f6": 97, "f7": 98, "f8": 100, "f9": 101, "f10": 109, "f11": 103, "f12": 111,
}
_MAC_CHARS = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8,
    "v": 9, "b": 11, "q": 12, "w": 13, "e": 14, "r": 15, "y": 16, "t": 17,
    "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "=": 24, "9": 25,
    "7": 26, "-": 27, "8": 28, "0": 29, "]": 30, "o": 31, "u": 32, "[": 33,
    "i": 34, "p": 35, "l": 37, "j": 38, "'": 39, "k": 40, ";": 41, "\\": 42,
    ",": 43, "/": 44, "n": 45, "m": 46, ".": 47, "`": 50,
}


class _CGPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


def _mac_load():
    global _mac_lib, _mac_ready, _mac_release
    if _mac_ready:
        return _mac_lib
    _mac_ready = True
    try:
        lib = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
        lib.CGEventCreateMouseEvent.restype = ctypes.c_void_p
        lib.CGEventCreateMouseEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint32, _CGPoint, ctypes.c_uint32]
        lib.CGEventCreateScrollWheelEvent.restype = ctypes.c_void_p
        lib.CGEventCreateScrollWheelEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_int32]
        lib.CGEventCreateKeyboardEvent.restype = ctypes.c_void_p
        lib.CGEventCreateKeyboardEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint16, ctypes.c_bool]
        lib.CGEventSetFlags.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
        lib.CGEventPost.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
        lib.CFRelease.argtypes = [ctypes.c_void_p]
        try:
            core = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
            core.CFRelease.argtypes = [ctypes.c_void_p]
            _mac_release = core.CFRelease
        except Exception:
            _mac_release = lib.CFRelease
        _mac_lib = lib
        return lib
    except Exception:
        _mac_lib = None
        return None


_mac_release = None


def _mac_post(event) -> bool:
    if not event:
        return False
    lib = _mac_lib
    lib.CGEventPost(0, event)  # kCGHIDEventTap
    if _mac_release is not None:
        _mac_release(event)
    return True


def _mac_point(nx: float, ny: float) -> "_CGPoint":
    from . import screen

    info = screen.display_info()
    nx = min(1.0, max(0.0, float(nx)))
    ny = min(1.0, max(0.0, float(ny)))
    return _CGPoint(info["points_w"] * nx, info["points_h"] * ny)


# ---------------------------------------------------------------------------
# Windows : user32
# ---------------------------------------------------------------------------

_WIN_LOADED = False
_WIN_VK = {
    "return": 0x0D, "enter": 0x0D, "tab": 0x09, "escape": 0x1B, "esc": 0x1B,
    "space": 0x20, " ": 0x20, "backspace": 0x08, "delete": 0x2E, "left": 0x25,
    "up": 0x26, "right": 0x27, "down": 0x28, "home": 0x24, "end": 0x23,
    "pageup": 0x21, "pagedown": 0x22, "f1": 0x70, "f2": 0x71, "f3": 0x72,
    "f4": 0x73, "f5": 0x74, "f6": 0x75, "f7": 0x76, "f8": 0x77, "f9": 0x78,
    "f10": 0x79, "f11": 0x7A, "f12": 0x7B,
}


def _win():
    global _WIN_LOADED
    if _WIN_LOADED:
        return ctypes.windll.user32
    _WIN_LOADED = True
    try:
        user32 = ctypes.windll.user32
        user32.SetProcessDPIAware()
        return user32
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Linux : XTest (X11) ou xdotool
# ---------------------------------------------------------------------------

_xtest_ready = False
_xtest = None
_x11 = None
_x_display = None


def _load_xtest():
    global _xtest, _x11, _x_display, _xtest_ready
    if _xtest_ready:
        return _xtest
    _xtest_ready = True
    try:
        x11 = ctypes.CDLL(ctypes.util.find_library("X11") or "libX11.so.6")
        xtst = ctypes.CDLL(ctypes.util.find_library("Xtst") or "libXtst.so.6")
        x11.XOpenDisplay.restype = ctypes.c_void_p
        x11.XFlush.argtypes = [ctypes.c_void_p]
        x11.XStringToKeysym.restype = ctypes.c_ulong
        x11.XStringToKeysym.argtypes = [ctypes.c_char_p]
        x11.XKeysymToKeycode.restype = ctypes.c_ubyte
        x11.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        xtst.XTestFakeMotionEvent.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_ulong]
        xtst.XTestFakeButtonEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_bool, ctypes.c_ulong]
        xtst.XTestFakeKeyEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_bool, ctypes.c_ulong]
        display = x11.XOpenDisplay(None)
        if not display:
            return None
        _x11, _xtest, _x_display = x11, xtst, ctypes.c_void_p(display)
        return xtst
    except Exception:
        return None


def _linux_points(nx: float, ny: float) -> tuple[int, int]:
    from . import screen

    info = screen.display_info()
    return (
        int(min(1.0, max(0.0, nx)) * info["points_w"]),
        int(min(1.0, max(0.0, ny)) * info["points_h"]),
    )


def _wayland() -> bool:
    return bool(os.environ.get("WAYLAND_DISPLAY")) or os.environ.get("XDG_SESSION_TYPE") == "wayland"


_YDOTOOL_HELP: str | None = None


def _ydotool_help() -> str:
    global _YDOTOOL_HELP
    if _YDOTOOL_HELP is None:
        try:
            done = subprocess.run(["ydotool", "help"], capture_output=True, timeout=5)
            _YDOTOOL_HELP = (done.stdout or b"").decode("utf-8", "replace").lower()
        except (OSError, subprocess.SubprocessError):
            _YDOTOOL_HELP = ""
    return _YDOTOOL_HELP


def _ydotool(*args: str) -> bool:
    try:
        return subprocess.run(["ydotool", *args], timeout=5,
                              stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _linux_backend() -> str:
    """Meilleur moyen d'injecter ici : ydotool, xdotool, XTest, ou wtype (clavier seul)."""
    if shutil.which("ydotool"):
        return "ydotool"
    if not _wayland():
        if shutil.which("xdotool"):
            return "xdotool"
        if _load_xtest() is not None:
            return "xtest"
    if shutil.which("wtype"):
        return "wtype"
    return ""


def _wtype(*args: str) -> bool:
    try:
        return subprocess.run(["wtype", *args], timeout=5, stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _xdotool(*args: str) -> bool:
    try:
        return subprocess.run(["xdotool", *args], timeout=5).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


# ---------------------------------------------------------------------------
# API publique : souris
# ---------------------------------------------------------------------------


def move(nx: float, ny: float) -> bool:
    """Déplace le pointeur (coordonnées normalisées 0..1)."""
    if IS_MAC:
        lib = _mac_load()
        if not lib:
            return _fail("CoreGraphics indisponible")
        return _ok() if _mac_post(lib.CGEventCreateMouseEvent(None, _EV_MOVED, _mac_point(nx, ny), _LEFT)) else _fail("événement refusé")
    if IS_WIN:
        user32 = _win()
        if not user32:
            return _fail("user32 indisponible")
        x = int(min(1.0, max(0.0, nx)) * 65535)
        y = int(min(1.0, max(0.0, ny)) * 65535)
        user32.mouse_event(0x8001, x, y, 0, 0)  # MOVE | ABSOLUTE
        return _ok()
    if IS_LINUX:
        x, y = _linux_points(nx, ny)
        backend = _linux_backend()
        if backend == "ydotool":
            return _ok() if _ydotool("mousemove", "--absolute", "-x", str(x), "-y", str(y)) else _fail("ydotool a échoué")
        if backend == "wtype":
            return _fail("clavier seulement sur ce compositeur Wayland (installe ydotool)")
        if shutil.which("xdotool"):
            return _ok() if _xdotool("mousemove", str(x), str(y)) else _fail("xdotool a échoué")
        if _load_xtest() is None:
            return _fail("XTest indisponible")
        _xtest.XTestFakeMotionEvent(_x_display, -1, x, y, 0)
        _x11.XFlush(_x_display)
        return _ok()
    return _fail("système non pris en charge")


_BUTTONS = {"left": (_EV_LEFT_DOWN, _EV_LEFT_UP, _LEFT), "right": (_EV_RIGHT_DOWN, _EV_RIGHT_UP, _RIGHT),
            "middle": (_EV_OTHER_DOWN, _EV_OTHER_UP, _CENTER)}


def click(button: str = "left", nx: float | None = None, ny: float | None = None, count: int = 1) -> bool:
    """Clique (une ou plusieurs fois) au point donné, ou à la position courante."""
    button = button if button in _BUTTONS else "left"
    if nx is not None and ny is not None:
        move(nx, ny)
        time.sleep(0.01)
    for _ in range(max(1, min(3, count))):
        if IS_MAC:
            lib = _mac_load()
            if not lib:
                return _fail("CoreGraphics indisponible")
            down, up, index = _BUTTONS[button]
            point = _mac_point(nx if nx is not None else _last_norm[0], ny if ny is not None else _last_norm[1])
            if not _mac_post(lib.CGEventCreateMouseEvent(None, down, point, index)):
                return _fail("clic refusé")
            if not _mac_post(lib.CGEventCreateMouseEvent(None, up, point, index)):
                return _fail("clic refusé")
            time.sleep(0.02)
        elif IS_WIN:
            user32 = _win()
            if not user32:
                return _fail("user32 indisponible")
            down_flag = {"left": 0x0002, "right": 0x0008, "middle": 0x0020}[button]
            up_flag = {"left": 0x0004, "right": 0x0010, "middle": 0x0040}[button]
            user32.mouse_event(down_flag, 0, 0, 0, 0)
            user32.mouse_event(up_flag, 0, 0, 0, 0)
            time.sleep(0.02)
        elif IS_LINUX:
            index = {"left": "1", "middle": "2", "right": "3"}[button]
            backend = _linux_backend()
            if backend == "ydotool":
                code = {"left": "0x1", "middle": "0x2", "right": "0x4"}[button]
                if not _ydotool("click", code):
                    return _fail("ydotool a échoué")
            elif backend == "wtype":
                return _fail("souris indisponible sur ce compositeur Wayland")
            elif shutil.which("xdotool"):
                if not _xdotool("click", index):
                    return _fail("xdotool a échoué")
            else:
                if _load_xtest() is None:
                    return _fail("XTest indisponible")
                _xtest.XTestFakeButtonEvent(_x_display, int(index), True, 0)
                _xtest.XTestFakeButtonEvent(_x_display, int(index), False, 0)
                _x11.XFlush(_x_display)
    return _ok()


_last_norm = (0.0, 0.0)


def remember(nx: float, ny: float) -> None:
    """Retient la dernière position normalisée reçue (pour les clics sans point)."""
    global _last_norm
    _last_norm = (nx, ny)


def scroll(amount: int) -> bool:
    """Fait défiler : positif = vers le bas."""
    if not amount:
        return _ok()
    if IS_MAC:
        lib = _mac_load()
        if not lib:
            return _fail("CoreGraphics indisponible")
        event = lib.CGEventCreateScrollWheelEvent(None, 1, 1, int(-amount))
        return _ok() if _mac_post(event) else _fail("défilement refusé")
    if IS_WIN:
        user32 = _win()
        if not user32:
            return _fail("user32 indisponible")
        user32.mouse_event(0x0800, 0, 0, int(-amount * 120), 0)  # WHEEL
        return _ok()
    if IS_LINUX:
        backend = _linux_backend()
        if backend == "ydotool":
            if "wheel" in _ydotool_help() or "scroll" in _ydotool_help():
                command = "wheel" if "wheel" in _ydotool_help() else "scroll"
                return _ok() if _ydotool(command, "--", str(-int(amount))) else _fail("ydotool a échoué")
            return _fail("défilement non pris en charge par ce ydotool (xdotool sur X11 le fait)")
        button = "5" if amount > 0 else "4"
        for _ in range(min(10, abs(int(amount)))):
            if shutil.which("xdotool"):
                if not _xdotool("click", button):
                    return _fail("xdotool a échoué")
            else:
                if _load_xtest() is None:
                    return _fail("XTest indisponible")
                _xtest.XTestFakeButtonEvent(_x_display, int(button), True, 0)
                _xtest.XTestFakeButtonEvent(_x_display, int(button), False, 0)
                _x11.XFlush(_x_display)
        return _ok()
    return _fail("système non pris en charge")


def press(button: str = "left", nx: float | None = None, ny: float | None = None) -> bool:
    """Enfonce un bouton (début de glisser)."""
    button = button if button in _BUTTONS else "left"
    if nx is not None and ny is not None:
        move(nx, ny)
        remember(nx, ny)
        time.sleep(0.01)
    if IS_MAC:
        lib = _mac_load()
        if not lib:
            return _fail("CoreGraphics indisponible")
        down, _up, index = _BUTTONS[button]
        point = _mac_point(*(_last_norm if nx is None or ny is None else (nx, ny)))
        return _ok() if _mac_post(lib.CGEventCreateMouseEvent(None, down, point, index)) else _fail("appui refusé")
    if IS_WIN:
        user32 = _win()
        if not user32:
            return _fail("user32 indisponible")
        down_flag = {"left": 0x0002, "right": 0x0008, "middle": 0x0020}[button]
        user32.mouse_event(down_flag, 0, 0, 0, 0)
        return _ok()
    if IS_LINUX:
        index = {"left": 1, "middle": 2, "right": 3}[button]
        backend = _linux_backend()
        if backend == "ydotool":
            code = {"left": "0x1", "middle": "0x2", "right": "0x4"}[button]
            return _ok() if _ydotool("mousedown", code) else _fail("ydotool a échoué")
        if backend == "wtype":
            return _fail("souris indisponible sur ce compositeur Wayland")
        if shutil.which("xdotool"):
            return _ok() if _xdotool("mousedown", str(index)) else _fail("xdotool a échoué")
        if _load_xtest() is None:
            return _fail("XTest indisponible")
        _xtest.XTestFakeButtonEvent(_x_display, index, True, 0)
        _x11.XFlush(_x_display)
        return _ok()
    return _fail("système non pris en charge")


def release(button: str = "left", nx: float | None = None, ny: float | None = None) -> bool:
    """Relâche un bouton (fin de glisser)."""
    button = button if button in _BUTTONS else "left"
    if nx is not None and ny is not None:
        move(nx, ny)
        remember(nx, ny)
    if IS_MAC:
        lib = _mac_load()
        if not lib:
            return _fail("CoreGraphics indisponible")
        _down, up, index = _BUTTONS[button]
        point = _mac_point(*(_last_norm if nx is None or ny is None else (nx, ny)))
        return _ok() if _mac_post(lib.CGEventCreateMouseEvent(None, up, point, index)) else _fail("relâchement refusé")
    if IS_WIN:
        user32 = _win()
        if not user32:
            return _fail("user32 indisponible")
        up_flag = {"left": 0x0004, "right": 0x0010, "middle": 0x0040}[button]
        user32.mouse_event(up_flag, 0, 0, 0, 0)
        return _ok()
    if IS_LINUX:
        index = {"left": 1, "middle": 2, "right": 3}[button]
        backend = _linux_backend()
        if backend == "ydotool":
            code = {"left": "0x1", "middle": "0x2", "right": "0x4"}[button]
            return _ok() if _ydotool("mouseup", code) else _fail("ydotool a échoué")
        if backend == "wtype":
            return _fail("souris indisponible sur ce compositeur Wayland")
        if shutil.which("xdotool"):
            return _ok() if _xdotool("mouseup", str(index)) else _fail("xdotool a échoué")
        if _load_xtest() is None:
            return _fail("XTest indisponible")
        _xtest.XTestFakeButtonEvent(_x_display, index, False, 0)
        _x11.XFlush(_x_display)
        return _ok()
    return _fail("système non pris en charge")


# ---------------------------------------------------------------------------
# API publique : clavier
# ---------------------------------------------------------------------------

_MODIFIERS = {"cmd": "command", "command": "command", "ctrl": "control", "control": "control",
              "alt": "option", "option": "option", "shift": "shift"}


def hotkey(keys: list[str]) -> bool:
    """Envoie une combinaison, ex. ``["cmd", "c"]`` ou ``["shift", "tab"]``."""
    keys = [k.lower().strip() for k in keys if str(k).strip()]
    if not keys:
        return _fail("combinaison vide")
    modifiers = [k for k in keys if k in _MODIFIERS]
    base = [k for k in keys if k not in _MODIFIERS]
    if not base:
        return _fail("aucune touche principale")
    key = base[-1]
    if IS_MAC:
        lib = _mac_load()
        if not lib:
            return _fail("CoreGraphics indisponible")
        code = _MAC_CHARS.get(key) if len(key) == 1 else _MAC_KEYS.get(key)
        if code is None:
            return _fail(f"touche inconnue : {key}")
        flags = 0
        for name in modifiers:
            flags |= {
                "command": _FLAG_COMMAND,
                "control": _FLAG_CONTROL,
                "option": _FLAG_OPTION,
                "shift": _FLAG_SHIFT,
            }[_MODIFIERS[name]]
        down = lib.CGEventCreateKeyboardEvent(None, code, True)
        if not down:
            return _fail("événement clavier refusé")
        lib.CGEventSetFlags(down, flags)
        _mac_post(down)
        up = lib.CGEventCreateKeyboardEvent(None, code, False)
        lib.CGEventSetFlags(up, flags)
        _mac_post(up)
        return _ok()
    if IS_WIN:
        user32 = _win()
        if not user32:
            return _fail("user32 indisponible")
        vk = _WIN_VK.get(key) or (ord(key.upper()) if len(key) == 1 else None)
        if not vk:
            return _fail(f"touche inconnue : {key}")
        mods = {"ctrl": 0x11, "control": 0x11, "shift": 0x10, "alt": 0x12, "cmd": 0x5B, "command": 0x5B}
        held = [mods[m] for m in modifiers if m in mods]
        for code in held:
            user32.keybd_event(code, 0, 0, 0)
        user32.keybd_event(vk, 0, 0, 0)
        user32.keybd_event(vk, 0, 0x0002, 0)
        for code in reversed(held):
            user32.keybd_event(code, 0, 0x0002, 0)
        return _ok()
    if IS_LINUX:
        names = []
        for name in modifiers:
            names.append({"command": "super", "control": "ctrl", "option": "alt", "shift": "shift"}[_MODIFIERS[name]])
        names.append(key)
        combo = "+".join(names)
        backend = _linux_backend()
        if backend == "ydotool":
            if _ydotool("key", combo):
                return _ok()
        if shutil.which("xdotool"):
            return _ok() if _xdotool("key", combo) else _fail("xdotool a échoué")
        if shutil.which("wtype"):
            args: list[str] = []
            for name in modifiers:
                args += ["-M", {"command": "logo", "control": "ctrl", "option": "alt", "shift": "shift"}[_MODIFIERS[name]]]
            args += ["-k", key]
            for name in reversed(modifiers):
                args += ["-m", {"command": "logo", "control": "ctrl", "option": "alt", "shift": "shift"}[_MODIFIERS[name]]]
            return _ok() if _wtype(*args) else _fail("wtype a échoué")
        if _load_xtest() is None:
            return _fail("XTest indisponible")
        codes = []
        for name in names:
            sym = _x11.XStringToKeysym(name.encode())
            if not sym:
                return _fail(f"touche inconnue : {name}")
            codes.append(_x11.XKeysymToKeycode(_x_display, sym))
        for code in codes:
            _xtest.XTestFakeKeyEvent(_x_display, code, True, 0)
        for code in reversed(codes):
            _xtest.XTestFakeKeyEvent(_x_display, code, False, 0)
        _x11.XFlush(_x_display)
        return _ok()
    return _fail("système non pris en charge")


def type_text(text: str) -> bool:
    """Tape du texte, avec le meilleur outil local (wtype, xdotool, ydotool…)."""
    from . import system

    if not text:
        return _ok()
    if IS_LINUX:
        backend = _linux_backend()
        if backend == "wtype" and _wtype("text", text):
            return _ok()
        if backend == "ydotool" and _ydotool("type", text):
            return _ok()
        if shutil.which("xdotool") and _xdotool("type", "--", text):
            return _ok()
        if backend == "ydotool" and shutil.which("wtype") and _wtype("text", text):
            return _ok()
    return _ok() if system.type_text(text) else _fail("saisie refusée (autorisation ?)")


def summary() -> dict:
    ok, reason = available()
    return {"available": ok, "reason": reason, "error": _last_error}
