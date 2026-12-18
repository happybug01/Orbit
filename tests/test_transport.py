"""Tests de la découverte LAN et du transport chiffré."""

from __future__ import annotations

import asyncio
import socket
import tempfile
import unittest
from pathlib import Path

from orbit import crypto
from orbit.config import Store
from orbit.discovery import Discovery
from orbit.protocol import SecureChannel, HandshakeError


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class TestDiscovery(unittest.IsolatedAsyncioTestCase):
    async def test_two_nodes_see_each_other(self):
        port_a, port_b = free_port(), free_port()
        seen_a: list[dict] = []
        seen_b: list[dict] = []
        a = Discovery(
            {"id": "aaa", "name": "Mac", "platform": "macos", "public_key": "00"},
            port=50001,
            discovery_port=port_a,
            on_peer=seen_a.append,
            beacon_targets=[("127.0.0.1", port_b)],
        )
        b = Discovery(
            {"id": "bbb", "name": "PC", "platform": "windows", "public_key": "00"},
            port=50002,
            discovery_port=port_b,
            on_peer=seen_b.append,
            beacon_targets=[("127.0.0.1", port_a)],
        )
        await a.start()
        await b.start()
        try:
            a.announce()
            b.announce()
            for _ in range(50):
                if a.peers and b.peers:
                    break
                await asyncio.sleep(0.05)
            self.assertIn("bbb", a.peers)
            self.assertIn("aaa", b.peers)
            self.assertEqual(a.peers["bbb"]["port"], 50002)
            self.assertEqual(a.peers["bbb"]["name"], "PC")
            self.assertEqual(b.peers["aaa"]["platform"], "macos")
            # un appareil ne doit jamais se découvrir lui-même
            self.assertNotIn("aaa", a.peers)
        finally:
            await a.stop()
            await b.stop()

    async def test_expiry(self):
        d = Discovery({"id": "x", "name": "x", "platform": "linux", "public_key": "00"}, 1, free_port())
        d.peers["gone"] = {"id": "gone", "last_seen": 0}
        self.assertIn("gone", d.expire(ttl=1))
        self.assertEqual(d.peers, {})

    async def test_empty_targets_disable_beacons(self):
        info = {"id": "x", "name": "x", "platform": "linux", "public_key": "00"}
        self.assertEqual(Discovery(info, 1, free_port(), beacon_targets=[]).beacon_targets, [])
        self.assertTrue(Discovery(info, 1, free_port()).beacon_targets)


class TestSecureChannel(unittest.IsolatedAsyncioTestCase):
    async def _pair(self, home_a: Path, home_b: Path):
        store_a = Store(home_a)
        store_b = Store(home_b)
        self.store_a, self.store_b = store_a, store_b
        pair = {}

        async def handle(reader, writer):
            channel = SecureChannel(reader, writer, store_b)
            await channel.handshake()
            pair["server"] = channel
            pair["server_msg"] = await channel.recv()
            await channel.send({"t": "pong", "n": 2})
            await asyncio.sleep(0.3)
            await channel.close()

        server = await asyncio.start_server(handle, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        channel = SecureChannel(reader, writer, store_a)
        await channel.handshake()
        await channel.send({"t": "ping", "n": 1})
        reply = await channel.recv()
        server.close()
        await server.wait_closed()
        return channel, pair, reply

    async def test_handshake_keys_and_messages(self):
        with tempfile.TemporaryDirectory() as tmp:
            channel, pair, reply = await self._pair(Path(tmp) / "a", Path(tmp) / "b")
        self.assertEqual(reply, {"t": "pong", "n": 2})
        self.assertEqual(pair["server_msg"], {"t": "ping", "n": 1})
        self.assertEqual(pair["server"].peer_id, self.store_a.device_id)
        self.assertEqual(channel.peer_id, self.store_b.device_id)
        self.assertEqual(channel.sas, pair["server"].sas)
        self.assertFalse(channel.trusted)
        self.assertEqual(len(channel.sas), 6)
        await channel.close()

    async def test_trusted_peer_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            home_a, home_b = Path(tmp) / "a", Path(tmp) / "b"
            store_a, store_b = Store(home_a), Store(home_b)
            store_a.trust(store_b.device_id, "B", store_b.public_key.hex(), "linux")
            store_b.trust(store_a.device_id, "A", store_a.public_key.hex(), "macos")

            async def handle(reader, writer):
                channel = SecureChannel(reader, writer, store_b)
                await channel.handshake()
                await channel.send({"t": "hello-ok"})
                await asyncio.sleep(0.25)
                await channel.close()

            server = await asyncio.start_server(handle, "127.0.0.1", 0)
            port = server.sockets[0].getsockname()[1]
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            channel = SecureChannel(reader, writer, store_a)
            await channel.handshake()
            self.assertTrue(channel.trusted)
            self.assertEqual(await channel.recv(), {"t": "hello-ok"})
            server.close()
            await server.wait_closed()
            await channel.close()

    async def test_rejects_garbage(self):
        async def handle(reader, writer):
            writer.write(b"\x00\x00\x00\x05hello")
            await writer.drain()
            writer.close()

        server = await asyncio.start_server(handle, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        with tempfile.TemporaryDirectory() as tmp:
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            channel = SecureChannel(reader, writer, Store(Path(tmp)))
            with self.assertRaises((HandshakeError, ConnectionError)):
                await channel.handshake(timeout=3)
            await channel.close()
        server.close()
        await server.wait_closed()

    async def test_replay_is_refused(self):
        """Une trame déjà reçue ne doit pas pouvoir être rejouée."""
        with tempfile.TemporaryDirectory() as tmp:
            store_a, store_b = Store(Path(tmp) / "a"), Store(Path(tmp) / "b")
            ready = asyncio.Event()
            result = {}

            async def handle(reader, writer):
                channel = SecureChannel(reader, writer, store_b)
                await channel.handshake()
                ready.set()
                result["first"] = await channel.recv()
                result["second"] = await channel.recv()
                try:
                    result["third"] = await channel.recv()
                except (ConnectionError, asyncio.IncompleteReadError) as exc:
                    result["error"] = exc
                await channel.close()

            server = await asyncio.start_server(handle, "127.0.0.1", 0)
            port = server.sockets[0].getsockname()[1]
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            channel = SecureChannel(reader, writer, store_a)
            await channel.handshake()
            await ready.wait()
            # fabrique une trame valide puis l'envoie deux fois
            await channel.send({"t": "ping"})
            await asyncio.sleep(0.2)
            payload = {"t": "ping", "x": 1}
            import json
            import struct

            nonce = channel._nonce(channel._send_counter)
            channel._send_counter += 1
            body = crypto.chacha20_poly1305_seal(
                channel._send_key, nonce, json.dumps(payload).encode(), b"orbit-frame-v1"
            )
            frame = struct.pack(">I", 12 + len(body)) + nonce + body
            writer.write(frame + frame)
            await writer.drain()
            await asyncio.sleep(0.4)
            self.assertEqual(result["first"], {"t": "ping"})
            self.assertEqual(result["second"], {"t": "ping", "x": 1})
            self.assertIn("error", result, "la trame rejouée doit être refusée")
            self.assertNotIn("third", result)
            server.close()
            await server.wait_closed()
            await channel.close()


if __name__ == "__main__":
    unittest.main()
