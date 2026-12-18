"""Tests du partage d'écran et du contrôle d'appareil.

Deux nœuds complets se parlent : demande, acceptation, flux de trames chiffrées,
et contrôle souris/clavier relayé. La capture et l'injection sont simulées, pour
que le test reste déterministe sur n'importe quelle machine.
"""

from __future__ import annotations

import asyncio
import base64
import json
import socket
import struct
import tempfile
import time
import unittest
import urllib.error
import urllib.request
import zlib
from pathlib import Path
from unittest import mock

from orbit import audio, control, screen
from orbit.config import Store
from orbit.httpserver import HttpApp
from orbit.node import Node


def make_png(width: int = 4, height: int = 3, color: tuple[int, int, int] = (30, 90, 180)) -> bytes:
    """Fabrique un PNG minimal valide (une couleur unie)."""
    raw = b"".join(b"\x00" + bytes(color) * width for _ in range(height))

    def chunk(tag: bytes, data: bytes) -> bytes:
        body = tag + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


PNG = make_png()


def free_port(kind: int = socket.SOCK_STREAM) -> int:
    with socket.socket(socket.AF_INET, kind) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def wait_until(predicate, timeout: float = 12.0, interval: float = 0.03, label: str = "condition"):
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        value = predicate()
        if asyncio.iscoroutine(value):
            value = await value
        if value:
            return value
        await asyncio.sleep(interval)
    raise AssertionError(f"délai dépassé en attendant : {label}")


# ---------------------------------------------------------------------------
# Modules
# ---------------------------------------------------------------------------


class ScreenModuleTest(unittest.TestCase):
    def test_png_size_and_frame_message(self):
        size = screen._png_size(PNG)
        self.assertEqual(size, (4, 3))
        frame = screen.Frame(data=PNG, width=4, height=3, captured_at=123.0, scale=0.5)
        message = frame.as_message(7)
        self.assertEqual(message["t"], "screen")
        self.assertEqual(message["kind"], "frame")
        self.assertEqual(message["seq"], 7)
        self.assertEqual((message["w"], message["h"]), (4, 3))
        self.assertEqual(base64.b64decode(message["data"]), PNG)

    def test_png_size_rejects_other_formats(self):
        self.assertIsNone(screen._png_size(b"pas une image"))
        self.assertIsNone(screen._png_size(b"\x89PNG\r\n\x1a\n" + b"\x00" * 40))

    def test_capture_without_backend(self):
        with mock.patch("orbit.screen.backend", return_value=None):
            self.assertIsNone(screen.capture(640))
            ok, reason = screen.available()
            self.assertFalse(ok)
            self.assertTrue(reason)

    def test_capturer_survives_a_failed_capture(self):
        capturer = screen.Capturer(max_width=640, fps=2.0)
        with mock.patch("orbit.screen.capture", return_value=None):
            self.assertIsNone(capturer.grab())
        self.assertIn("impossible", capturer.last_error)
        self.assertEqual(capturer.interval, 0.5)


class ControlModuleTest(unittest.TestCase):
    def test_unsupported_system(self):
        with mock.patch.object(control, "IS_MAC", False), mock.patch.object(control, "IS_WIN", False), \
                mock.patch.object(control, "IS_LINUX", True), \
                mock.patch("orbit.control.shutil.which", return_value=None), \
                mock.patch("orbit.control._load_xtest", return_value=None):
            self.assertFalse(control.move(0.5, 0.5))
            self.assertIn("XTest", control.last_error())
            ok, reason = control.permission()
            self.assertFalse(ok)
            self.assertIn("xdotool", reason)

    def test_empty_hotkey_is_refused(self):
        self.assertFalse(control.hotkey([]))
        self.assertTrue(control.last_error())

    def test_coordinates_are_clamped(self):
        with mock.patch("orbit.screen.display_info", return_value={
            "points_w": 100.0, "points_h": 50.0, "pixel_w": 100, "pixel_h": 50, "scale": 1.0,
        }):
            point = control._mac_point(-3.0, 8.0) if control.IS_MAC else control._linux_points(-3.0, 8.0)
            if control.IS_MAC:
                self.assertEqual((point.x, point.y), (0.0, 50.0))
            else:
                self.assertEqual(point, (0, 50))


# ---------------------------------------------------------------------------
# Deux nœuds : partage réel, capture et contrôle simulés
# ---------------------------------------------------------------------------


