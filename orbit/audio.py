"""Son pendant un partage d'écran : capture et lecture, sans dépendance Python.

La capture est déléguée à un outil du système qui produit du PCM brut sur sa
sortie standard ; Orbit découpe ce flux en petits morceaux WAV (0,5 s par défaut)
et les envoie dans le canal chiffré. La lecture réutilise l'outil audio du
système, avec une file courte : en direct, on préfère perdre un morceau plutôt
que de prendre du retard.

Outils utilisés, par ordre de préférence :

| Rôle | macOS | Windows | Linux |
|---|---|---|---|
| capture | `ffmpeg` (avfoundation) ou `sox` | `ffmpeg` (dshow) ou `sox` | `parec`, `pw-record`, `arecord`, `ffmpeg`, `sox` |
| lecture | `afplay` | PowerShell `SoundPlayer` | `paplay`, `aplay`, `ffplay` |

Le son du **système** (et pas seulement le micro) demande un périphérique de
bouclage : BlackHole ou Loopback sur macOS, « Stereo Mix »/virtual-audio-capturer
sur Windows, une source *monitor* sur PulseAudio/PipeWire. `audio_source` permet
de nommer le périphérique ; sinon Orbit choisit le premier disponible.
"""

from __future__ import annotations

import io
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path

IS_MAC = sys.platform == "darwin"
IS_WIN = os.name == "nt"
IS_LINUX = sys.platform.startswith("linux")

RATE = 16000
CHANNELS = 1
SAMPLE_WIDTH = 2  # 16 bits signés
CHUNK_SECONDS = 0.15
CHUNK_BYTES = int(RATE * CHANNELS * SAMPLE_WIDTH * CHUNK_SECONDS)
MAX_QUEUE = 3


def _has(command: str) -> bool:
    return shutil.which(command) is not None


def _run(command: list[str], timeout: float = 20.0) -> tuple[int, bytes, bytes]:
    try:
        done = subprocess.run(command, capture_output=True, timeout=timeout,
                              stdin=subprocess.DEVNULL)
        return done.returncode, done.stdout or b"", done.stderr or b""
    except (OSError, subprocess.SubprocessError):
        return -1, b"", b""


# ---------------------------------------------------------------------------
# Enveloppe WAV
# ---------------------------------------------------------------------------


def to_wav(pcm: bytes, rate: int = RATE) -> bytes:
    """Emballe du PCM 16 bits mono dans un WAV autonome."""
    if not pcm:
        return b""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(CHANNELS)
        handle.setsampwidth(SAMPLE_WIDTH)
        handle.setframerate(rate)
        handle.writeframes(pcm)
    return buffer.getvalue()


def wav_duration(data: bytes) -> float:
    """Durée d'un WAV en secondes (0 si illisible)."""
    try:
        with wave.open(io.BytesIO(data), "rb") as handle:
            frames = handle.getnframes()
            rate = handle.getframerate() or RATE
            return frames / rate if rate else 0.0
    except (wave.Error, EOFError, OSError):
        return 0.0


# ---------------------------------------------------------------------------
# Capture
# ---------------------------------------------------------------------------


def _mac_devices() -> list[str]:
    """Noms des périphériques d'entrée vus par ffmpeg (avfoundation)."""
    code, _, err = _run(["ffmpeg", "-hide_banner", "-f", "avfoundation",
                         "-list_devices", "true", "-i", ""], timeout=8.0)
    names = []
    for line in err.decode("utf-8", "replace").splitlines():
        if "audio devices" in line:
            continue
        if "]" in line and "AVFoundation" in line:
            chunk = line.split("]", 1)[-1].strip()
            if chunk:
                names.append(chunk)
    return names


def _pick_loopback(names: list[str]) -> str | None:
    for name in names:
        lowered = name.lower()
        if any(word in lowered for word in ("blackhole", "loopback", "soundflower",
                                            "monitor", "stereo mix", "virtual-audio")):
            return name
    return None


