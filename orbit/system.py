"""Intégration système : presse-papiers, notifications, ouverture, clavier, batterie.

Chaque fonction est « best effort » : si l'outil natif manque, Orbit continue de
fonctionner (l'interface web prend le relais) au lieu de planter.
"""

from __future__ import annotations

import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

IS_MAC = sys.platform == "darwin"
IS_WIN = os.name == "nt"
IS_LINUX = sys.platform.startswith("linux")

_cache: dict[str, bool] = {}


def _has(cmd: str) -> bool:
    if cmd not in _cache:
        _cache[cmd] = shutil.which(cmd) is not None
    return _cache[cmd]


def _run(cmd: list[str], timeout: float = 6.0, stdin: bytes | None = None) -> tuple[int, bytes, bytes]:
    try:
        proc = subprocess.run(
            cmd,
            input=stdin,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except (OSError, subprocess.SubprocessError):
        return 1, b"", b""


# ---------------------------------------------------------------------------
# Presse-papiers
# ---------------------------------------------------------------------------


def clipboard_backend() -> str | None:
    """Nom de l'outil utilisé pour lire/écrire le presse-papiers système."""
    if IS_MAC:
        return "pbcopy" if _has("pbcopy") and _has("pbpaste") else None
    if IS_WIN:
        return "powershell" if _has("powershell") else None
    for tool in ("wl-paste", "xclip", "xsel"):
        if _has(tool):
            return tool
    return None


def clipboard_get_text() -> str | None:
    backend = clipboard_backend()
    if backend is None:
        return None
    if backend == "pbcopy":
        code, out, _ = _run(["pbpaste"], timeout=4)
        return out.decode("utf-8", "replace") if code == 0 else None
    if backend == "powershell":
        code, out, _ = _run(
            ["powershell", "-NoProfile", "-Command", "Get-Clipboard -Raw"], timeout=8
        )
        if code != 0:
            return None
        return out.decode("utf-8", "replace").rstrip("\r\n")
    if backend == "wl-paste":
        code, out, _ = _run(["wl-paste", "--no-newline"], timeout=4)
        return out.decode("utf-8", "replace") if code == 0 else None
    if backend == "xclip":
        code, out, _ = _run(["xclip", "-selection", "clipboard", "-o"], timeout=4)
        return out.decode("utf-8", "replace") if code == 0 else None
    code, out, _ = _run(["xsel", "--clipboard", "--output"], timeout=4)
    return out.decode("utf-8", "replace") if code == 0 else None


def clipboard_set_text(text: str) -> bool:
    backend = clipboard_backend()
    if backend is None:
        return False
    data = text.encode("utf-8")
    if backend == "pbcopy":
        code, _, _ = _run(["pbcopy"], stdin=data, timeout=4)
        return code == 0
    if backend == "powershell":
        # -EncodedCommand évite tout problème de citation
        import base64

        script = "$input | Set-Clipboard"
        encoded = base64.b64encode(script.encode("utf-16-le")).decode()
        code, _, _ = _run(
            ["powershell", "-NoProfile", "-EncodedCommand", encoded], stdin=data, timeout=10
        )
        return code == 0
    if backend == "wl-copy":
        code, _, _ = _run(["wl-copy"], stdin=data, timeout=4)
        return code == 0
    if backend == "wl-paste":
        if _has("wl-copy"):
            code, _, _ = _run(["wl-copy"], stdin=data, timeout=4)
            return code == 0
        return False
    if backend == "xclip":
        code, _, _ = _run(["xclip", "-selection", "clipboard", "-i"], stdin=data, timeout=4)
        return code == 0
    code, _, _ = _run(["xsel", "--clipboard", "--input"], stdin=data, timeout=4)
    return code == 0


# ---------------------------------------------------------------------------
# Notifications et ouverture
# ---------------------------------------------------------------------------


def _osa_quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def notify(title: str, body: str) -> bool:
    title = (title or "Orbit")[:80]
    body = (body or "")[:400]
    if IS_MAC:
        script = (
            f"display notification {_osa_quote(body)} with title {_osa_quote(title)}"
        )
        code, _, _ = _run(["osascript", "-e", script], timeout=6)
        return code == 0
    if IS_WIN:
        ps = (
            "Add-Type -AssemblyName System.Windows.Forms;"
            "$n = New-Object System.Windows.Forms.NotifyIcon;"
            "$n.Icon = [System.Drawing.SystemIcons]::Information;"
            "$n.Visible = $true;"
            f"$n.ShowBalloonTip(4000, {_ps_quote(title)}, {_ps_quote(body)}, "
            "[System.Windows.Forms.ToolTipIcon]::Info);"
            "Start-Sleep -Milliseconds 4500; $n.Dispose()"
        )
        code, _, _ = _run(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps], timeout=12
        )
        return code == 0
    if _has("notify-send"):
        code, _, _ = _run(["notify-send", "-a", "Orbit", title, body], timeout=6)
        return code == 0
    return False


