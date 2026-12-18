"""Orbit Cast : appairage, image, son et gestes, contre un faux téléphone.

Aucun appareil n'est nécessaire : un petit serveur joue le rôle de
l'application Android (deux ports, poignée de main par code, paquets
estampillés). Il permet de vérifier le protocole, le décodage, le son et le
contrôle sans câble ni émulateur.
"""

from __future__ import annotations

import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from unittest import mock

from orbit import cast, video

try:
    from ._script_support import install as install_script_support
except ImportError:  # découverte unittest en modules top-level
    from _script_support import install as install_script_support

SIGNATURE = b"\x89PNG\r\n\x1a\n"


def fake_png(width: int = 2, height: int = 2) -> bytes:
    """PNG minimal mais valide pour `PNGStream` et `png_size`."""
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    chunk = struct.pack(">I", len(ihdr)) + b"IHDR" + ihdr + struct.pack(">I", 0)
    return SIGNATURE + chunk + b"\x00\x00\x00\x00IEND\xaeB`\x82"


PNG = fake_png()


class FakePhone:
    """Un téléphone Orbit Cast simulé : deux ports, un code, des paquets."""

    def __init__(self, code: str = "123456", audio_rate: int = 16000,
                 audio: bytes = b"\x01\x00" * 800):
        self.code = code
        self.audio_rate = audio_rate
        self.audio = audio
        self.commands: list[str] = []
        self.connections = 0
        self.video = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.video.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.video.bind(("127.0.0.1", 0))
        self.video.listen(4)
        self.control = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.control.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.control.bind(("127.0.0.1", 0))
        self.control.listen(4)
        self.port = self.video.getsockname()[1]
        self.control_port = self.control.getsockname()[1]
        self.stop = False
        self.threads = [
            threading.Thread(target=self._accept, args=(self.video, True), daemon=True),
            threading.Thread(target=self._accept, args=(self.control, False), daemon=True),
        ]
        for thread in self.threads:
            thread.start()

    def close(self) -> None:
        self.stop = True
        for server in (self.video, self.control):
            try:
                server.close()
            except OSError:
                pass

    def _accept(self, server: socket.socket, is_video: bool) -> None:
        while not self.stop:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn, is_video), daemon=True).start()

    @staticmethod
    def _line(conn: socket.socket) -> str:
        data = bytearray()
        while len(data) < 200:
            char = conn.recv(1)
            if not char or char == b"\n":
                break
            data.extend(char)
        return data.decode("utf-8", "replace").strip()

    def _serve(self, conn: socket.socket, is_video: bool) -> None:
        try:
            conn.settimeout(5.0)
            hello = self._line(conn)
            if hello != f"ORBIT1 {self.code}":
                conn.sendall(b"NO\n")
                return
            if not is_video:
                conn.sendall(b"OK\n")
                while not self.stop:
                    line = self._line(conn)
                    if not line:
                        return
                    self.commands.append(line)
                return
            self.connections += 1
            conn.sendall(f"OK 320 640 {self.audio_rate} 1\n".encode("ascii"))
            conn.sendall(struct.pack(">BqI", 0, 0, 2) + b"\x00\x00")
            conn.sendall(struct.pack(">BqI", 1, 40, len(PNG)) + PNG)
            conn.sendall(struct.pack(">BqI", 2, 40, len(self.audio)) + self.audio)
            while not self.stop:
                time.sleep(0.2)
                try:
                    conn.sendall(struct.pack(">BqI", 2, 80, len(self.audio)) + self.audio)
                except OSError:
                    return
        finally:
            try:
                conn.close()
            except OSError:
                pass


