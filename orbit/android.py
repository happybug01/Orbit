"""Contrôle d'un appareil Android depuis Orbit, via ADB.

C'est la même idée que scrcpy, sans dépendance Python : `adb` fait le travail.
Un seul câble USB (ou le débogage sans fil) suffit, et le téléphone affiche une
seule fois « Autoriser le débogage USB sur cet ordinateur ? ».

| Besoin | Commande utilisée |
|---|---|
| état | `adb devices -l` |
| taille | `adb shell wm size` |
| écran | `adb exec-out screencap -p` (PNG) |
| appui | `adb shell input tap x y` |
| glisser | `adb shell input swipe x1 y1 x2 y2 durée` |
| molette | `adb shell input roll 0 dy` (Android 8+) |
| texte | `adb shell input text …` |
| touches | `adb shell input keyevent …` |

Rien n'est installé sur le téléphone, aucun service, aucune application : ADB est
déjà là pour le développement, et se désactive à tout moment dans les options
pour développeurs.

Tout se fait **sans fil** : Android 11+ annonce son « débogage sans fil » en
mDNS, Orbit le découvre (`adb mdns services`), l'appaire avec le code affiché
sur le téléphone (`adb pair`) puis s'y connecte (`adb connect`). Un appareil
déjà appairé se reconnecte tout seul.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import screen, video

IS_WIN = os.name == "nt"
LEGACY_PORT = 5555  # adb tcpip 5555 (appareils sans débogage sans fil)

CANDIDATES = (
    "adb",
    "~/Library/Android/sdk/platform-tools/adb",
    "~/Android/Sdk/platform-tools/adb",
    "/opt/homebrew/bin/adb",
    "/usr/local/bin/adb",
    "/usr/bin/adb",
)

_last_error = ""


def last_error() -> str:
    return _last_error


def candidates() -> tuple[str, ...]:
    """Emplacements connus de adb, y compris le SDK installé par défaut."""
    extra: list[str] = []
    if IS_WIN:
        local = os.environ.get("LOCALAPPDATA")
        if local:
            extra.append(str(Path(local) / "Android" / "Sdk" / "platform-tools" / "adb.exe"))
    return CANDIDATES + tuple(extra)


def adb_path() -> str | None:
    """Chemin de l'exécutable adb, ou None."""
    found = shutil.which("adb")
    if found:
        return found
    for candidate in candidates():
        path = Path(candidate).expanduser()
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    return None


def available() -> tuple[bool, str]:
    path = adb_path()
    if path is None:
        return False, "adb introuvable (brew install android-platform-tools, ou installe le SDK Android)"
    return True, path