def _ps_quote(value: str) -> str:
    return "'" + (value or "").replace("'", "''") + "'"


def open_url(url: str) -> bool:
    from urllib.parse import urlparse

    parsed = urlparse(url)
    if parsed.scheme and parsed.scheme.lower() not in {"http", "https", "mailto", "tel"}:
        return False
    if IS_MAC:
        code, _, _ = _run(["open", url], timeout=8)
        return code == 0
    if IS_WIN:
        os.startfile(url)  # type: ignore[attr-defined]
        return True
    opener = "xdg-open" if _has("xdg-open") else None
    if not opener:
        return False
    code, _, _ = _run([opener, url], timeout=8)
    return code == 0


# ---------------------------------------------------------------------------
# Clavier distant (Universal Control « léger »)
# ---------------------------------------------------------------------------

_KEYS = {
    "return": ("36", "Return"),
    "tab": ("48", "Tab"),
    "space": ("49", "space"),
    "escape": ("53", "Escape"),
    "backspace": ("51", "BackSpace"),
    "delete": ("117", "Delete"),
    "arrowleft": ("123", "Left"),
    "arrowright": ("124", "Right"),
    "arrowdown": ("125", "Down"),
    "arrowup": ("126", "Up"),
}


def type_text(text: str) -> bool:
    if not text:
        return False
    text = text[:2000]
    if IS_MAC:
        script = f'tell application "System Events" to keystroke {_osa_quote(text)}'
        code, _, _ = _run(["osascript", "-e", script], timeout=10)
        return code == 0
    if IS_WIN:
        escaped = (
            text.replace("+", "{+}")
            .replace("^", "{^}")
            .replace("%", "{%}")
            .replace("~", "{~}")
            .replace("(", "{(}")
            .replace(")", "{)}")
            .replace("{", "{{}")
            .replace("}", "{}}")
        )
        ps = (
            "Add-Type -AssemblyName System.Windows.Forms;"
            f"[System.Windows.Forms.SendKeys]::SendWait({_ps_quote(escaped)})"
        )
        code, _, _ = _run(["powershell", "-NoProfile", "-Command", ps], timeout=10)
        return code == 0
    for tool in ("xdotool", "wtype", "ydotool"):
        if _has(tool):
            if tool == "xdotool":
                code, _, _ = _run(["xdotool", "type", "--clearmodifiers", "--", text], timeout=15)
            elif tool == "wtype":
                code, _, _ = _run(["wtype", "--", text], timeout=15)
            else:
                code, _, _ = _run(["ydotool", "type", "--", text], timeout=15)
            return code == 0
    return False


def press_key(name: str) -> bool:
    key = _KEYS.get((name or "").lower())
    if not key:
        return False
    mac_code, win_name = key
    if IS_MAC:
        code, _, _ = _run(
            ["osascript", "-e", f'tell application "System Events" to key code {mac_code}'], timeout=8
        )
        return code == 0
    if IS_WIN:
        ps = (
            "Add-Type -AssemblyName System.Windows.Forms;"
            f"[System.Windows.Forms.SendKeys]::SendWait('{{{win_name}}}')"
        )
        code, _, _ = _run(["powershell", "-NoProfile", "-Command", ps], timeout=8)
        return code == 0
    xdotool_name = {
        "return": "Return",
        "tab": "Tab",
        "space": "space",
        "escape": "Escape",
        "backspace": "BackSpace",
        "delete": "Delete",
        "arrowleft": "Left",
        "arrowright": "Right",
        "arrowdown": "Down",
        "arrowup": "Up",
    }[name.lower()]
    if _has("xdotool"):
        code, _, _ = _run(["xdotool", "key", xdotool_name], timeout=8)
        return code == 0
    if _has("wtype"):
        code, _, _ = _run(["wtype", "-k", xdotool_name], timeout=8)
        return code == 0
    return False


