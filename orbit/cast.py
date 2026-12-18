"""Téléphone Android qui exécute Orbit Cast : image, son et toucher, sans ADB.

L'application installée sur le téléphone (``android/``) ouvre deux ports :

* **27100** — l'image en H.264 et le son en PCM, dans le même flux, chacun
  estampillé avec l'horloge du téléphone ;
* **27101** — le contrôle : ``tap``, ``swipe``, ``key``.

Chaque connexion commence par ``ORBIT1 <code>`` (le code à six chiffres affiché
sur le téléphone), pour qu'aucune autre machine du Wi-Fi ne puisse s'inviter.

Côté Orbit, la classe :class:`CastStream` se comporte comme le lecteur ADB de
`orbit.video` : `latest()` rend la dernière image décodée, `running` dit si le
flux vit. En plus, elle rend le son (`audio_rate`, `on_audio`) et envoie les
gestes (`tap`, `swipe`, `key`). Aucun câble, aucune option développeur.
"""

from __future__ import annotations

import socket
import struct
import base64
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import audio, screen, video

PORT = 27100
CONTROL_PORT = 27101
HEADER = struct.Struct(">BqI")
MAX_LINE = 256


class CastError(Exception):
    """Le téléphone a refusé la connexion, ou ne répond pas."""


# ---------------------------------------------------------------------------
# Découverte et appairage
# ---------------------------------------------------------------------------


def _line(stream) -> str:
    """Lit une ligne d'en-tête, sans dépasser ``MAX_LINE`` octets."""
    data = bytearray()
    while len(data) < MAX_LINE:
        char = stream.read(1)
        if not char:
            break
        if char == b"\n":
            break
        data.extend(char)
    return data.decode("utf-8", "replace").strip()


def probe(host: str, code: str, port: int = PORT, timeout: float = 4.0) -> dict:
    """Vérifie l'adresse et le code ; rend la taille et le son annoncés.

    Lève :class:`CastError` avec une phrase lisible si le téléphone refuse.
    """
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            sock.sendall(f"ORBIT1 {code}\n".encode("ascii"))
            stream = sock.makefile("rb")
            answer = _line(stream)
    except OSError as exc:
        raise CastError(f"téléphone injoignable sur {host}:{port} ({exc.strerror or exc})") from exc
    if not answer.startswith("OK "):
        raise CastError("code refusé par le téléphone")
    parts = answer.split()
    if len(parts) < 5:
        raise CastError("réponse incomplète du téléphone")
    try:
        width, height, rate, channels = (int(value) for value in parts[1:5])
    except ValueError as exc:
        raise CastError("réponse illisible du téléphone") from exc
    return {
        "host": host,
        "port": port,
        "width": width,
        "height": height,
        "audio_rate": rate,
        "audio_channels": channels,
    }


def _local_address() -> str:
    """Adresse IPv4 de l'hôte sur le réseau (pour deviner le /24)."""
    try:
        probe_socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            probe_socket.connect(("192.0.2.1", 9))  # adresse de test, aucun paquet
            return probe_socket.getsockname()[0]
        finally:
            probe_socket.close()
    except OSError:
        return ""


def scan(port: int = PORT, timeout: float = 0.35, workers: int = 48,
         subnet: str = "") -> list[str]:
    """Cherche les téléphones Orbit Cast sur le réseau local.

    Un simple test de port ouvert, en parallèle : 254 adresses en moins de deux
    secondes. Le code reste nécessaire pour s'y connecter.
    """
    address = subnet or _local_address()
    if not address or address.count(".") != 3:
        return []
    base = address.rsplit(".", 1)[0]
    if not subnet:
        hosts = [f"{base}.{index}" for index in range(1, 255) if f"{base}.{index}" != address]
    else:
        hosts = [address]
    found: list[str] = []

    def check(host: str) -> None:
        try:
            with socket.create_connection((host, port), timeout=timeout):
                found.append(host)
        except OSError:
            return

    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(check, hosts))
    return sorted(found, key=lambda item: tuple(int(part) for part in item.split(".")))


# ---------------------------------------------------------------------------
# Lecture du son
# ---------------------------------------------------------------------------


