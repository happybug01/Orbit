"""Tests du contrôle Android par ADB (USB et sans fil), sans téléphone branché.

Un faux `adb` (script Python) est placé en tête de PATH : il répond comme un vrai
(`devices`, `mdns services`, `pair`, `connect`, `wm size`, `screencap`) et
**journalise** chaque commande. Tout le chemin est donc exercé pour de vrai :
sous-processus, mDNS, appairage, PNG, coordonnées.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import socket
import stat
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from orbit import android, screen
from orbit.config import Store
from orbit.node import Node

try:
    from ._script_support import install as install_script_support
except ImportError:  # découverte unittest en modules top-level
    from _script_support import install as install_script_support

PAIR_CODE = "123456"
PAIR_ADDRESS = "192.168.1.50:40001"
WIRELESS_SERIAL = "192.168.1.50:40002"

FAKE_ADB = r'''#!__PYTHON__
"""Faux adb : un Pixel en USB, un autre en sans fil, et un journal."""
import json, os, pathlib, struct, sys, time, zlib

LOG = pathlib.Path(os.environ["FAKE_ADB_LOG"])
STATE = pathlib.Path(os.environ.get("FAKE_ADB_STATE") or (str(LOG) + ".state"))
PAIR = "192.168.1.50:40001"
WIRELESS = "192.168.1.50:40002"

def load():
    try:
        return json.loads(STATE.read_text())
    except Exception:
        return {"wireless": []}

def save(data):
    STATE.write_text(json.dumps(data))

def png(width=1200, height=600):
    # l'écran bouge : la première ligne change à chaque capture, sinon Orbit
    # (à raison) ne renvoie pas une trame identique
    stamp = int(time.time() * 8) % 250
    raw = b"\x00" + bytes((stamp, 40, 60)) + bytes((20, 40, 60)) * (width - 1)
    raw += b"".join(b"\x00" + bytes((20, 40, 60)) * width for _ in range(height - 1))
    def chunk(tag, data):
        body = tag + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")

args = sys.argv[1:]
LOG.open("a").write(" ".join(args) + "\n")
if args[:1] == ["version"]:
    print("Android Debug Bridge version 1.0.41")
    sys.exit(0)
if args[:1] == ["mdns"]:
    if args[1:2] == ["check"]:
        print("mdns daemon version [ok]")
    elif args[1:2] == ["services"]:
        print("List of discovered mdns services")
        print("adb-R58M99999-pairing\t_adb-tls-pairing._tcp\t" + PAIR)
        print("adb-R58M99999\t_adb-tls-connect._tcp\t" + WIRELESS)
    sys.exit(0)
if args[:1] == ["pair"]:
    address = args[1] if len(args) > 1 else ""
    code = args[2] if len(args) > 2 else ""
    if code.strip() != "123456":
        print("Failed: Wrong password or connection was dropped.")
        sys.exit(1)
    data = load()
    if WIRELESS not in data["wireless"]:
        data["wireless"].append(WIRELESS)
    save(data)
    print("Successfully paired to " + address + " [guid=adb-R58M99999]")
    sys.exit(0)
if args[:1] == ["connect"]:
    address = args[1] if len(args) > 1 else ""
    if address != WIRELESS:
        print("failed to connect to '" + address + "': Connection refused")
        sys.exit(1)
    data = load()
    if address not in data["wireless"]:
        data["wireless"].append(address)
    save(data)
    print("connected to " + address)
    sys.exit(0)
if args[:1] == ["disconnect"]:
    address = args[1] if len(args) > 1 else ""
    data = load()
    data["wireless"] = [item for item in data["wireless"] if item != address]
    save(data)
    print("disconnected " + address)
    sys.exit(0)
if len(args) >= 2 and args[0] == "-s":
    args = args[2:]
if args[:1] == ["devices"]:
    print("List of devices attached")
    print("emulator-5554          device product:sdk model:Pixel_7 device:generic_x86")
    print("R58M12345              unauthorized usb:1-1")
    for serial in load()["wireless"]:
        print(serial + "        device product:wireless model:Pixel_8 device:wireless")
    sys.exit(0)
if args[:2] == ["shell", "wm"]:
    print("Physical size: 1080x2400")
    sys.exit(0)
if args[:2] == ["exec-out", "screencap"]:
    sys.stdout.buffer.write(png())
    sys.exit(0)
if args[:2] == ["exec-out", "screenrecord"]:
    # miroir fluide : un vrai flux H.264, s'il y en a un sous la main
    source = os.environ.get("FAKE_ADB_H264")
    if source and pathlib.Path(source).is_file():
        sys.stdout.buffer.write(pathlib.Path(source).read_bytes())
    sys.exit(0)
if args[:1] == ["shell"]:
    sys.exit(0)
sys.exit(0)
'''


def free_port(kind: int = socket.SOCK_STREAM) -> int:
    with socket.socket(socket.AF_INET, kind) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def wait_until(predicate, timeout: float = 15.0, interval: float = 0.05, label: str = "condition"):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = predicate()
        if asyncio.iscoroutine(value):
            value = await value
        if value:
            return value
        await asyncio.sleep(interval)
    raise AssertionError(f"délai dépassé : {label}")


def write_fake_adb(root: Path) -> Path:
    """Installe le faux adb dans `root/bin` et renvoie son chemin."""
    binary = root / "bin"
    binary.mkdir(parents=True, exist_ok=True)
    script = binary / "adb"
    script.write_text(FAKE_ADB.replace("__PYTHON__", os.sys.executable))
    script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return script


class FakeAdbCase(unittest.TestCase):
    """Installe un faux adb et l'expose via `adb_path`."""

    def setUp(self):
        install_script_support(self)
        self.folder = Path(tempfile.mkdtemp(prefix="orbit-test-adb-"))
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.script = write_fake_adb(self.folder)
        self.log = self.folder / "adb.log"
        self.log.write_text("")
        self.state_file = self.folder / "adb.state"
        patches = [
            mock.patch("orbit.android.adb_path", return_value=str(self.script)),
            mock.patch("orbit.android.stream_available", return_value=(False, "test")),
            mock.patch.dict(
                os.environ,
                {"FAKE_ADB_LOG": str(self.log), "FAKE_ADB_STATE": str(self.state_file)},
            ),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def commands(self) -> list[str]:
        return [line for line in self.log.read_text().splitlines() if line]


class AndroidModuleTest(FakeAdbCase):
    def test_devices_and_sizes(self):
        found = android.devices()
        self.assertEqual(len(found), 2)
        pixel = found[0]
        self.assertEqual(pixel["serial"], "emulator-5554")
        self.assertEqual(pixel["model"], "Pixel 7")
        self.assertEqual(pixel["state"], "device")
        self.assertEqual(found[1]["state"], "unauthorized")
        self.assertEqual(android.screen_size("emulator-5554"), (1080, 2400))
        self.assertEqual(android.peer_id("emulator-5554"), "android:emulator-5554")
        self.assertEqual(android.serial_of("android:emulator-5554"), "emulator-5554")
        self.assertIsNone(android.serial_of("abc123"))

    def test_wireless_helpers(self):
        self.assertTrue(android.is_wireless("192.168.1.50:40002"))
        self.assertFalse(android.is_wireless("R58M12345"))
        self.assertEqual(android.address_of("android:192.168.1.50:40002"), "192.168.1.50:40002")
        self.assertEqual(android.wireless_serials(), [])

    def test_capture_returns_a_png(self):
        frame = android.capture("emulator-5554", max_width=900)
        self.assertIsNotNone(frame)
        size = screen.png_size(frame.data)
        self.assertIsNotNone(size)
        self.assertLessEqual(size[0], 1200)
        self.assertGreater(frame.scale, 0)

    def test_input_commands_and_coordinates(self):
        self.assertTrue(android.tap("emulator-5554", 0.5, 0.5))
        self.assertTrue(android.swipe("emulator-5554", 0.2, 0.8, 0.2, 0.3, 200))
        self.assertTrue(android.key("emulator-5554", "back"))
        self.assertTrue(android.text("emulator-5554", "bonjour toi"))
        self.assertTrue(android.scroll("emulator-5554", 2))
        commands = self.commands()
        # 0,5 × (1080-1) = 539,5 -> 540 ; 0,5 × (2400-1) = 1199,5 -> 1200
        self.assertTrue(any(c.endswith("input tap 540 1200") for c in commands), commands)
        self.assertTrue(any(c.endswith("input swipe 216 1919 216 720 200") for c in commands), commands)
        self.assertTrue(any("input keyevent KEYCODE_BACK" in c for c in commands))
        self.assertTrue(any("input text 'bonjour%stoi'" in c for c in commands))
        self.assertTrue(any("input roll 0 2" in c for c in commands))
        self.assertFalse(android.key("emulator-5554", "touche-bidon"))

    def test_mdns_services_are_parsed(self):
        services = android.mdns_services()
        self.assertEqual(len(services), 2)
        pairing = [s for s in services if s["kind"] == "pairing"]
        connect = [s for s in services if s["kind"] == "connect"]
        self.assertEqual(pairing[0]["address"], PAIR_ADDRESS)
        self.assertEqual(pairing[0]["host"], "192.168.1.50")
        self.assertEqual(pairing[0]["port"], 40001)
        self.assertEqual(connect[0]["address"], WIRELESS_SERIAL)
        self.assertEqual(android.mdns_reason(), "")
        with mock.patch("orbit.android._run", return_value=(0, b"ERROR: mdns discovery disabled", b"")):
            self.assertIn("disabled", android.mdns_reason())

    def test_pair_connect_disconnect(self):
        ok, message = android.pair(PAIR_ADDRESS, "000000")
        self.assertFalse(ok)
        self.assertIn("Failed", message)
        ok, message = android.pair(PAIR_ADDRESS, PAIR_CODE)
        self.assertTrue(ok, message)
        self.assertIn("Successfully paired", message)
        self.assertEqual(android.wireless_serials(), [WIRELESS_SERIAL])

        ok, message = android.connect("192.168.1.99:5555")
        self.assertFalse(ok)
        self.assertIn("failed", message.lower())
        ok, message = android.connect(WIRELESS_SERIAL)
        self.assertTrue(ok, message)
        self.assertIn("connected to", message)

        ok, _message = android.disconnect(WIRELESS_SERIAL)
        self.assertTrue(ok)
        self.assertEqual(android.wireless_serials(), [])
        ok, _message = android.disconnect("android:" + WIRELESS_SERIAL)
        self.assertTrue(ok)

    def test_missing_adb_is_reported(self):
        with mock.patch("orbit.android.adb_path", return_value=None):
            ok, reason = android.available()
            self.assertFalse(ok)
            self.assertIn("adb", reason)
            self.assertEqual(android.devices(), [])
            self.assertEqual(android.mdns_services(), [])

    def test_windows_sdk_candidate(self):
        with mock.patch("orbit.android.IS_WIN", True), \
                mock.patch.dict(os.environ, {"LOCALAPPDATA": r"C:\Users\moi\AppData\Local"}):
            found = android.candidates()
        self.assertTrue(any("AppData" in path and path.endswith("adb.exe") for path in found), found)


class NodeCase(unittest.IsolatedAsyncioTestCase):
    """Un nœud complet, avec le faux adb branché dessus."""

    async def asyncSetUp(self):
        install_script_support(self)
        self.folder = Path(tempfile.mkdtemp(prefix="orbit-test-android-"))
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.script = write_fake_adb(self.folder)
        self.log = self.folder / "adb.log"
        self.log.write_text("")
        self.state_file = self.folder / "adb.state"
        patches = [
            mock.patch("orbit.android.adb_path", return_value=str(self.script)),
            mock.patch("orbit.android.stream_available", return_value=(False, "test")),
            mock.patch.dict(
                os.environ,
                {"FAKE_ADB_LOG": str(self.log), "FAKE_ADB_STATE": str(self.state_file)},
            ),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.store = Store(self.folder / "home")
        self.store.override(port=free_port(), ui_port=free_port(),
                            discovery_port=free_port(socket.SOCK_DGRAM))
        self.store.update_settings({"screen_fps": 4.0})
        self.node = Node(self.store, host="127.0.0.1", discovery_targets=[])
        await self.node.start()
        self.addAsyncCleanup(self.node.stop)

    def commands(self) -> list[str]:
        return [line for line in self.log.read_text().splitlines() if line]


class AndroidSessionTest(NodeCase):
    """Session complète : capture ADB, contrôle, arrêt."""

    async def test_android_appears_as_a_peer(self):
        peers = {p["id"]: p for p in self.node.peers()}
        self.assertIn("android:emulator-5554", peers)
        peer = peers["android:emulator-5554"]
        self.assertEqual(peer["platform"], "android")
        self.assertEqual(peer["transport"], "adb")
        self.assertEqual(peer["status"], "connected")
        self.assertFalse(peer["wireless"])
        self.assertEqual(peers["android:R58M12345"]["status"], "unpaired")

    async def test_screen_and_control_flow(self):
        result = await self.node.request_screen("android:emulator-5554", control=True, max_width=800)
        self.assertTrue(result["ok"], result)
        await wait_until(lambda: self.node.screen_state["received"] >= 1, label="première trame")
        state = self.node.screen_state
        self.assertEqual(state["role"], "viewer")
        self.assertTrue(state["control"])
        self.assertTrue(state["active"])
        self.assertEqual(self.node.screen_view()["android_serial"], "emulator-5554")
        self.assertIsNotNone(self.node.latest_frame())
        self.assertEqual(screen.png_size(self.node.latest_frame() or b""), (800, 400))

        await self.node.send_control("click", {"x": 0.25, "y": 0.25})
        await self.node.send_control("down", {"x": 0.8, "y": 0.8})
        await asyncio.sleep(0.05)
        await self.node.send_control("up", {"x": 0.2, "y": 0.3})
        await self.node.send_control("text", {"text": "salut"})
        await self.node.send_control("key", {"keys": ["back"]})
        commands = self.commands()
        self.assertTrue(any(c.endswith("input tap 270 600") for c in commands), commands)
        self.assertTrue(any("input swipe" in c for c in commands), commands)
        self.assertTrue(any("input text 'salut'" in c for c in commands), commands)
        self.assertTrue(any("input keyevent KEYCODE_BACK" in c for c in commands), commands)

        await self.node.stop_screen()
        await wait_until(lambda: not self.node.screen_state["active"], label="arrêt")
        self.assertIsNone(self.node.latest_frame())

    async def test_control_requires_flag(self):
        await self.node.request_screen("android:emulator-5554", control=False)
        await wait_until(lambda: self.node.screen_state["received"] >= 1, label="trame")
        with self.assertRaises(ValueError):
            await self.node.send_control("click", {"x": 0.5, "y": 0.5})
        await self.node.stop_screen()

    async def test_broken_stream_falls_back_to_png(self):
        class DeadReader:
            started_at = time.time()
            decoded = 0
            error = "screenrecord refusé"
            running = False

            def start(self):
                return True

            def latest(self):
                return None

            def stop(self):
                pass

        with mock.patch("orbit.android.stream_available", return_value=(True, "test")), \
                mock.patch("orbit.android.stream", side_effect=lambda *a, **k: DeadReader()):
            await self.node.request_screen("android:emulator-5554", control=False, max_width=640)
            await wait_until(lambda: self.node.screen_state["received"] >= 1, label="repli PNG")
            self.assertEqual(self.node.screen_state.get("mode"), "png")
            self.assertEqual(self.node.screen_view()["android_mode"], "png")
            await self.node.stop_screen()

    async def test_unauthorized_device_is_refused(self):
        with self.assertRaises(ValueError) as caught:
            await self.node.request_screen("android:R58M12345", control=True)
        self.assertIn("autorisé", str(caught.exception))


class AndroidWirelessTest(NodeCase):
    """Sans fil : découverte mDNS, appairage par code, reconnexion, oubli."""

    async def test_state_exposes_wireless_discovery(self):
        view = self.node.android_view()
        self.assertTrue(view["ready"])
        self.assertEqual(len(view["pairing"]), 1)
        self.assertEqual(view["pairing"][0]["address"], PAIR_ADDRESS)
        self.assertEqual(view["connect"][0]["address"], WIRELESS_SERIAL)
        self.assertEqual(view["wireless"], [])
        self.assertEqual(view["known"], [])
        self.assertIn("android", self.node.state())
        self.assertEqual(self.node.state()["android"]["pairing"][0]["address"], PAIR_ADDRESS)
        self.assertIn("stream", self.node.state()["android"])
        self.assertIn("android_stream_ready", self.node.screen_view())

    async def test_pair_then_screen_and_control(self):
        result = await self.node.android_pair(PAIR_ADDRESS, PAIR_CODE)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["serial"], WIRELESS_SERIAL)
        self.assertEqual(result["name"], "Pixel 8")
        self.assertEqual([item["address"] for item in result["android"]["known"]], [WIRELESS_SERIAL])

        peers = {p["id"]: p for p in self.node.peers()}
        peer = peers["android:" + WIRELESS_SERIAL]
        self.assertEqual(peer["status"], "connected")
        self.assertTrue(peer["wireless"])
        self.assertEqual(peer["name"], "Pixel 8")

        answer = await self.node.request_screen("android:" + WIRELESS_SERIAL, control=True)
        self.assertTrue(answer["ok"], answer)
        await wait_until(lambda: self.node.screen_state["received"] >= 1, label="trame sans fil")
        await self.node.send_control("click", {"x": 0.5, "y": 0.5})
        await wait_until(
            lambda: any("input tap 540 1200" in c for c in self.commands()),
            label="appui envoyé",
        )
        await self.node.stop_screen()

    async def test_bad_code_is_refused(self):
        with self.assertRaises(ValueError) as caught:
            await self.node.android_pair(PAIR_ADDRESS, "000000")
        self.assertIn("Failed", str(caught.exception))
        self.assertEqual(self.node.android_known(), [])

    async def test_disconnect_keeps_the_phone_and_reconnects(self):
        await self.node.android_pair(PAIR_ADDRESS, PAIR_CODE)
        await self.node.android_disconnect("android:" + WIRELESS_SERIAL)
        peers = {p["id"]: p for p in self.node.peers()}
        self.assertEqual(peers["android:" + WIRELESS_SERIAL]["status"], "offline")
        self.assertEqual([item["address"] for item in self.node.android_known()], [WIRELESS_SERIAL])

        # un appui sur « Connecter » refait la liaison, et le pair repasse en ligne
        await self.node.android_connect(WIRELESS_SERIAL)
        self.node._android_cache = (0.0, [])
        peers = {p["id"]: p for p in self.node.peers()}
        self.assertEqual(peers["android:" + WIRELESS_SERIAL]["status"], "connected")

    async def test_forget_removes_the_phone(self):
        await self.node.android_pair(PAIR_ADDRESS, PAIR_CODE)
        await self.node.android_forget("android:" + WIRELESS_SERIAL)
        self.assertEqual(self.node.android_known(), [])
        peers = self.node.peers()
        self.assertFalse(any(p["serial"] == WIRELESS_SERIAL for p in peers))

    async def test_known_phone_is_remembered_between_runs(self):
        await self.node.android_pair(PAIR_ADDRESS, PAIR_CODE)
        await self.node.stop()

        second = Store(self.folder / "home")
        self.assertEqual([item["address"] for item in second.settings["android_wireless"]], [WIRELESS_SERIAL])

        # le téléphone n'est plus sur le réseau : adb ne le voit plus
        self.state_file.write_text("")
        revived = Node(second, host="127.0.0.1", discovery_targets=[])
        await revived.start()
        try:
            peers = {p["id"]: p for p in revived.peers()}
            self.assertIn("android:" + WIRELESS_SERIAL, peers)
            self.assertEqual(peers["android:" + WIRELESS_SERIAL]["status"], "offline")
        finally:
            await revived.stop()

    async def test_http_actions(self):
        app = self.node  # même objet que celui du serveur HTTP des tests d'intégration

        view = await app.android_discover()
        self.assertEqual(view["pairing"][0]["address"], PAIR_ADDRESS)

        answer = await app.android_pair(PAIR_ADDRESS, PAIR_CODE)
        self.assertTrue(answer["ok"], answer)
        self.assertIn("android", app.state())

        await app.android_disconnect("android:" + WIRELESS_SERIAL)
        with self.assertRaises(ValueError):
            await app.android_connect("192.168.1.99:5555")


class AndroidWebTest(unittest.TestCase):
    def test_web_can_send_taps_and_pair(self):
        root = Path(__file__).resolve().parent.parent / "orbit" / "web"
        html = (root / "index.html").read_text(encoding="utf-8")
        script = (root / "app.js").read_text(encoding="utf-8")
        for marker in ("screen-control", "android-service", "android-code", "btn-android-pair",
                       "btn-android-find", "android-known"):
            self.assertIn(marker, html)
        self.assertIn("control.send", script)
        self.assertIn('mode: "click"', script)
        self.assertIn("android.discover", script)
        self.assertIn("android.pair", script)
        self.assertIn("android.disconnect", script)
