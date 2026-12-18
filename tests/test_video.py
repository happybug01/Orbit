"""Tests du décodage H.264 (module `orbit.video`), sans ffmpeg ni téléphone.

Un faux `ffmpeg` écrit des PNG connus sur sa sortie standard : on vérifie le
découpage du flux, la largeur/hauteur lue dans l'en-tête, la lecture « dernière
trame », l'arrêt propre et le message quand ffmpeg manque.
"""

from __future__ import annotations

import os
import shutil
import stat
import struct
import tempfile
import time
import unittest
import zlib
from pathlib import Path
from unittest import mock

from orbit import android, video

try:
    from ._script_support import install as install_script_support
except ImportError:  # découverte unittest en modules top-level
    from _script_support import install as install_script_support


def make_png(width: int = 4, height: int = 3, color: tuple[int, int, int] = (10, 20, 30)) -> bytes:
    """Un PNG minimal, sans dépendance."""
    raw = b"".join(b"\x00" + bytes(color) * width for _ in range(height))

    def chunk(tag: bytes, data: bytes) -> bytes:
        body = tag + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


FAKE_FFMPEG = """#!{python}
import sys, time
sys.stdout.buffer.write({first!r})
sys.stdout.buffer.flush()
time.sleep(0.05)
sys.stdout.buffer.write({second!r})
sys.stdout.buffer.flush()
time.sleep(2.0)
"""


class PNGStreamTest(unittest.TestCase):
    def test_frames_are_split_even_in_small_pieces(self):
        first, second = make_png(color=(1, 2, 3)), make_png(color=(9, 8, 7))
        stream = video.PNGStream()
        blob = b"bruit" + first + second
        found: list[bytes] = []
        for index in range(0, len(blob), 7):  # morceaux de 7 octets
            found.extend(stream.feed(blob[index:index + 7]))
        self.assertEqual(len(found), 2)
        self.assertEqual(found[0], first)
        self.assertEqual(found[1], second)
        self.assertEqual(stream.frames, 2)

    def test_incomplete_frame_waits(self):
        picture = make_png()
        stream = video.PNGStream()
        self.assertEqual(stream.feed(picture[:-6]), [])
        self.assertEqual(stream.feed(picture[-6:]), [picture])

    def test_png_size_reads_ihdr(self):
        self.assertEqual(video.png_size(make_png(12, 34)), (12, 34))
        self.assertIsNone(video.png_size(b"pas un png"))
        self.assertIsNone(video.png_size(b""))


class H264PlayerTest(unittest.TestCase):
    def setUp(self):
        install_script_support(self)
        self.folder = Path(tempfile.mkdtemp(prefix="orbit-video-test-"))
        self.first = make_png(6, 4, (200, 10, 10))
        self.second = make_png(6, 4, (10, 200, 10))
        script = self.folder / "ffmpeg"
        script.write_text(FAKE_FFMPEG.format(python=os.sys.executable,
                                             first=self.first, second=self.second))
        script.chmod(script.stat().st_mode | stat.S_IXUSR)
        self.ffmpeg = script

    def tearDown(self):
        import shutil

        shutil.rmtree(self.folder, ignore_errors=True)

    def _player(self) -> video.H264Player:
        return video.H264Player(["sleep", "5"], ffmpeg=str(self.ffmpeg), name="test")

    def test_frames_are_decoded_and_consumed_once(self):
        player = self._player()
        self.assertTrue(player.start())
        try:
            frame = None
            deadline = time.time() + 5
            while frame is None and time.time() < deadline:
                frame = player.latest()
                time.sleep(0.02)
            self.assertIsNotNone(frame)
            assert frame is not None
            self.assertEqual((frame.width, frame.height), (6, 4))
            # Le décodeur peut déjà avoir produit la seconde image : elle est
            # valide, mais la première ne doit jamais être consommée deux fois.
            second = player.latest()
            if second is not None:
                self.assertIsNot(second, frame)
            else:
                deadline = time.time() + 5
                while second is None and time.time() < deadline:
                    second = player.latest()
                    time.sleep(0.02)
            self.assertIsNotNone(second)
            self.assertIsNot(second, frame)
            self.assertEqual(player.decoded, 2)
        finally:
            player.stop()
        self.assertFalse(player.running)

    def test_missing_ffmpeg_is_reported(self):
        with mock.patch("orbit.video.ffmpeg_path", return_value=None):
            player = video.H264Player(["sleep", "1"], ffmpeg=None)
            self.assertFalse(player.start())
        self.assertIn("ffmpeg", player.error)

    def test_player_stops_without_frames(self):
        player = self._player()
        self.assertTrue(player.start())
        player.stop()
        self.assertFalse(player.running)