class Playback:
    """Joue le son du téléphone en continu, avec le moins de latence possible.

    Trois chemins, du meilleur au plus simple :

    * **macOS** : `ffmpeg -f audiotoolbox -` écrit directement sur la sortie
      audio du système, dans un seul processus — pas de fichier, pas de
      démarrage de lecteur toutes les 150 ms ;
    * **Linux** : `paplay --raw` lit le PCM sur son entrée standard ;
    * **ailleurs** : des WAV de 0,5 s confiés à `audio.Player`.

    Le mode retenu est exposé (`mode`) et le son se tait proprement si le
    lecteur refuse : l'image continue.
    """

    CHUNK_SECONDS = 0.5

    def __init__(self, rate: int, channels: int = 1, ffmpeg: str | None = None):
        self.rate = max(8000, int(rate or 44100))
        self.channels = max(1, int(channels or 1))
        self.mode = "none"
        self.error = ""
        self.played = 0
        self._process: subprocess.Popen | None = None
        self._player = None
        self._buffer = bytearray()
        self._lock = threading.Lock()
        self._start(ffmpeg)

    def _start(self, ffmpeg: str | None) -> None:
        if sys.platform == "darwin":
            path = ffmpeg or video.ffmpeg_path()
            if path:
                command = [
                    path, "-hide_banner", "-loglevel", "error",
                    "-f", "s16le", "-ar", str(self.rate), "-ac", str(self.channels),
                    "-i", "pipe:0", "-f", "audiotoolbox", "-",
                ]
                if self._spawn(command, "stream"):
                    return
        if sys.platform.startswith("linux") and shutil.which("paplay"):
            command = ["paplay", "--raw", f"--rate={self.rate}",
                       f"--channels={self.channels}", "--format=s16le"]
            if self._spawn(command, "stream"):
                return
        self.mode = "chunks"
        self._player = audio.Player()

    def _spawn(self, command: list[str], mode: str) -> bool:
        try:
            self._process = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                bufsize=0,
            )
        except OSError as exc:
            self.error = str(exc)
            return False
        self.mode = mode
        return True

    def push(self, pcm: bytes) -> None:
        if not pcm:
            return
        with self._lock:
            if self.mode == "stream" and self._process is not None and self._process.stdin:
                try:
                    self._process.stdin.write(pcm)
                    self._process.stdin.flush()
                    self.played += len(pcm)
                    return
                except (OSError, ValueError) as exc:
                    self.error = f"lecture interrompue ({exc})"
                    self.mode = "none"
                    return
            if self.mode != "chunks" or self._player is None:
                return
            self._buffer.extend(pcm)
            step = int(self.rate * self.channels * 2 * self.CHUNK_SECONDS)
            if len(self._buffer) < step:
                return
            data = bytes(self._buffer)
            self._buffer.clear()
        wav = audio.to_wav(data, self.rate)
        if wav:
            self._player.push(wav)
            self.played += len(data)

    def close(self) -> None:
        process, self._process = self._process, None
        if process is not None:
            try:
                if process.stdin is not None:
                    process.stdin.close()
            except (OSError, ValueError):
                pass
            try:
                process.wait(timeout=1.5)
            except (OSError, subprocess.SubprocessError):
                try:
                    process.terminate()
                except OSError:
                    pass
        if self._player is not None:
            self._player.close()
            self._player = None
        self._buffer.clear()
        self.mode = "none"

    def summary(self) -> dict:
        return {"mode": self.mode, "played": self.played, "error": self.error}


# ---------------------------------------------------------------------------
# Flux en direct
# ---------------------------------------------------------------------------