class FakeCapturer:
    """Capture simulée dont chaque trame est différente (comme un vrai écran animé)."""

    made = 0

    def __init__(self, max_width: int = 1152, fps: float = 2.5):
        self.max_width = max_width
        self.fps = fps
        self.frames = 0
        self.last_error = ""
        FakeCapturer.made += 1

    @property
    def interval(self) -> float:
        return 0.05

    def grab(self):
        self.frames += 1
        picture = make_png(4, 3, ((self.frames * 7) % 256, 90, 180 - (self.frames % 100)))
        return screen.Frame(data=picture, width=4, height=3, captured_at=time.time(), scale=0.25)

    def summary(self) -> dict:
        return {"frames": self.frames, "error": "", "max_width": self.max_width}


class StillCapturer(FakeCapturer):
    """Capture simulée qui renvoie toujours exactement la même image."""

    def grab(self):
        self.frames += 1
        return screen.Frame(data=PNG, width=4, height=3, captured_at=time.time(), scale=0.25)


class ScreenSharingTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.moves: list[tuple[float, float]] = []
        self.clicks: list[tuple] = []
        self.keys: list[list[str]] = []
        self.texts: list[str] = []

        self.patches = [
            mock.patch("orbit.node.screen.Capturer", FakeCapturer),
            mock.patch("orbit.node.screen.available", return_value=(True, "test")),
            mock.patch("orbit.node.control.available", return_value=(True, "test")),
            mock.patch("orbit.node.control.last_error", return_value=""),
            mock.patch("orbit.node.control.move", side_effect=lambda x, y: self.moves.append((x, y)) or True),
            mock.patch("orbit.node.control.press", return_value=True),
            mock.patch("orbit.node.control.release", return_value=True),
            mock.patch("orbit.node.control.click",
                       side_effect=lambda b="left", x=None, y=None, n=1: self.clicks.append((b, x, y, n)) or True),
            mock.patch("orbit.node.control.scroll", return_value=True),
            mock.patch("orbit.node.control.hotkey",
                       side_effect=lambda keys: self.keys.append(list(keys)) or True),
            mock.patch("orbit.node.control.type_text",
                       side_effect=lambda text: self.texts.append(text) or True),
            mock.patch("orbit.system.clipboard_get_text", return_value=None),
            mock.patch("orbit.system.notify", return_value=True),
        ]
        for patch in self.patches:
            patch.start()

        self.store_a = Store(root / "a")
        self.store_b = Store(root / "b")
        self.store_a.override(port=free_port(), ui_port=free_port(), discovery_port=free_port(socket.SOCK_DGRAM))
        self.store_b.override(port=free_port(), ui_port=free_port(), discovery_port=free_port(socket.SOCK_DGRAM))
        self.store_a.name = "Alpha"
        self.store_b.name = "Bravo"
        self.store_a.update_settings({"allow_screen_share": True, "allow_remote_control": True})

        self.node_a = Node(self.store_a, host="127.0.0.1", discovery_targets=[])
        self.node_b = Node(self.store_b, host="127.0.0.1", discovery_targets=[])
        await self.node_a.start()
        await self.node_b.start()
        self.http = HttpApp(self.store_a, self.node_a, bind="127.0.0.1")
        await self.http.start()

    async def asyncTearDown(self):
        await self.http.stop()
        await self.node_a.stop()
        await self.node_b.stop()
        for patch in self.patches:
            patch.stop()
        self.tmp.cleanup()

    async def _pair(self):
        result = await self.node_a.connect("127.0.0.1", self.store_b.port)
        self.assertTrue(result["ok"], result)
        a_id, b_id = self.store_a.device_id, self.store_b.device_id
        await wait_until(lambda: a_id in self.node_b.pending and b_id in self.node_a.pending,
                         label="demandes d'appairage")
        confirmation = await self.node_b.confirm_pairing(a_id, True)
        self.assertTrue(confirmation["ok"], confirmation)
        await wait_until(lambda: b_id in self.node_a.sessions and a_id in self.node_b.sessions,
                         label="sessions établies")
        return a_id, b_id

    async def _share(self, control_wanted: bool = False):
        """Bravo regarde l'écran d'Alpha, qui accepte."""
        a_id, b_id = await self._pair()
        queue = self.node_a.subscribe()
        await self.node_b.request_screen(a_id, control=control_wanted)
        event = await wait_until(lambda: self._take_event(queue, "screen-request"), label="demande reçue")
        self.assertEqual(event["peer"]["id"], b_id)
        self.assertEqual(event["control"], control_wanted)
        answer = await self.node_a.answer_screen(True, control_wanted)
        self.assertTrue(answer["accepted"])
        await wait_until(lambda: self.node_b.screen_state["received"] >= 1, label="première trame")
        return a_id, b_id, answer

    @staticmethod
    def _take_event(queue, kind: str):
        try:
            event = queue.get_nowait()
        except asyncio.QueueEmpty:
            return None
        return event if event.get("type") == kind else None

    async def test_frames_flow_and_control(self):
        a_id, _b_id, answer = await self._share(control_wanted=True)
        self.assertTrue(answer["control"])
        state = self.node_b.screen_state
        self.assertEqual(state["role"], "viewer")
        self.assertTrue(state["active"])
        self.assertTrue(state["control"])
        self.assertEqual((state["width"], state["height"]), (4, 3))
        self.assertEqual(screen._png_size(self.node_b.latest_frame() or b""), (4, 3))

        await wait_until(lambda: self.node_a.screen_state["sent"] >= 2, label="deuxième trame")
        host_state = self.node_a.screen_state
        self.assertEqual(host_state["role"], "host")
        self.assertTrue(host_state["active"])

        # contrôle : souris, molette, raccourci, texte
        await self.node_b.send_control("move", {"x": 0.25, "y": 0.75})
        await self.node_b.send_control("scroll", {"amount": 2})
        await self.node_b.send_control("key", {"keys": ["cmd", "c"]})
        await self.node_b.send_control("text", {"text": "bonjour"})
        await wait_until(lambda: self.moves and self.keys and self.texts, label="contrôle relayé")
        self.assertAlmostEqual(self.moves[-1][0], 0.25, places=3)
        self.assertEqual(self.keys[-1], ["cmd", "c"])
        self.assertEqual(self.texts[-1], "bonjour")

        # arrêt propre des deux côtés
        await self.node_b.stop_screen()
        await wait_until(lambda: not self.node_a.screen_state["active"], label="hôte arrêté")
        self.assertIsNone(self.node_b.latest_frame())

    async def test_control_requires_authorisation(self):
        _a_id, _b_id, answer = await self._share(control_wanted=False)
        self.assertFalse(answer["control"])
        self.assertFalse(self.node_b.screen_state["control"])
        with self.assertRaises(ValueError):
            await self.node_b.send_control("click", {"x": 0.5, "y": 0.5})
        self.assertEqual(self.clicks, [])

    async def test_denial_is_reported(self):
        a_id, _b_id = await self._pair()
        await self.node_b.request_screen(a_id)
        await wait_until(lambda: self.node_a.screen_state["pending"], label="demande en attente")
        result = await self.node_a.answer_screen(False)
        self.assertFalse(result["accepted"])
        await wait_until(lambda: "refus" in (self.node_b.screen_state["error"] or ""), label="refus reçu")
        self.assertFalse(self.node_b.screen_state["active"])

    async def test_share_disabled_refuses_immediately(self):
        self.store_a.update_settings({"allow_screen_share": False})
        a_id, _b_id = await self._pair()
        await self.node_b.request_screen(a_id)
        await wait_until(lambda: "refus" in (self.node_b.screen_state["error"] or ""),
                         label="refus automatique")
        self.assertIsNone(self.node_a.screen_state["pending"])

    async def test_http_actions_and_frame(self):
        token = self.store_a.ui_token
        base = f"http://127.0.0.1:{self.http.port}"

        def fetch(path: str):
            request = urllib.request.Request(f"{base}{path}")
            with urllib.request.urlopen(request, timeout=8) as response:
                return response.headers.get("Content-Type"), response.read()

        # sans partage : 404 (l'appel bloquant passe par un fil, sinon il gênerait
        # la boucle asyncio qui sert ce même serveur)
        with self.assertRaises(urllib.error.HTTPError) as caught:
            await asyncio.to_thread(fetch, f"/api/screen/frame?t={token}")
        self.assertEqual(caught.exception.code, 404)

        await self._share(control_wanted=False)

        def fetch_headers(path: str):
            request = urllib.request.Request(f"{base}{path}")
            with urllib.request.urlopen(request, timeout=8) as response:
                return dict(response.headers), response.read()

        headers, body = await asyncio.to_thread(fetch_headers, f"/api/screen/frame?t={token}")
        self.assertEqual(headers.get("Content-Type"), "image/png")
        self.assertEqual(screen._png_size(body), (4, 3))
        # l'horodatage permet de caler le son sur l'image
        self.assertGreater(float(headers.get("X-Orbit-At") or 0), 0)
        self.assertGreaterEqual(int(headers.get("X-Orbit-Seq") or 0), 1)

        # sans son reçu, l'API répond 204 (corps vide) et le navigateur ne joue rien
        _ctype, empty = await asyncio.to_thread(fetch, f"/api/screen/audio?t={token}&since=0")
        self.assertEqual(empty, b"")

        def post(payload: dict) -> dict:
            data = json.dumps(payload).encode()
            request = urllib.request.Request(
                f"{base}/api/action", data=data,
                headers={"Content-Type": "application/json", "x-orbit-token": token},
            )
            with urllib.request.urlopen(request, timeout=8) as response:
                return json.loads(response.read())

        result = await asyncio.to_thread(post, {"action": "screen.stop"})
        self.assertTrue(result["ok"])
        await wait_until(lambda: not self.node_a.screen_state["active"], label="partage arrêté")



    async def test_viewer_width_hint_limits_capture(self):
        """Le spectateur impose la largeur : capturer plus grand ne sert à rien."""
        a_id, _b_id = await self._pair()
        await self.node_b.request_screen(a_id, max_width=640)
        await wait_until(lambda: self.node_a.screen_state["pending"], label="demande")
        self.assertEqual(self.node_a.screen_state["pending"]["width"], 640)
        await self.node_a.answer_screen(True)
        await wait_until(lambda: self.node_a._capturer is not None, label="capture démarrée")
        self.assertLessEqual(self.node_a._capturer.max_width, 640)
        await self.node_b.stop_screen()

    async def test_still_screen_is_not_resent(self):
        """Un écran immobile ne consomme presque rien : une trame, puis silence."""
        with mock.patch("orbit.node.screen.Capturer", StillCapturer):
            await self._share(control_wanted=False)
            await asyncio.sleep(1.2)
        host = self.node_a.screen_state
        self.assertLessEqual(host["sent"], 2)
        self.assertGreaterEqual(host["skipped"], 2)
        self.assertEqual(self.node_b.screen_state["received"], host["sent"])

    async def test_audio_needs_capture_and_is_transported(self):
        """Le son suit la même négociation que le contrôle, et arrive au lecteur."""
        played: list[bytes] = []

        class FakeRecorder:
            def __init__(self, source: str = "", chunk_seconds: float = 0.5):
                self.error = ""
                self.chunks = 0

            def start(self) -> bool:
                return True

            def read(self, timeout: float = 2.0):
                if self.chunks >= 3:
                    return None
                self.chunks += 1
                time.sleep(0.05)
                return audio.to_wav(b"\x00\x01" * 800)

            def stop(self) -> None:
                pass

        class FakePlayer:
            def __init__(self, max_queue: int = 3):
                self.error = ""

            def push(self, data: bytes) -> None:
                played.append(data)

            def close(self) -> None:
                pass

        with mock.patch("orbit.node.audio.Recorder", FakeRecorder), \
                mock.patch("orbit.node.audio.Player", FakePlayer), \
                mock.patch("orbit.node.audio.available", return_value=(True, "test")), \
                mock.patch("orbit.node.audio.playback_available", return_value=(True, "test")):
            a_id, _b_id = await self._pair()
            await self.node_b.request_screen(a_id, control=False, with_audio=True)
            await wait_until(lambda: self.node_a.screen_state["pending"], label="demande")
            self.assertTrue(self.node_a.screen_state["pending"]["audio"])
            answer = await self.node_a.answer_screen(True, with_audio=True)
            self.assertTrue(answer["control"] is False)
            await wait_until(lambda: self.node_b.screen_state["audio_chunks"] >= 1, label="morceau audio")
            self.assertTrue(self.node_b.screen_state["audio"])
            await wait_until(lambda: played, label="lecteur alimenté")
            self.assertEqual(audio.wav_duration(played[0]), 0.05)
            # le morceau porte son estampille : le navigateur peut le caler
            chunk = self.node_b.audio_chunk(0)
            self.assertIsNotNone(chunk)
            self.assertGreater(chunk["at"], 0)
            self.assertGreater(chunk["seq"], 0)
            self.assertTrue(chunk["wav"])
            self.assertIsNone(self.node_b.audio_chunk(chunk["seq"]))
            self.assertIn("sync", self.node_b.screen_view())

    async def test_audio_is_refused_without_capture(self):
        with mock.patch("orbit.node.audio.available", return_value=(False, "aucun périphérique")):
            a_id, _b_id = await self._pair()
            await self.node_b.request_screen(a_id, with_audio=True)
            await wait_until(lambda: self.node_a.screen_state["pending"], label="demande")
            answer = await self.node_a.answer_screen(True, with_audio=True)
        self.assertFalse(answer["accepted"] is False)
        self.assertTrue(answer.get("accepted"))
        self.assertFalse(self.node_a.screen_state["audio"])


