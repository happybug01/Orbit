"""Décodage H.264 en trames PNG, pour un miroir fluide.

`adb shell screenrecord` produit un flux **H.264** en temps réel (l'encodeur
matériel du téléphone, 30 images/s). Orbit le fait décoder par `ffmpeg`, qui rend
des PNG — le format que Tk et le navigateur affichent sans dépendance Python.

Tout est en tuyaux : la source écrit sur la sortie standard, `ffmpeg` lit son
entrée standard, Orbit lit la sortie de `ffmpeg` et découpe les PNG au fil de
l'eau (en-tête puis `IEND`). Aucun fichier temporaire, aucune image en mémoire
plus longtemps que nécessaire : une trame remplace la précédente.

Sans `ffmpeg`, `available()` le dit et l'appelant garde le repli PNG (capture
image par image).
"""

from __future__ import annotations

import os
import shutil
import struct
import subprocess
import threading
import time
from pathlib import Path

from . import screen

SIGNATURE = b"\x89PNG\r\n\x1a\n"
SIGNATURE_END = b"IEND\xaeB`\x82"


CANDIDATES = (
    "~/orbit/bin/ffmpeg",          # dépôt autonome, sans installation système
    "~/.orbit/bin/ffmpeg",
    "/opt/homebrew/bin/ffmpeg",
    "/usr/local/bin/ffmpeg",
    "/usr/bin/ffmpeg",
)


def ffmpeg_path() -> str | None:
    """Chemin de ffmpeg, ou None (PATH, puis emplacements connus)."""
    found = shutil.which("ffmpeg")
    if found:
        return found
    for candidate in CANDIDATES:
        path = Path(candidate).expanduser()
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    return None


def available() -> tuple[bool, str]:
    path = ffmpeg_path()
    if path is None:
        return False, "ffmpeg absent (nécessaire pour décoder le flux H.264)"
    return True, path


# ---------------------------------------------------------------------------
# Découpage d'un flux PNG
# ---------------------------------------------------------------------------


class PNGStream:
    """Assemble des morceaux de flux en images PNG complètes."""

    def __init__(self) -> None:
        self.buffer = bytearray()
        self.frames = 0

    def feed(self, data: bytes) -> list[bytes]:
        if data:
            self.buffer.extend(data)
        found: list[bytes] = []
        while True:
            start = self.buffer.find(SIGNATURE)
            if start < 0:
                # rien d'utile : on garde la fin (une signature peut être coupée)
                if len(self.buffer) > len(SIGNATURE):
                    del self.buffer[: -len(SIGNATURE)]
                return found
            if start:
                del self.buffer[:start]
            end = self.buffer.find(SIGNATURE_END)
            if end < 0:
                return found
            end += len(SIGNATURE_END)
            found.append(bytes(self.buffer[:end]))
            del self.buffer[:end]
            self.frames += 1


def png_size(data: bytes) -> tuple[int, int] | None:
    """Largeur et hauteur lues dans l'en-tête IHDR (sans dépendance)."""
    if len(data) < 24 or not data.startswith(SIGNATURE):
        return None
    try:
        width, height = struct.unpack(">II", data[16:24])
    except struct.error:
        return None
    return int(width), int(height)


# ---------------------------------------------------------------------------
# Lecteur : source -> ffmpeg -> PNG les plus récents
# ---------------------------------------------------------------------------
def decode_command(ffmpeg: str, max_width: int = 0) -> list[str]:
    """Commande ffmpeg qui lit du H.264 sur son entrée et rend des PNG.

    Pas de `-fflags nobuffer` : avec un flux sans conteneur, ffmpeg 9 jette
    alors toutes les images. `probesize` petit + `analyzeduration 0` suffisent
    à démarrer sans attendre. La même commande sert au flux ADB et à Orbit Cast.
    """
    command = [
        str(ffmpeg),
        "-hide_banner", "-loglevel", "error",
        "-probesize", "32",
        "-analyzeduration", "0",
        "-f", "h264",
        "-i", "pipe:0",
    ]
    if max_width:
        command += ["-vf", f"scale='min({max_width},iw)':-2"]
    command += ["-fps_mode", "passthrough", "-f", "image2pipe", "-vcodec", "png", "pipe:1"]
    return command




