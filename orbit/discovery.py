"""Découverte des appareils sur le réseau local (balises UDP)."""

from __future__ import annotations

import asyncio
import json
import socket
import time
from typing import Callable

BEACON_INTERVAL = 3.0
PEER_TTL = 12.0
MAGIC = "orbit/1"


class Discovery:
    """Émet et écoute des balises UDP ; alimente un annuaire d'appareils.

    Aucune dépendance (pas de mDNS/Bonjour) : une trame JSON diffusée sur le
    port de découverte suffit, et fonctionne de la même façon sur macOS,
    Windows, Linux, Android ou iOS.
    """

    def __init__(
        self,
        info: dict,
        port: int,
        discovery_port: int,
        on_peer: Callable[[dict], None] | None = None,
        beacon_targets: list[tuple[str, int]] | None = None,
    ):
        self.info = info
        self.port = port
        self.discovery_port = discovery_port
        self.on_peer = on_peer
        # Une liste vide désactive explicitement les balises (tests isolés) ;
        # seules les valeurs None utilisent la découverte réseau par défaut.
        self.beacon_targets = beacon_targets if beacon_targets is not None else [
            ("255.255.255.255", discovery_port),
            ("127.0.0.1", discovery_port),
        ]
        self.peers: dict[str, dict] = {}
        self._sock: socket.socket | None = None
        self._tasks: list[asyncio.Task] = []
        self._running = False

    # -- lifecycle --------------------------------------------------------
    async def start(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        except OSError:
            pass
        sock.bind(("", self.discovery_port))
        sock.setblocking(False)
        self._sock = sock
        self._running = True
        self._tasks = [
            asyncio.create_task(self._listen_loop()),
            asyncio.create_task(self._beacon_loop()),
        ]

    async def stop(self) -> None:
        self._running = False
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        if self._sock:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    # -- beacon -----------------------------------------------------------
    def _payload(self) -> bytes:
        return json.dumps(
            {
                "magic": MAGIC,
                "t": "beacon",
                "id": self.info["id"],
                "name": self.info["name"],
                "platform": self.info["platform"],
                "port": self.port,
                "public_key": self.info["public_key"],
                "version": self.info.get("version"),
                "ts": time.time(),
            },
            ensure_ascii=False,
        ).encode()

    def announce(self) -> None:
        if not self._sock:
            return
        data = self._payload()
        for host, port in self.beacon_targets:
            try:
                self._sock.sendto(data, (host, port))
            except OSError:
                pass

    async def _beacon_loop(self) -> None:
        while self._running:
            self.announce()
            await asyncio.sleep(BEACON_INTERVAL)

    # -- listening --------------------------------------------------------
    async def _listen_loop(self) -> None:
        loop = asyncio.get_running_loop()
        while self._running and self._sock:
            try:
                data, addr = await loop.sock_recvfrom(self._sock, 4096)
            except asyncio.CancelledError:
                raise
            except (OSError, ValueError):
                await asyncio.sleep(0.2)
                continue
            self._handle(data, addr)

    def _handle(self, data: bytes, addr) -> None:
        try:
            msg = json.loads(data.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return
        if not isinstance(msg, dict) or msg.get("magic") != MAGIC:
            return
        if msg.get("t") != "beacon":
            return
        if msg.get("id") == self.info["id"]:
            return
        host = addr[0]
        now = time.time()
        peer = self.peers.get(msg["id"], {})
        changed = peer.get("host") != host or peer.get("port") != msg.get("port")
        peer.update(
            {
                "id": msg["id"],
                "name": msg.get("name") or "Appareil",
                "platform": msg.get("platform") or "unknown",
                "host": host,
                "port": int(msg.get("port") or 0),
                "public_key": msg.get("public_key"),
                "version": msg.get("version"),
                "first_seen": peer.get("first_seen", now),
                "last_seen": now,
            }
        )
        self.peers[msg["id"]] = peer
        if self.on_peer and (changed or now - peer.get("notified_at", 0) > 5):
            peer["notified_at"] = now
            self.on_peer(dict(peer))

    def expire(self, ttl: float = PEER_TTL) -> list[str]:
        now = time.time()
        gone = [pid for pid, p in self.peers.items() if now - p["last_seen"] > ttl]
        for pid in gone:
            self.peers.pop(pid, None)
        return gone

    def snapshot(self) -> list[dict]:
        return sorted(self.peers.values(), key=lambda p: p.get("name", ""))