class CastStream:
    """Reçoit l'image, le son et envoie les gestes à un téléphone Orbit Cast."""

    def __init__(self, host: str, code: str, port: int = PORT,
                 control_port: int = CONTROL_PORT, max_width: int = 0,
                 ffmpeg: str | None = None, name: str = "cast",
                 on_audio=None):
        self.host = host
        self.code = code
        self.port = int(port)
        self.control_port = int(control_port)
        self.max_width = int(max_width)
        self.ffmpeg = video.ffmpeg_path() if ffmpeg is None else ffmpeg
        self.name = name
        self.on_audio = on_audio
        self.error = ""
        self.control_error = ""
        self.info: dict = {}
        self.audio_rate = 0
        self.audio_channels = 1
        self.decoded = 0
        self.audio_bytes = 0
        self.started_at = 0.0
        self._sock: socket.socket | None = None
        self._reader = None
        self._control: socket.socket | None = None
        self._control_lock = threading.Lock()
        self._process: subprocess.Popen | None = None
        self._threads: list[threading.Thread] = []
        self._lock = threading.Lock()
        self._frame: screen.Frame | None = None
        self._ready = threading.Event()
        self._stop = False
        self._anchor = 0.0
        self._dropped = 0

    # -- cycle de vie ---------------------------------------------------
    def start(self) -> bool:
        if not self.ffmpeg:
            self.error = "ffmpeg absent (nécessaire pour décoder la vidéo)"
            return False
        try:
            sock = socket.create_connection((self.host, self.port), timeout=5.0)
            sock.settimeout(10.0)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.sendall(f"ORBIT1 {self.code}\n".encode("ascii"))
            self._reader = sock.makefile("rb")
            answer = _line(self._reader)
        except OSError as exc:
            self.error = f"téléphone injoignable ({exc.strerror or exc})"
            return False
        if not answer.startswith("OK "):
            self.error = "code refusé par le téléphone"
            self._close_socket(sock)
            return False
        parts = answer.split()
        try:
            width, height, rate, channels = (int(value) for value in parts[1:5])
        except (IndexError, ValueError):
            self.error = "réponse illisible du téléphone"
            self._close_socket(sock)
            return False
        self.info = {"width": width, "height": height, "audio_rate": rate,
                     "audio_channels": channels}
        self.audio_rate = rate
        self.audio_channels = channels
        self._sock = sock
        try:
            self._process = subprocess.Popen(
                self._decode_command(),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=0,
            )
        except OSError as exc:
            self.error = f"ffmpeg impossible : {exc}"
            self.stop()
            return False
        self.started_at = time.time()
        self._threads = [
            threading.Thread(target=self._read_loop, name=f"orbit-{self.name}-read", daemon=True),
            threading.Thread(target=self._decode_loop, name=f"orbit-{self.name}-decode", daemon=True),
        ]
        for thread in self._threads:
            thread.start()
        return True

    def _decode_command(self) -> list[str]:
        return video.decode_command(self.ffmpeg, self.max_width)

    # -- lecture --------------------------------------------------------
    def _read_loop(self) -> None:
        stream = self._reader
        process = self._process
        if stream is None or process is None or process.stdin is None:
            return
        while not self._stop:
            try:
                head = stream.read(HEADER.size)
                if len(head) < HEADER.size:
                    break
                kind, pts, length = HEADER.unpack(head)
                if length > 8_000_000:
                    self.error = "paquet vidéo absurde"
                    break
                payload = stream.read(length) if length else b""
                if len(payload) < length:
                    break
            except (OSError, ValueError, struct.error) as exc:
                if not self._stop:
                    self.error = self.error or f"flux interrompu ({exc})"
                break
            if kind == 2:
                self._accept_audio(pts, payload)
                continue
            try:
                process.stdin.write(payload)
                process.stdin.flush()
            except (OSError, ValueError) as exc:
                if not self._stop:
                    self.error = self.error or f"décodage interrompu ({exc})"
                break
        if not self._stop:
            self.error = self.error or "flux vidéo terminé"

    def _accept_audio(self, pts: int, payload: bytes) -> None:
        if not payload or self.on_audio is None:
            return
        if self._anchor == 0.0:
            self._anchor = time.time() - (pts / 1000.0)
        when = self._anchor + (pts / 1000.0)
        self.audio_bytes += len(payload)
        try:
            self.on_audio(when, payload)
        except Exception:
            # le son ne doit jamais casser l'image
            return

    def _decode_loop(self) -> None:
        process = self._process
        if process is None or process.stdout is None:
            return
        stream = video.PNGStream()
        while not self._stop:
            try:
                piece = process.stdout.read(65536)
            except (OSError, ValueError):
                break
            if not piece:
                break
            for picture in stream.feed(piece):
                size = video.png_size(picture) or (0, 0)
                if not size[0]:
                    continue
                frame = screen.Frame(
                    data=picture,
                    width=size[0],
                    height=size[1],
                    captured_at=time.time(),
                    scale=1.0,
                )
                with self._lock:
                    self._frame = frame
                    self.decoded += 1
                self._ready.set()
        if not self._stop and not self.error:
            self.error = "décodage vidéo terminé"

    def latest(self, consume: bool = True) -> screen.Frame | None:
        with self._lock:
            frame = self._frame
            if frame is not None and consume:
                self._frame = None
        if frame is not None:
            self._ready.clear()
        return frame

    def wait(self, timeout: float = 0.2) -> screen.Frame | None:
        if self._ready.wait(timeout):
            return self.latest()
        return None

    @property
    def running(self) -> bool:
        return not self._stop and any(thread.is_alive() for thread in self._threads)

    @property
    def dropped(self) -> int:
        return self._dropped

    # -- contrôle -------------------------------------------------------
    def _ensure_control(self) -> socket.socket | None:
        if self._control is not None:
            return self._control
        try:
            sock = socket.create_connection((self.host, self.control_port), timeout=4.0)
            sock.settimeout(4.0)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.sendall(f"ORBIT1 {self.code}\n".encode("ascii"))
            answer = _line(sock.makefile("rb"))
        except OSError as exc:
            self.control_error = f"contrôle injoignable ({exc.strerror or exc})"
            return None
        if not answer.startswith("OK"):
            self.control_error = "contrôle refusé par le téléphone"
            self._close_socket(sock)
            return None
        self._control = sock
        self.control_error = ""
        return sock

    def send(self, line: str) -> bool:
        """Envoie une commande de contrôle (``tap 10 20``) au téléphone."""
        if self._stop:
            return False
        with self._control_lock:
            sock = self._ensure_control()
            if sock is None:
                return False
            try:
                sock.sendall((line.rstrip("\n") + "\n").encode("ascii"))
                return True
            except OSError as exc:
                self.control_error = f"contrôle interrompu ({exc.strerror or exc})"
                self._close_socket(sock)
                self._control = None
                return False

    def tap(self, x: float, y: float) -> bool:
        return self.send(f"tap {int(round(x))} {int(round(y))}")

    def swipe(self, x1: float, y1: float, x2: float, y2: float, millis: int = 300) -> bool:
        return self.send(f"swipe {int(round(x1))} {int(round(y1))} "
                         f"{int(round(x2))} {int(round(y2))} {int(millis)}")

    def key(self, name: str) -> bool:
        return self.send(f"key {name}")

    def text(self, value: str) -> bool:
        """Écrit ``value`` dans le champ actif du téléphone (UTF-8, base64)."""
        if not value:
            return True
        encoded = base64.b64encode(str(value).encode("utf-8")).decode("ascii")
        return self.send(f"text {encoded}")

    # -- fin ------------------------------------------------------------
    def summary(self) -> dict:
        return {
            "decoded": self.decoded,
            "error": self.error,
            "control_error": self.control_error,
            "audio_rate": self.audio_rate,
            "audio_bytes": self.audio_bytes,
        }

    def stop(self) -> None:
        self._stop = True
        self._ready.set()
        process, self._process = self._process, None
        if process is not None:
            try:
                process.terminate()
                process.wait(timeout=2.0)
            except (OSError, subprocess.SubprocessError):
                try:
                    process.kill()
                except OSError:
                    pass
            for pipe in (process.stdin, process.stdout, process.stderr):
                try:
                    if pipe is not None:
                        pipe.close()
                except (OSError, ValueError):
                    pass
        self._close_socket(self._sock)
        self._close_socket(self._control)
        self._sock = None
        self._control = None
        self._reader = None
        for thread in self._threads:
            if thread.is_alive():
                thread.join(timeout=1.2)
        self._threads = []

    @staticmethod
    def _close_socket(sock: socket.socket | None) -> None:
        if sock is None:
            return
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            sock.close()
        except OSError:
            pass