# ---------------------------------------------------------------------------
# Informations système
# ---------------------------------------------------------------------------


_ip_cache: dict = {"at": 0.0, "value": "127.0.0.1"}


def primary_ip(ttl: float = 60.0) -> str:
    if time.time() - _ip_cache["at"] < ttl:
        return _ip_cache["value"]
    _ip_cache["value"] = _read_primary_ip()
    _ip_cache["at"] = time.time()
    return _ip_cache["value"]


def _read_primary_ip() -> str:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        return sock.getsockname()[0]
    except OSError:
        try:
            return socket.gethostbyname(socket.gethostname())
        except OSError:
            return "127.0.0.1"
    finally:
        sock.close()


_battery_cache: dict = {"at": 0.0, "value": None}


def battery(ttl: float = 25.0) -> dict | None:
    if time.time() - _battery_cache["at"] < ttl:
        return _battery_cache["value"]
    _battery_cache["value"] = _read_battery()
    _battery_cache["at"] = time.time()
    return _battery_cache["value"]


def _read_battery() -> dict | None:
    try:
        if IS_MAC:
            code, out, _ = _run(["pmset", "-g", "batt"], timeout=4)
            if code != 0:
                return None
            text = out.decode("utf-8", "replace")
            match = re.search(r"(\d{1,3})%", text)
            if not match:
                return None
            return {
                "percent": int(match.group(1)),
                "charging": "AC Power" in text or "charging" in text,
            }
        if IS_WIN:
            ps = "(Get-CimInstance Win32_Battery).EstimatedChargeRemaining"
            code, out, _ = _run(["powershell", "-NoProfile", "-Command", ps], timeout=10)
            if code != 0:
                return None
            text = out.decode("utf-8", "replace").strip()
            if not text.isdigit():
                return None
            return {"percent": int(text), "charging": None}
        base = Path("/sys/class/power_supply")
        if base.exists():
            for entry in sorted(base.iterdir()):
                if not entry.name.startswith("BAT"):
                    continue
                cap = entry / "capacity"
                if not cap.exists():
                    continue
                percent = int(cap.read_text().strip())
                status = ""
                status_file = entry / "status"
                if status_file.exists():
                    status = status_file.read_text().strip().lower()
                return {"percent": percent, "charging": status == "charging"}
    except (OSError, ValueError):
        return None
    return None


_os_cache: dict = {"value": ""}


def os_name() -> str:
    if _os_cache["value"]:
        return _os_cache["value"]
    _os_cache["value"] = _read_os_name()
    return _os_cache["value"]


def _read_os_name() -> str:
    if IS_MAC:
        return "macOS " + platform.mac_ver()[0]
    if IS_WIN:
        return "Windows " + platform.release()
    try:
        data = {}
        for line in Path("/etc/os-release").read_text().splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                data[key] = value.strip('"')
        return data.get("PRETTY_NAME", "Linux")
    except OSError:
        return "Linux " + platform.release()


def status() -> dict:
    return {
        "hostname": socket.gethostname(),
        "os": os_name(),
        "ip": primary_ip(),
        "battery": battery(),
        "python": platform.python_version(),
        "clipboard": clipboard_backend(),
        "uptime": time.time(),
    }


def capability_report() -> dict:
    return {
        "clipboard": clipboard_backend() is not None,
        "notifications": IS_MAC or IS_WIN or _has("notify-send"),
        "keyboard": IS_MAC or IS_WIN or _has("xdotool") or _has("wtype"),
        "open": True,
    }