class H264Player:
    """Décode un flux H.264 en direct et garde la dernière image prête.

    La lecture se fait dans un fil : `latest()` ne bloque jamais et renvoie la
    trame la plus récente **une seule fois**, ce qui évite d'envoyer deux fois la
    même image quand le réseau est plus lent que le décodeur.
    """

    def __init__(self, source: list[str], max_width: int = 0, fps: float = 0.0,
                 ffmpeg: str | None = None, name: str = "h264"):
        self.source = list(source)
        self.max_width = int(max_width)
        self.fps = float(fps)
        self.ffmpeg = ffmpeg or ffmpeg_path()
        self.name = name
        self.error = ""
        self.decoded = 0
        self.started_at = 0.0
        self._process_source: subprocess.Popen | None = None
        self._process_ffmpeg: subprocess.Popen | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._frame: screen.Frame | None = None
        self._ready = threading.Event()
        self._stop = False

    # -- cycle de vie ---------------------------------------------------
    def start(self) -> bool:
        if self.ffmpeg is None:
            self.error = available()[1]
            return False
        try:
            self._process_source = subprocess.Popen(
                self.source,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                bufsize=0,
            )
        except OSError as exc:
            self.error = f"source impossible : {exc}"
            return False
        command = self._decode_command()
        try:
            self._process_ffmpeg = subprocess.Popen(
                command,
                stdin=self._process_source.stdout,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=0,
            )
        except OSError as exc:
            self.error = f"ffmpeg impossible : {exc}"
            self.stop()
            return False
        self.started_at = time.time()
        self._thread = threading.Thread(target=self._loop, name=f"orbit-{self.name}", daemon=True)
        self._thread.start()
        return True

    def _decode_command(self) -> list[str]:
        return decode_command(self.ffmpeg, self.max_width)

    def _loop(self) -> None:
        stream = PNGStream()
        stdout = self._process_ffmpeg.stdout if self._process_ffmpeg else None
        while not self._stop and stdout is not None:
            try:
                piece = stdout.read(65536)
            except (OSError, ValueError):
                break
            if not piece:
                break
            for picture in stream.feed(piece):
                size = png_size(picture) or (0, 0)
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
        if not self._stop:
            self.error = self.error or self._stderr_text() or "flux vidéo terminé"

    def _stderr_text(self) -> str:
        process = self._process_ffmpeg
        if process is None or process.stderr is None:
            return ""
        try:
            text = process.stderr.read(2000) or b""
        except (OSError, ValueError):
            return ""
        return text.decode("utf-8", "replace").strip()

    # -- lecture --------------------------------------------------------
    def latest(self, consume: bool = True) -> screen.Frame | None:
        """La trame la plus récente, ou ``None`` s'il n'y a rien de neuf."""
        with self._lock:
            frame = self._frame
            if frame is not None and consume:
                self._frame = None
        if frame is not None:
            self._ready.clear()
        return frame

    def wait(self, timeout: float = 0.2) -> screen.Frame | None:
        """Comme `latest`, en attendant au plus ``timeout`` une nouvelle trame."""
        if self._ready.wait(timeout):
            return self.latest()
        return None

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and not self._stop

    def summary(self) -> dict:
        return {"decoded": self.decoded, "error": self.error, "fps": self.fps}

    def stop(self) -> None:
        self._stop = True
        self._ready.set()
        for process in (self._process_ffmpeg, self._process_source):
            if process is None:
                continue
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
        self._process_ffmpeg = None
        self._process_source = None
        thread, self._thread = self._thread, None
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.5)