class FakeFfmpegTest(unittest.TestCase):
    def setUp(self):
        install_script_support(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.phone = FakePhone()
        self.addCleanup(self.phone.close)
        self.addCleanup(self.tmp.cleanup)

    def fake_ffmpeg(self) -> str:
        """Un faux ffmpeg : recopie un PNG, ignore son entrée."""
        script = Path(self.tmp.name) / "ffmpeg"
        script.write_text(
            f"#!{sys.executable}\n"
            "import sys, time\n"
            f"sys.stdout.buffer.write({PNG!r})\n"
            "sys.stdout.buffer.flush()\n"
            "time.sleep(10)\n"
        )
        script.chmod(0o755)
        return str(script)

    def test_probe(self):
        info = cast.probe("127.0.0.1", "123456", self.phone.port, timeout=3.0)
        self.assertEqual(info["width"], 320)
        self.assertEqual(info["height"], 640)
        self.assertEqual(info["audio_rate"], 16000)

    def test_probe_wrong_code(self):
        with self.assertRaises(cast.CastError) as caught:
            cast.probe("127.0.0.1", "000000", self.phone.port, timeout=3.0)
        self.assertIn("refusé", str(caught.exception))

    def test_probe_unreachable(self):
        with socket.socket() as probe_socket:
            probe_socket.bind(("127.0.0.1", 0))
            port = probe_socket.getsockname()[1]
        with self.assertRaises(cast.CastError) as caught:
            cast.probe("127.0.0.1", "123456", port, timeout=0.5)
        self.assertIn("injoignable", str(caught.exception))

    def test_stream_video_and_audio(self):
        received: list[tuple[float, bytes]] = []
        stream = cast.CastStream(
            "127.0.0.1", "123456", port=self.phone.port,
            control_port=self.phone.control_port, ffmpeg=self.fake_ffmpeg(),
            on_audio=lambda at, pcm: received.append((at, pcm)),
        )
        self.addCleanup(stream.stop)
        self.assertTrue(stream.start(), stream.error)
        frame = None
        deadline = time.time() + 5.0
        while time.time() < deadline and frame is None:
            frame = stream.wait(0.1)
        self.assertIsNotNone(frame, "aucune image décodée")
        self.assertEqual((frame.width, frame.height), (2, 2))
        self.assertEqual(stream.audio_rate, 16000)
        deadline = time.time() + 3.0
        while time.time() < deadline and not received:
            time.sleep(0.05)
        self.assertTrue(received, "aucun son reçu")
        self.assertAlmostEqual(received[0][0], time.time(), delta=5.0)

    def test_control_commands(self):
        stream = cast.CastStream(
            "127.0.0.1", "123456", port=self.phone.port,
            control_port=self.phone.control_port, ffmpeg=self.fake_ffmpeg(),
        )
        self.addCleanup(stream.stop)
        self.assertTrue(stream.start(), stream.error)
        self.assertTrue(stream.tap(12.4, 30.6))
        self.assertTrue(stream.swipe(1, 2, 3, 4, 250))
        self.assertTrue(stream.key("home"))
        self.assertTrue(stream.text("héllo"))
        deadline = time.time() + 3.0
        while time.time() < deadline and len(self.phone.commands) < 4:
            time.sleep(0.05)
        self.assertEqual(self.phone.commands[:4],
                         ["tap 12 31", "swipe 1 2 3 4 250", "key home", "text aMOpbGxv"])

    def test_stream_stops(self):
        stream = cast.CastStream(
            "127.0.0.1", "123456", port=self.phone.port,
            control_port=self.phone.control_port, ffmpeg=self.fake_ffmpeg(),
        )
        self.assertTrue(stream.start(), stream.error)
        stream.stop()
        self.assertFalse(stream.running)
        self.assertFalse(stream.tap(1, 1))

    def test_scan_finds_listener(self):
        found = cast.scan(port=self.phone.port, subnet="127.0.0.1", timeout=0.5)
        self.assertEqual(found, ["127.0.0.1"])


class DecodeAvailabilityTest(unittest.TestCase):
    def test_decode_command_shape(self):
        command = video.decode_command("/usr/bin/ffmpeg", 720)
        self.assertEqual(command[0], "/usr/bin/ffmpeg")
        self.assertIn("-fps_mode", command)
        self.assertIn("scale='min(720,iw)':-2", command)

    def test_ffmpeg_absent_is_reported(self):
        stream = cast.CastStream("127.0.0.1", "123456", ffmpeg="", max_width=720)
        self.assertFalse(stream.start())
        self.assertIn("ffmpeg", stream.error)


class NodeCastControlTest(unittest.TestCase):
    """Le nœud traduit les commandes de l'interface en gestes Orbit Cast."""

    def setUp(self):
        from orbit.node import Node

        self.node = Node.__new__(Node)
        self.node._cast_stream = mock.Mock()
        self.node._cast_info = {"width": 320, "height": 640}
        self.node._android_down = None
        self.node.screen_state = {"error": ""}

    def test_text_is_forwarded(self):
        result = self.node._cast_control("text", {"text": "héllo"})
        self.assertTrue(result["ok"])
        self.node._cast_stream.text.assert_called_once_with("héllo")

    def test_empty_text_is_ignored(self):
        self.assertTrue(self.node._cast_control("text", {"text": ""})["ok"])
        self.node._cast_stream.text.assert_not_called()

    def test_home_and_back(self):
        self.node._cast_control("home", {})
        self.node._cast_control("back", {})
        self.assertEqual(self.node._cast_stream.key.call_args_list,
                         [mock.call("home"), mock.call("back")])

    def test_click_uses_phone_pixels(self):
        self.node._cast_control("click", {"x": 0.5, "y": 0.25})
        self.node._cast_stream.tap.assert_called_once_with(159.5, 159.75)

    def test_scroll_is_a_swipe(self):
        self.assertTrue(self.node._cast_control("scroll", {"amount": 1})["ok"])
        self.node._cast_stream.swipe.assert_called_once()
        first, second = self.node._cast_stream.swipe.call_args.args[:2]
        self.assertLess(first, second, "le doigt doit remonter pour faire défiler")


class PlaybackTest(unittest.TestCase):
    """Le son part en continu quand c'est possible, sinon par morceaux."""

    def test_stream_command_writes_pcm(self):
        process = mock.Mock()
        process.stdin = mock.Mock()
        with mock.patch("orbit.cast.subprocess.Popen", return_value=process) as spawn, \
                mock.patch("orbit.cast.sys.platform", "darwin"), \
                mock.patch("orbit.cast.video.ffmpeg_path", return_value="/usr/bin/ffmpeg"):
            player = cast.Playback(44100)
            self.assertEqual(player.mode, "stream")
            player.push(b"\x01\x02" * 100)
            process.stdin.write.assert_called_once()
            command = spawn.call_args.args[0]
            self.assertIn("audiotoolbox", command)
            self.assertIn("44100", command)
            player.close()

    def test_chunks_fallback(self):
        pushed: list[bytes] = []
        fake = mock.Mock()
        fake.push.side_effect = pushed.append
        with mock.patch("orbit.cast.subprocess.Popen", side_effect=OSError("non")), \
                mock.patch("orbit.cast.sys.platform", "win32"), \
                mock.patch("orbit.cast.audio.Player", return_value=fake):
            player = cast.Playback(16000)
            self.assertEqual(player.mode, "chunks")
            player.push(b"\x00\x00" * 1000)
            self.assertFalse(pushed, "moins d'un demi-seconde : rien à jouer")
            player.push(b"\x00\x00" * 16000)
            self.assertTrue(pushed, "un demi-seconde : un WAV part")
            self.assertTrue(pushed[0].startswith(b"RIFF"))
            player.close()


class RealFfmpegTest(unittest.TestCase):
    """Si ffmpeg est là, on décode un vrai flux H.264 d'un faux téléphone."""

    @unittest.skipUnless(video.ffmpeg_path(), "ffmpeg absent")
    def test_real_frames(self):
        ffmpeg = video.ffmpeg_path()
        with tempfile.TemporaryDirectory() as tmp:
            stream_file = Path(tmp) / "stream.h264"
            # un flux H.264 d'une seconde, généré localement
            import subprocess

            made = subprocess.run(
                [ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                 "-i", "testsrc=size=160x96:rate=10", "-t", "1", "-c:v", "libx264",
                 "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-f", "h264",
                 "-y", str(stream_file)],
                capture_output=True,
            )
            if made.returncode != 0 or not stream_file.exists():
                self.skipTest("libx264 absent")
            payload = stream_file.read_bytes()

            class Phone(FakePhone):
                def _serve(self, conn, is_video):
                    conn.settimeout(5.0)
                    hello = self._line(conn)
                    if hello != f"ORBIT1 {self.code}":
                        return
                    if not is_video:
                        conn.sendall(b"OK\n")
                        while True:
                            line = self._line(conn)
                            if not line:
                                return
                            self.commands.append(line)
                    conn.sendall(b"OK 160 96 0 1\n")
                    # un vrai téléphone émet en continu : ffmpeg ne lâche ses
                    # images qu'au fil de l'eau (ou à la fin du flux)
                    while not self.stop:
                        conn.sendall(struct.pack(">BqI", 1, 0, len(payload)) + payload)
                        time.sleep(0.15)

            phone = Phone(audio_rate=0)
            self.addCleanup(phone.close)
            stream = cast.CastStream("127.0.0.1", "123456", port=phone.port,
                                     control_port=phone.control_port, ffmpeg=ffmpeg)
            self.addCleanup(stream.stop)
            self.assertTrue(stream.start(), stream.error)
            frame = None
            deadline = time.time() + 6.0
            while time.time() < deadline and frame is None:
                frame = stream.wait(0.2)
            self.assertIsNotNone(frame)
            self.assertEqual((frame.width, frame.height), (160, 96))


if __name__ == "__main__":
    unittest.main()