def capture_command(source: str = "") -> tuple[list[str], str] | None:
    """Commande qui écrit du PCM 16 bits mono sur sa sortie standard.

    Renvoie ``(commande, description)`` ou ``None``.
    """
    if IS_MAC:
        if _has("ffmpeg"):
            device = source.strip()
            kind = "micro"
            if not device:
                loop = _pick_loopback(_mac_devices())
                device = loop or ":0"
                kind = "bouclage" if loop else "micro (aucun périphérique de bouclage)"
            if not device.startswith(":") and device.isdigit():
                device = f":{device}"
            return (
                ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "avfoundation",
                 "-i", device, "-ac", str(CHANNELS), "-ar", str(RATE),
                 "-f", "s16le", "-"],
                f"ffmpeg avfoundation ({kind})",
            )
        from . import audio_native

        native_ok, _native_reason = audio_native.available()
        if native_ok:
            if getattr(sys, "frozen", False):
                command = [sys.executable, "--audio-capture", "--rate", str(RATE)]
            else:
                command = [sys.executable, "-m", "orbit.audio_native", "--rate", str(RATE)]
            return command, "CoreAudio (microphone, natif — le son du système demande BlackHole)"
        if _has("sox") or _has("rec"):
            tool = "sox" if _has("sox") else "rec"
            command = [tool] if tool == "rec" else [tool, "-d"]
            command += ["-q", "-t", "raw", "-e", "signed-integer", "-b", "16",
                        "-c", str(CHANNELS), "-r", str(RATE), "-"]
            return command, f"{tool} (micro)"
        return None
    if IS_WIN:
        if _has("ffmpeg"):
            device = source.strip() or "Stereo Mix"
            return (
                ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "dshow",
                 "-i", f"audio={device}", "-ac", str(CHANNELS), "-ar", str(RATE),
                 "-f", "s16le", "-"],
                f"ffmpeg dshow ({device})",
            )
        return None
    # Linux : PulseAudio / PipeWire d'abord, ALSA ensuite
    if _has("parec"):
        device = source.strip() or "@DEFAULT_MONITOR@"
        return (
            ["parec", f"--device={device}", "--format=s16le", f"--rate={RATE}",
             f"--channels={CHANNELS}", "--latency-msec=80"],
            f"parec ({device})",
        )
    if _has("pw-record"):
        return (
            ["pw-record", "--rate", str(RATE), "--channels", str(CHANNELS),
             "--format", "s16", "-"],
            "pw-record",
        )
    if _has("arecord"):
        device = source.strip() or "default"
        return (
            ["arecord", "-q", "-D", device, "-f", "S16_LE", "-c", str(CHANNELS),
             "-r", str(RATE), "-t", "raw"],
            f"arecord ({device})",
        )
    if _has("ffmpeg"):
        return (
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "pulse",
             "-i", source.strip() or "default", "-ac", str(CHANNELS), "-ar", str(RATE),
             "-f", "s16le", "-"],
            "ffmpeg pulse",
        )
    return None


def play_command(wav_path: Path) -> tuple[list[str], bool] | None:
    """Commande de lecture d'un WAV ; le booléen indique un outil bloquant."""
    if IS_MAC and _has("afplay"):
        return ["afplay", str(wav_path)], True
    if IS_WIN:
        shell = shutil.which("powershell") or shutil.which("pwsh")
        if shell:
            return (
                [shell, "-NoProfile", "-NonInteractive", "-Command",
                 f"(New-Object System.Media.SoundPlayer '{wav_path}').PlaySync()"],
                True,
            )
    for tool, prefix in (("paplay", []), ("aplay", ["-q"]), ("ffplay", ["-nodisp", "-autoexit", "-loglevel", "quiet"])):
        if _has(tool):
            return [tool, *prefix, str(wav_path)], True
    return None


def available() -> tuple[bool, str]:
    """(capture possible, explication)."""
    found = capture_command()
    if found is None:
        if IS_LINUX:
            return False, "installe parec (PulseAudio), pw-record (PipeWire) ou arecord (ALSA)"
        if IS_MAC:
            return False, "capture indisponible (CoreAudio et ffmpeg absents)"
        return False, "installe ffmpeg pour partager le son"
    return True, found[1]


def playback_available() -> tuple[bool, str]:
    probe = play_command(Path("/tmp/orbit-son.wav"))
    if probe is None:
        return False, "aucun lecteur audio (afplay, paplay, aplay, ffplay)"
    return True, Path(probe[0][0]).name


def summary() -> dict:
    capture_ok, capture_reason = available()
    play_ok, play_reason = playback_available()
    return {
        "capture": capture_ok,
        "capture_reason": capture_reason,
        "playback": play_ok,
        "playback_reason": play_reason,
    }