def _run(args: list[str], timeout: float = 10.0) -> tuple[int, bytes, bytes]:
    path = adb_path()
    if path is None:
        return -1, b"", b"adb absent"
    try:
        done = subprocess.run(
            [path, *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout,
        )
        return done.returncode, done.stdout or b"", done.stderr or b""
    except (OSError, subprocess.SubprocessError) as exc:
        return -1, b"", str(exc).encode()


# ---------------------------------------------------------------------------
# Appareils
# ---------------------------------------------------------------------------


def devices() -> list[dict]:
    """Appareils vus par adb, avec leur modèle quand il est connu."""
    code, out, err = _run(["devices", "-l"], timeout=8.0)
    if code != 0:
        return []
    found = []
    for line in out.decode("utf-8", "replace").splitlines():
        line = line.strip()
        if not line or line.startswith("List of devices") or line.startswith("*"):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        serial, state = parts[0], parts[1]
        if state not in {"device", "unauthorized", "offline"}:
            continue
        info = {"serial": serial, "state": state, "model": "", "product": ""}
        for chunk in parts[2:]:
            if ":" not in chunk:
                continue
            key, _, value = chunk.partition(":")
            if key == "model":
                info["model"] = value.replace("_", " ")
            elif key == "product":
                info["product"] = value
        found.append(info)
    return found


def device_info(serial: str) -> dict | None:
    for device in devices():
        if device["serial"] == serial:
            return device
    return None


def peer_id(serial: str) -> str:
    return f"android:{serial}"


def serial_of(peer: str) -> str | None:
    if peer.startswith("android:"):
        return peer.split(":", 1)[1]
    return None


def screen_size(serial: str) -> tuple[int, int] | None:
    """Taille de l'écran en pixels (la résolution de secours si elle existe)."""
    code, out, _err = _run(["-s", serial, "shell", "wm", "size"], timeout=8.0)
    if code != 0:
        return None
    text = out.decode("utf-8", "replace")
    override = re.search(r"Override size:\s*(\d+)x(\d+)", text)
    physical = re.search(r"Physical size:\s*(\d+)x(\d+)", text)
    match = override or physical
    if not match:
        return None
    return int(match.group(1)), int(match.group(2))


# ---------------------------------------------------------------------------
# Capture
# ---------------------------------------------------------------------------


def capture(serial: str, max_width: int = 1024) -> screen.Frame | None:
    """Une image PNG de l'écran de l'appareil, réduite à ``max_width``."""
    code, out, err = _run(["-s", serial, "exec-out", "screencap", "-p"], timeout=20.0)
    if code != 0 or not out or not out.startswith(b"\x89PNG"):
        global _last_error
        _last_error = (
            err.decode("utf-8", "replace").strip()
            or "capture refusée (débogage USB autorisé sur ce téléphone ?)"
        )
        return None
    width, height = screen.png_size(out) or (0, 0)
    if not width:
        return None
    if width > max_width:
        resized = _resize(out, max_width)
        if resized:
            out = resized
            width, height = screen.png_size(out) or (width, height)
    total = screen_size(serial) or (width, height)
    scale = width / total[0] if total[0] else 1.0
    return screen.Frame(data=out, width=width, height=height,
                        captured_at=time.time(), scale=scale)


def _resize(data: bytes, max_width: int) -> bytes | None:
    """Réduit un PNG avec l'outil du système (sips ou ImageMagick)."""
    import tempfile

    with tempfile.TemporaryDirectory(prefix="orbit-android-") as folder:
        source = Path(folder) / "in.png"
        target = Path(folder) / "out.png"
        try:
            source.write_bytes(data)
        except OSError:
            return None
        tools: list[list[str]] = []
        if sys.platform == "darwin" and shutil.which("sips"):
            tools.append(["sips", "-Z", str(max_width), str(source), "--out", str(target)])
        if shutil.which("convert"):
            tools.append(["convert", str(source), "-resize", f"{max_width}x>", str(target)])
        for command in tools:
            try:
                if subprocess.run(command, capture_output=True, timeout=15).returncode == 0 and target.exists():
                    return target.read_bytes()
            except (OSError, subprocess.SubprocessError):
                continue
    # Repli sans dépendance pour les runners Linux/Windows minimalistes.
    from .png import resize_png
    return resize_png(data, max_width)


# ---------------------------------------------------------------------------
# Contrôle
# ---------------------------------------------------------------------------


def _target(serial: str, nx: float, ny: float) -> tuple[int, int]:
    """Coordonnée normalisée (0→1) vers pixel de l'écran de l'appareil."""
    width, height = screen_size(serial) or (1080, 1920)

    def place(ratio: float, size: int) -> int:
        ratio = min(1.0, max(0.0, float(ratio)))
        return int(round(ratio * (size - 1)))

    return place(nx, width), place(ny, height)


def _shell(serial: str, *args: str, timeout: float = 8.0) -> bool:
    code, _out, err = _run(["-s", serial, "shell", *args], timeout=timeout)
    if code != 0:
        global _last_error
        _last_error = err.decode("utf-8", "replace").strip() or "commande refusée"
        return False
    return True


def tap(serial: str, nx: float, ny: float) -> bool:
    x, y = _target(serial, nx, ny)
    return _shell(serial, "input", "tap", str(x), str(y))


def long_press(serial: str, nx: float, ny: float, duration_ms: int = 800) -> bool:
    x, y = _target(serial, nx, ny)
    return _shell(serial, "input", "swipe", str(x), str(y), str(x), str(y), str(duration_ms))


def swipe(serial: str, x1: float, y1: float, x2: float, y2: float, duration_ms: int = 240) -> bool:
    from_x, from_y = _target(serial, x1, y1)
    to_x, to_y = _target(serial, x2, y2)
    return _shell(serial, "input", "swipe", str(from_x), str(from_y),
                  str(to_x), str(to_y), str(int(duration_ms)))


def scroll(serial: str, amount: int) -> bool:
    """Défilement : positif = vers le bas (comme une molette)."""
    if not amount:
        return True
    if _shell(serial, "input", "roll", "0", str(int(amount)), timeout=6.0):
        return True
    # repli : un glissement vertical d'un tiers d'écran
    step = 0.03 * (1 if amount > 0 else -1) * min(3, abs(int(amount)))
    centre = 0.5
    return swipe(serial, centre, centre, centre, min(1.0, max(0.0, centre + step)), 160)


_KEYS = {
    "return": "KEYCODE_ENTER", "enter": "KEYCODE_ENTER", "backspace": "KEYCODE_DEL",
    "delete": "KEYCODE_FORWARD_DEL", "escape": "KEYCODE_BACK", "esc": "KEYCODE_BACK",
    "tab": "KEYCODE_TAB", "space": "KEYCODE_SPACE", "home": "KEYCODE_HOME",
    "up": "KEYCODE_DPAD_UP", "down": "KEYCODE_DPAD_DOWN",
    "left": "KEYCODE_DPAD_LEFT", "right": "KEYCODE_DPAD_RIGHT",
    "pageup": "KEYCODE_PAGE_UP", "pagedown": "KEYCODE_PAGE_DOWN",
    "back": "KEYCODE_BACK", "recents": "KEYCODE_APP_SWITCH",
    "volumeup": "KEYCODE_VOLUME_UP", "volumedown": "KEYCODE_VOLUME_DOWN",
    "play": "KEYCODE_MEDIA_PLAY_PAUSE", "power": "KEYCODE_POWER",
}


def key(serial: str, name: str) -> bool:
    """Une touche logique (« back », « home », « enter »…)."""
    code = _KEYS.get(name.lower().strip())
    if code is None:
        return False
    return _shell(serial, "input", "keyevent", code)


def text(serial: str, value: str) -> bool:
    """Saisie de texte : les espaces sont encodés comme ADB l'attend (%s)."""
    if not value:
        return True
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace(" ", "%s")
    escaped = escaped.replace("'", "'\\''")
    return _shell(serial, "input", "text", f"'{escaped}'")


def back(serial: str) -> bool:
    return key(serial, "back")


def home(serial: str) -> bool:
    return key(serial, "home")


# ---------------------------------------------------------------------------
# Sans fil : découverte mDNS, appairage, connexion
# ---------------------------------------------------------------------------

PAIRING_SERVICE = "_adb-tls-pairing._tcp"
CONNECT_SERVICE = "_adb-tls-connect._tcp"


def is_wireless(serial: str) -> bool:
    """Un numéro de série ADB sans fil ressemble à ``192.168.1.42:37035``."""
    return ":" in (serial or "") and not (serial or "").startswith("/")


def address_of(serial: str) -> str:
    """Adresse réseau d'un appareil (le numéro de série ADB en sans-fil)."""
    return serial.split(":", 1)[1] if serial.startswith("android:") else serial


def mdns_services() -> list[dict]:
    """Services ADB annoncés sur le réseau local (débogage sans fil Android 11+).

    `adb mdns services` interroge le démon mDNS intégré à ADB ; chaque ligne est
    ``nom<TAB>_adb-tls-pairing._tcp<TAB>192.168.1.42:41234``.
    """
    code, out, err = _run(["mdns", "services"], timeout=8.0)
    text = (out or b"").decode("utf-8", "replace")
    if code != 0 and not text:
        text = (err or b"").decode("utf-8", "replace")
    services: list[dict] = []
    seen: set[str] = set()
    for line in text.splitlines():
        line = line.strip()
        if not line or line.lower().startswith(("list of", "error", "adb: ")):
            continue
        parts = line.split("\t") if "\t" in line else line.split()
        if len(parts) < 3:
            continue
        name, service, address = parts[0].strip(), parts[1].strip(), parts[2].strip()
        if "_adb-tls" not in service or ":" not in address:
            continue
        host, _, port = address.rpartition(":")
        if not host:
            continue
        kind = "pairing" if "pairing" in service else "connect"
        key = f"{kind}:{address}"
        if key in seen:
            continue
        seen.add(key)
        services.append(
            {
                "name": name,
                "service": service,
                "address": address,
                "host": host,
                "port": int(port) if port.isdigit() else 0,
                "kind": kind,
            }
        )
    return services


def mdns_reason() -> str:
    """Message court si la découverte mDNS est indisponible, sinon rien."""
    code, out, err = _run(["mdns", "check"], timeout=6.0)
    text = ((out or b"") + (err or b"")).decode("utf-8", "replace").strip()
    low = text.lower()
    broken = code != 0 or "error" in low or "unavailable" in low or "disabled" in low
    if not broken:
        return ""
    return text.splitlines()[-1] if text else "découverte mDNS indisponible sur cet ordinateur"


def wireless_serials() -> list[str]:
    return [d["serial"] for d in devices() if is_wireless(d["serial"])]


def pair(address: str, code: str) -> tuple[bool, str]:
    """Appaire un téléphone avec le code à 6 chiffres affiché à l'écran."""
    address = (address or "").strip()
    code = (code or "").strip().replace(" ", "")
    if not address or ":" not in address:
        return False, "adresse host:port manquante"
    if not code:
        return False, "code d'appairage manquant"
    run, out, err = _run(["pair", address, code], timeout=45.0)
    text = ((out or b"") + (err or b"")).decode("utf-8", "replace").strip()
    if "successfully paired" in text.lower():
        return True, text or "appairé"
    return False, text or ("appairage refusé (code ou adresse incorrects)" if run else "appairage refusé")


def connect(address: str) -> tuple[bool, str]:
    """Connecte un appareil déjà appairé (``host:port`` du débogage sans fil)."""
    address = (address or "").strip()
    if not address:
        return False, "adresse manquante"
    if ":" not in address:
        address = f"{address}:{LEGACY_PORT}"
    run, out, err = _run(["connect", address], timeout=20.0)
    text = ((out or b"") + (err or b"")).decode("utf-8", "replace").strip()
    low = text.lower()
    if "connected to" in low and "cannot" not in low and "failed" not in low:
        return True, text
    return False, text or "connexion refusée (téléphone hors de portée ?)"


def disconnect(serial: str) -> tuple[bool, str]:
    """Coupe la liaison sans fil (l'appairage reste, on pourra se reconnecter)."""
    address = address_of((serial or "").strip())
    if not address:
        return False, "adresse manquante"
    run, out, err = _run(["disconnect", address], timeout=15.0)
    text = ((out or b"") + (err or b"")).decode("utf-8", "replace").strip()
    return run == 0, text or "déconnecté"


def reconnect(addresses: list[str]) -> list[dict]:
    """Tente de reconnecter une liste de ``host:port`` connus."""
    results = []
    for address in addresses:
        ok, message = connect(address)
        results.append({"address": address, "ok": ok, "message": message})
    return results


# ---------------------------------------------------------------------------
# Flux vidéo : screenrecord -> H.264 -> ffmpeg -> PNG
# ---------------------------------------------------------------------------

SCREENRECORD_LIMIT = 179  # secondes : screenrecord s'arrête à 180
STREAM_BIT_RATE = 8_000_000


def stream_available() -> tuple[bool, str]:
    """Le miroir fluide demande `adb` **et** `ffmpeg` (pour décoder le H.264)."""
    ok, reason = available()
    if not ok:
        return False, reason
    return video.available()


def fit_size(size: tuple[int, int], max_width: int) -> tuple[int, int]:
    """Réduit une taille d'écran pour que son **plus grand côté** tienne dans
    ``max_width`` (c'est ce côté qui coûte le plus de bande passante).

    Les deux valeurs sont paires : `screenrecord` encode en YUV 4:2:0.
    """
    width, height = max(1, int(size[0])), max(1, int(size[1]))
    limit = max(320, int(max_width))
    longest = max(width, height)
    if longest > limit:
        ratio = limit / longest
        width, height = int(width * ratio), int(height * ratio)
    return max(2, width - width % 2), max(2, height - height % 2)


def stream(serial: str, max_width: int = 720, fps: float = 30.0,
           bit_rate: int = STREAM_BIT_RATE) -> video.H264Player:
    """Un lecteur H.264 temps réel pour cet appareil (à démarrer par l'appelant)."""
    path = adb_path() or "adb"
    width, height = fit_size(screen_size(serial) or (1080, 1920), max_width)
    command = [
        path, "-s", serial, "exec-out", "screenrecord",
        "--output-format", "h264",
        "--time-limit", str(SCREENRECORD_LIMIT),
        "--bit-rate", str(int(bit_rate)),
        "--size", f"{width}x{height}",
        "-",
    ]
    return video.H264Player(command, max_width=0, fps=fps, name="android")


def summary(serial: str | None = None) -> dict:
    ok, reason = available()
    info = {"available": ok, "reason": reason, "devices": devices() if ok else []}
    if serial:
        info["size"] = screen_size(serial)
        info["error"] = _last_error
    return info