class WaylandControlTest(unittest.TestCase):
    """Sous Wayland, ydotool (ou wtype) remplace XTest."""

    def setUp(self):
        control._YDOTOOL_HELP = None
        self.calls: list[list[str]] = []
        self.patches = [
            mock.patch.object(control, "IS_MAC", False),
            mock.patch.object(control, "IS_WIN", False),
            mock.patch.object(control, "IS_LINUX", True),
            mock.patch("orbit.screen.display_info", return_value={
                "points_w": 100.0, "points_h": 50.0, "pixel_w": 100, "pixel_h": 50, "scale": 1.0,
            }),
            mock.patch("orbit.control.subprocess.run", side_effect=self._run),
        ]
        for patch in self.patches:
            patch.start()

    def tearDown(self):
        for patch in self.patches:
            patch.stop()
        control._YDOTOOL_HELP = None

    def _run(self, command, **kwargs):
        self.calls.append(list(command))
        done = mock.Mock()
        done.returncode = 0
        done.stdout = b"click mousemove key type wheel"
        return done

    def test_ydotool_preferred_on_wayland(self):
        with mock.patch.dict("os.environ", {"WAYLAND_DISPLAY": "wayland-0"}), \
                mock.patch("orbit.control.shutil.which",
                           side_effect=lambda name: "/usr/bin/ydotool" if name == "ydotool" else None):
            self.assertEqual(control._linux_backend(), "ydotool")
            ok, reason = control.permission()
            self.assertTrue(ok)
            self.assertIn("ydotool", reason)
            self.assertTrue(control.move(0.5, 0.5))
            self.assertEqual(self.calls[-1][:4], ["ydotool", "mousemove", "--absolute", "-x"])
            self.assertIn("50", self.calls[-1])
            self.assertTrue(control.click("right"))
            self.assertEqual(self.calls[-1], ["ydotool", "click", "0x4"])

    def test_wtype_only_is_honest_about_mouse(self):
        with mock.patch.dict("os.environ", {"WAYLAND_DISPLAY": "wayland-0"}), \
                mock.patch("orbit.control.shutil.which",
                           side_effect=lambda name: "/usr/bin/wtype" if name == "wtype" else None):
            self.assertEqual(control._linux_backend(), "wtype")
            ok, reason = control.permission()
            self.assertTrue(ok)
            self.assertIn("clavier seulement", reason)
            self.assertFalse(control.move(0.2, 0.2))
            self.assertIn("Wayland", control.last_error())
            self.assertTrue(control.type_text("bonjour"))
            self.assertEqual(self.calls[-1][:2], ["wtype", "text"])

    def test_x11_falls_back_to_xdotool(self):
        with mock.patch.dict("os.environ", {}, clear=True), \
                mock.patch("orbit.control.shutil.which",
                           side_effect=lambda name: "/usr/bin/xdotool" if name == "xdotool" else None):
            self.assertEqual(control._linux_backend(), "xdotool")
            self.assertTrue(control.move(0.25, 0.5))
            self.assertEqual(self.calls[-1][:2], ["xdotool", "mousemove"])


class WebScreenViewTest(unittest.TestCase):
    """Le navigateur (donc le téléphone) peut regarder l'écran, en lecture seule."""

    def test_html_and_js_wire_the_screen_view(self):
        root = Path(__file__).resolve().parent.parent / "orbit" / "web"
        html = (root / "index.html").read_text(encoding="utf-8")
        script = (root / "app.js").read_text(encoding="utf-8")
        styles = (root / "styles.css").read_text(encoding="utf-8")
        for element in ("screen-stage", "screen-frame", "screen-target", "btn-screen-ask", "btn-screen-stop"):
            self.assertIn(element, html, element)
        self.assertIn("/api/screen/frame", script)
        self.assertIn("screen.request", script)
        self.assertIn(".screen-stage", styles)


class ScreenStateTest(unittest.TestCase):
    def test_view_has_capabilities_and_no_frame(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "home")
            node = Node(store, host="127.0.0.1", discovery_targets=[])
            state = node.screen_view()
            for key in ("role", "active", "control", "share_ready", "control_ready",
                        "allow_share", "allow_control", "has_frame"):
                self.assertIn(key, state)
            self.assertFalse(state["has_frame"])
            self.assertIsNone(node.latest_frame())
            self.assertIn("screen", node.state())