# ---------------------------------------------------------------------------
# Enregistreur : un outil qui parle en PCM, découpé en WAV
# ---------------------------------------------------------------------------


class Recorder:
    """Lance l'outil de capture et rend des morceaux WAV prêts à envoyer."""

    def __init__(self, source: str = "", chunk_seconds: float = CHUNK_SECONDS):
        self.source = source
        self.chunk_bytes = max(1600, int(RATE * CHANNELS * SAMPLE_WIDTH * max(0.1, chunk_seconds)))
        self._process: subprocess.Popen | None = None
        self._lock = threading.Lock()
        self.error = ""
        self.description = ""
        self.chunks = 0

    def start(self) -> bool:
        with self._lock:
            if self._process is not None:
                return True
            found = capture_command(self.source)
            if found is None:
                self.error = available()[1]
                return False
            command, description = found
            try:
                self._process = subprocess.Popen(
                    command,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    bufsize=0,
                )
            except OSError as exc:
                self.error = f"capture impossible : {exc}"
                self._process = None
                return False
            self.description = description
            self.error = ""
            return True

    def read(self, timeout: float = 2.0) -> bytes | None:
        """Morceau WAV suivant (bloque au plus ``timeout``), ou ``None``."""
        with self._lock:
            process = self._process
        if process is None or process.stdout is None:
            return None
        deadline = time.time() + timeout
        buffer = bytearray()
        while len(buffer) < self.chunk_bytes:
            if time.time() > deadline:
                break
            remaining = self.chunk_bytes - len(buffer)
            try:
                piece = process.stdout.read(min(remaining, 4096))
            except (OSError, ValueError):
                piece = b""
            if not piece:
                if process.poll() is not None:
                    self.error = "capture arrêtée"
                    break
                time.sleep(0.01)
                continue
            buffer.extend(piece)
        if not buffer:
            return None
        self.chunks += 1
        return to_wav(bytes(buffer))

    def stop(self) -> None:
        with self._lock:
            process, self._process = self._process, None
        if process is None:
            return
        try:
            process.terminate()
            process.wait(timeout=2.0)
        except (OSError, subprocess.SubprocessError):
            try:
                process.kill()
            except OSError:
                pass

    @property
    def running(self) -> bool:
        return self._process is not None


# ---------------------------------------------------------------------------
# Lecteur : joue les morceaux reçus, sans jamais s'accumuler
# ---------------------------------------------------------------------------


class Player:
    """Joue des WAV reçus en tâche de fond, en jetant les morceaux en retard."""

    def __init__(self, max_queue: int = MAX_QUEUE):
        self.max_queue = max(1, max_queue)
        self._queue: list[bytes] = []
        self._lock = threading.Lock()
        self._worker: threading.Thread | None = None
        self._stop = False
        self.played = 0
        self.dropped = 0
        self.error = ""

    def push(self, data: bytes) -> None:
        if not data:
            return
        with self._lock:
            if len(self._queue) >= self.max_queue:
                self._queue.pop(0)
                self.dropped += 1
            self._queue.append(data)
            if self._worker is None or not self._worker.is_alive():
                self._stop = False
                self._worker = threading.Thread(target=self._loop, name="orbit-audio", daemon=True)
                self._worker.start()

    def _loop(self) -> None:
        while True:
            with self._lock:
                if self._stop or not self._queue:
                    self._worker = None
                    return
                data = self._queue.pop(0)
            self._play(data)

    def _play(self, data: bytes) -> None:
        folder = Path(tempfile.gettempdir()) / "orbit-audio"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            target = folder / f"chunk-{int(time.time() * 1000)}.wav"
            target.write_bytes(data)
        except OSError as exc:
            self.error = f"écriture impossible : {exc}"
            return
        found = play_command(target)
        if found is None:
            self.error = playback_available()[1]
            return
        command, _blocking = found
        try:
            subprocess.run(command, timeout=max(3.0, wav_duration(data) * 4 + 2),
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
            self.played += 1
        except (OSError, subprocess.SubprocessError) as exc:
            self.error = f"lecture impossible : {exc}"
        finally:
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass

    def close(self) -> None:
        with self._lock:
            self._stop = True
            self._queue.clear()

    def summary(self) -> dict:
        return {"played": self.played, "dropped": self.dropped, "error": self.error,
                "queued": len(self._queue)}