FFMPEG = os.environ.get("ORBIT_TEST_FFMPEG") or shutil.which("ffmpeg")


@unittest.skipUnless(FFMPEG, "ffmpeg absent (ORBIT_TEST_FFMPEG pour en indiquer un)")
class RealFFmpegTest(unittest.TestCase):
    """Avec un vrai ffmpeg : un vrai flux H.264 devient des PNG."""

    def test_real_h264_stream_is_decoded(self):
        import subprocess

        with tempfile.TemporaryDirectory() as tmp:
            stream = Path(tmp) / "screen.h264"
            try:
                subprocess.run(
                    [FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                     "-i", "testsrc=size=324x720:rate=30", "-t", "2", "-c:v", "libx264",
                     "-preset", "ultrafast", "-tune", "zerolatency", "-pix_fmt", "yuv420p",
                     "-f", "h264", str(stream)],
                    check=True, timeout=90, capture_output=True,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                self.skipTest(f"ffmpeg sans libx264 : {exc}")
            player = video.H264Player(["cat", str(stream)], ffmpeg=FFMPEG, name="real")
            self.assertTrue(player.start(), player.error)
            sizes = set()
            frames = 0
            deadline = time.time() + 8
            try:
                while frames < 5 and time.time() < deadline:
                    frame = player.latest()
                    if frame is None:
                        time.sleep(0.01)
                        continue
                    frames += 1
                    sizes.add((frame.width, frame.height))
            finally:
                player.stop()
        self.assertGreaterEqual(frames, 5)
        self.assertEqual(sizes, {(324, 720)})


class AndroidStreamTest(unittest.TestCase):
    def test_fit_size_keeps_ratio_and_even_numbers(self):
        self.assertEqual(android.fit_size((1080, 2400), 720), (324, 720))
        self.assertEqual(android.fit_size((1080, 2400), 960), (432, 960))
        self.assertEqual(android.fit_size((2560, 1600), 1280), (1280, 800))
        self.assertEqual(android.fit_size((1080, 1080), 1080), (1080, 1080))
        width, height = android.fit_size((1081, 2401), 721)
        self.assertEqual(width % 2, 0)
        self.assertEqual(height % 2, 0)

    def test_stream_command_uses_screenrecord(self):
        with mock.patch("orbit.android.adb_path", return_value="/usr/bin/adb"), \
                mock.patch("orbit.android.screen_size", return_value=(1080, 2400)), \
                mock.patch("orbit.video.H264Player") as player:
            android.stream("emulator-5554", max_width=720)
        command = player.call_args.args[0]
        self.assertEqual(command[0], "/usr/bin/adb")
        self.assertIn("exec-out", command)
        self.assertIn("screenrecord", command)
        self.assertIn("--output-format", command)
        self.assertIn("h264", command)
        self.assertIn("324x720", command)
        self.assertEqual(command[-1], "-")

    def test_stream_available_explains_what_is_missing(self):
        with mock.patch("orbit.android.available", return_value=(False, "adb introuvable")):
            ok, reason = android.stream_available()
        self.assertFalse(ok)
        self.assertIn("adb", reason)
        with mock.patch("orbit.android.available", return_value=(True, "adb")), \
                mock.patch("orbit.video.available", return_value=(False, "ffmpeg absent")):
            ok, reason = android.stream_available()
        self.assertFalse(ok)
        self.assertIn("ffmpeg", reason)
