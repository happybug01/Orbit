"""Le nœud Orbit : relie découverte, sessions chiffrées et fonctionnalités.

C'est ici que vivent les équivalents des fonctions « continuité » d'Apple :
presse-papiers universel, AirDrop, Handoff, relais de notifications, clavier
distant et état des batteries.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import mimetypes
import re
import time
import uuid
from collections import deque
from pathlib import Path

from . import android, audio, cast, control, screen, sync, system
from .clipboard import ClipboardWatcher
from .config import VERSION, Store
from .discovery import Discovery
from .protocol import HandshakeError, SecureChannel

log = logging.getLogger("orbit.node")

CHUNK = 192 * 1024
PING_INTERVAL = 20.0
IDLE_TIMEOUT = 90.0
RECONNECT_DELAY = 5.0
PAIRING_TIMEOUT = 180.0


def safe_filename(name: str | None, fallback: str = "fichier") -> str:
    name = (name or "").replace("\\", "/").split("/")[-1].strip()
    name = re.sub(r"[\x00-\x1f<>:\"|?*]", "_", name)
    name = name.lstrip(".") or fallback
    return name[:180]


def unique_path(directory: Path, name: str) -> Path:
    candidate = directory / name
    if not candidate.exists():
        return candidate
    stem, suffix = candidate.stem, candidate.suffix
    for index in range(1, 1000):
        candidate = directory / f"{stem} ({index}){suffix}"
        if not candidate.exists():
            return candidate
    return directory / f"{uuid.uuid4().hex[:8]}-{name}"


class Node:
    def __init__(self, store: Store, host: str = "0.0.0.0", discovery_targets=None):
        self.store = store
        self.host = host
        self.discovery_targets = discovery_targets
        self.device_id = store.device_id
        self.started_at = time.time()
        self.sessions: dict[str, SecureChannel] = {}
        self.pending: dict[str, SecureChannel] = {}
        self._pair_tasks: dict[str, asyncio.Task] = {}
        self.seen: dict[str, dict] = {}
        self.transfers: dict[str, dict] = {}
        self.activities: deque = deque(maxlen=80)
        self.events: list[asyncio.Queue] = []
        self.discovery: Discovery | None = None
        self._server: asyncio.Server | None = None
        self._tasks: list[asyncio.Task] = []
        self._dialing: set[str] = set()
        self._last_dial: dict[str, float] = {}
        self._running = False
        self._incoming_files: dict[str, dict] = {}
        self.clipboard = ClipboardWatcher(
            self._on_local_clipboard,
            interval_ms=int(store.settings.get("clipboard_poll_ms", 800)),
        )
        self.receive_dir = Path(store.settings.get("receive_dir"))
        # Partage d'écran : état de la session (hôte ou spectateur) et dernière trame.
        self.screen_state: dict = {
            "role": "",          # "host" (on partage) ou "viewer" (on regarde)
            "peer_id": "",
            "peer_name": "",
            "active": False,
            "control": False,     # contrôle à distance autorisé pour cette session
            "audio": False,       # son de l'appareil partagé
            "audio_chunks": 0,
            "audio_error": "",
            "width": 0,
            "height": 0,
            "scale": 1.0,
            "sent": 0,
            "received": 0,
            "fps": 0.0,
            "last_frame_at": 0.0,
            "error": "",
            "pending": None,      # demande entrante, côté hôte
        }
        self._screen_frame: bytes | None = None
        self._screen_task: asyncio.Task | None = None
        self._screen_channel = None
        self._capturer: screen.Capturer | None = None
        self._audio_task: asyncio.Task | None = None
        self._recorder: audio.Recorder | None = None
        self._player: audio.Player | None = None
        self._android_serial: str | None = None
        self._android_task: asyncio.Task | None = None
        self._android_down: tuple[float, float, float] | None = None
        self._android_reader = None
        self._cast_stream = None
        self._cast_player = None
        self._cast_info: dict = {}
        self._cast_audio_bytes = bytearray()
        self._cast_audio_at = 0.0
        self._android_cache: tuple[float, list[dict]] = (0.0, [])
        self._android_mdns_cache: tuple[float, list[dict]] = (0.0, [])
        self._android_probe_at = 0.0
        self._control_last = 0.0
        self._frame_times: deque = deque(maxlen=12)
        # Synchronisation son / image : horloge de l'hôte vue d'ici, morceaux
        # de son gardés pour le navigateur, et statistiques.
        self._video_clock = sync.Clock()
        self._screen_meta: dict = {"seq": 0, "at": 0.0}
        self._audio_history: deque = deque(maxlen=64)
        self._sync_stats: dict = {"dropped": 0, "delayed": 0, "delay_ms": 0.0}
        self.receive_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------
    # Cycle de vie
    # ------------------------------------------------------------------
    async def start(self) -> None:
        self._running = True
        self._server = await asyncio.start_server(
            self._handle_client, self.host, self.store.port, reuse_address=True
        )
        self.discovery = Discovery(
            self.store.peer_info(),
            self.store.port,
            self.store.discovery_port,
            on_peer=self._on_peer_seen,
            beacon_targets=self.discovery_targets,
        )
        await self.discovery.start()
        await self.clipboard.start()
        self._tasks = [
            asyncio.create_task(self._maintenance_loop()),
        ]
        self.log_activity("system", "Orbit démarré sur le port %d" % self.store.port)
        log.info("nœud prêt — %s (%s)", self.store.name, self.device_id[:8])

    async def stop(self) -> None:
        self._running = False
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        for channel in list(self.sessions.values()) + list(self.pending.values()):
            await channel.close()
        self.sessions.clear()
        self.pending.clear()
        if self.discovery:
            await self.discovery.stop()
        if self._server:
            self._server.close()
            try:
                await self._server.wait_closed()
            except Exception:
                pass
        await self.clipboard.stop()

    # ------------------------------------------------------------------
    # Événements (interface web / SSE)
    # ------------------------------------------------------------------
    def subscribe(self) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=256)
        self.events.append(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        if queue in self.events:
            self.events.remove(queue)

    def emit(self, event: dict) -> None:
        for queue in list(self.events):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                pass

    def log_activity(self, kind: str, text: str, peer: dict | None = None) -> None:
        item = {
            "kind": kind,
            "text": text,
            "peer": (peer or {}).get("name"),
            "ts": time.time(),
        }
        self.activities.appendleft(item)
        self.emit({"type": "activity", "item": item})

    # ------------------------------------------------------------------
    # Vues
    # ------------------------------------------------------------------
    def peer_view(self, peer_id: str) -> dict:
        if android.serial_of(peer_id):
            for peer in self.android_peers():
                if peer["id"] == peer_id:
                    return peer
            return {"id": peer_id, "name": "Android", "platform": "android", "status": "offline",
                    "trusted": False, "transport": "adb", "port": 0, "host": ""}
        seen = self.seen.get(peer_id, {})
        trusted = self.store.trusted.get(peer_id, {})
        channel = self.sessions.get(peer_id)
        pending = self.pending.get(peer_id)
        status = "offline"
        if channel:
            status = "connected"
        elif pending:
            status = "pairing"
        elif peer_id in self._dialing:
            status = "connecting"
        elif seen.get("host"):
            status = "available" if self.store.is_trusted(peer_id) else "unpaired"
        return {
            "id": peer_id,
            "name": seen.get("name") or trusted.get("name") or "Appareil",
            "platform": seen.get("platform") or trusted.get("platform") or "unknown",
            "host": seen.get("host"),
            "port": seen.get("port") or trusted.get("port"),
            "status": status,
            "trusted": self.store.is_trusted(peer_id),
            "connected": channel is not None,
            "version": seen.get("version"),
            "battery": seen.get("battery"),
            "hostname": seen.get("hostname"),
            "last_seen": seen.get("last_seen"),
            "transfer_count": sum(
                1 for t in self.transfers.values() if t["peer_id"] == peer_id and t["status"] == "done"
            ),
        }

    def all_peer_ids(self) -> list[str]:
        ids = set(self.seen) | set(self.store.trusted) | set(self.sessions) | set(self.pending)
        ids.discard(self.device_id)
        return list(ids)

    def android_peers(self) -> list[dict]:
        """Appareils Android : ceux d'adb, plus les appareils sans fil connus.

        Un téléphone déjà appairé mais absent du réseau reste dans la liste, en
        « hors ligne » : Orbit tente de le reconnecter tout seul, et un clic
        suffit pour réessayer.
        """
        now = time.time()
        if now - self._android_cache[0] > 8:
            devices = android.devices() if android.available()[0] else []
            self._android_cache = (now, devices)
        devices = self._android_cache[1]
        known = {item["address"]: item for item in self.android_known()}
        found = []
        seen_serials = set()
        for device in devices:
            serial = device["serial"]
            seen_serials.add(serial)
            name = device.get("model") or known.get(serial, {}).get("name") or serial
            found.append(self._android_peer(serial, name, device["state"], now))
        for address, item in known.items():
            if address in seen_serials:
                continue
            found.append(self._android_peer(address, item.get("name") or address, "offline", now))
        return found

    def _android_peer(self, serial: str, name: str, state: str, now: float) -> dict:
        status = {"device": "connected", "offline": "offline"}.get(state, "unpaired")
        return {
            "id": android.peer_id(serial),
            "name": name,
            "platform": "android",
            "host": android.address_of(serial).rpartition(":")[0] if android.is_wireless(serial) else "",
            "port": int(android.address_of(serial).rpartition(":")[2] or 0) if android.is_wireless(serial) else 0,
            "battery": None,
            "status": status,
            "trusted": True,
            "transport": "adb",
            "serial": serial,
            "wireless": android.is_wireless(serial),
            "os_label": "Android",
            "last_seen": now,
        }

    # -- Android sans fil ----------------------------------------------
    def android_known(self) -> list[dict]:
        """Téléphones appairés sans fil, retenus d'une session à l'autre."""
        items = self.store.settings.get("android_wireless") or []
        return [dict(item) for item in items if isinstance(item, dict) and item.get("address")]

    def _remember_android(self, address: str, name: str = "") -> None:
        address = (address or "").strip()
        if not address:
            return
        items = [item for item in self.android_known() if item.get("address") != address]
        items.append({"address": address, "name": name or address, "added": time.time()})
        self.store.update_settings({"android_wireless": items[-12:]})
        self._android_cache = (0.0, [])

    def _forget_android(self, address: str) -> None:
        items = [item for item in self.android_known() if item.get("address") != address]
        self.store.update_settings({"android_wireless": items})
        self._android_cache = (0.0, [])

    def _android_mdns(self) -> list[dict]:
        now = time.time()
        if now - self._android_mdns_cache[0] > 6:
            services = android.mdns_services() if android.available()[0] else []
            self._android_mdns_cache = (now, services)
        return self._android_mdns_cache[1]

    def android_view(self) -> dict:
        """Ce que l'interface montre de l'Android : appareils, connus, découverte."""
        ok, reason = android.available()
        view = {
            "ready": ok,
            "reason": reason,
            "devices": [],
            "known": self.android_known(),
            "pairing": [],
            "connect": [],
            "wireless": [],
            "mdns": "",
            "stream": False,
            "stream_reason": "",
        }
        if not ok:
            return view
        view["stream"], view["stream_reason"] = android.stream_available()
        devices = self.android_peers()
        view["devices"] = devices
        view["wireless"] = [d["serial"] for d in devices
                            if d.get("wireless") and d["status"] == "connected"]
        services = self._android_mdns()
        view["pairing"] = [s for s in services if s["kind"] == "pairing"]
        view["connect"] = [s for s in services if s["kind"] == "connect"]
        return view

    async def android_discover(self) -> dict:
        """Relance la découverte mDNS (le bouton « Chercher un téléphone »)."""
        ok, reason = android.available()
        if not ok:
            raise ValueError(reason)
        self._android_mdns_cache = (0.0, [])
        self._android_cache = (0.0, [])
        services, _devices, mdns = await asyncio.gather(
            asyncio.to_thread(android.mdns_services),
            asyncio.to_thread(android.devices),
            asyncio.to_thread(android.mdns_reason),
        )
        self._android_mdns_cache = (time.time(), services)
        self._android_cache = (time.time(), _devices)
        self.emit({"type": "android", "android": self.android_view()})
        view = self.android_view()
        view["mdns"] = mdns
        return view

    async def android_pair(self, address: str, code: str, name: str = "") -> dict:
        """Appaire sans fil (code à 6 chiffres) puis se connecte."""
        ok, reason = android.available()
        if not ok:
            raise ValueError(reason)
        address = (address or "").strip()
        if ":" not in address:
            raise ValueError("adresse host:port du téléphone manquante (débogage sans fil)")
        paired, message = await asyncio.to_thread(android.pair, address, code)
        if not paired:
            raise ValueError(message or "appairage refusé")
        host = address.rpartition(":")[0]
        serial = ""
        model = ""
        for _ in range(14):
            devices = await asyncio.to_thread(android.devices)
            for device in devices:
                candidate = device["serial"]
                if not android.is_wireless(candidate):
                    continue
                if android.address_of(candidate).rpartition(":")[0] != host:
                    continue
                serial, model = candidate, device.get("model") or ""
                break
            if serial:
                break
            await asyncio.sleep(0.4)
        if not serial:
            services = await asyncio.to_thread(android.mdns_services)
            for service in services:
                if service["kind"] != "connect" or service["host"] != host:
                    continue
                ok2, _msg = await asyncio.to_thread(android.connect, service["address"])
                if ok2:
                    serial = service["address"]
                    break
                await asyncio.sleep(0.4)
        if not serial:
            serial = address
        display = name or model or host
        self._remember_android(serial, display)
        self._android_cache = (0.0, [])
        self._android_mdns_cache = (0.0, [])
        self.log_activity("screen", f"Android appairé sans fil : {display} ({serial})")
        self.emit({"type": "android", "android": self.android_view()})
        return {"ok": True, "serial": serial, "name": display, "message": message,
                "android": self.android_view()}

    async def android_connect(self, address: str, name: str = "") -> dict:
        """Reconnecte un téléphone déjà appairé (le Wi-Fi a pu changer de port)."""
        ok, reason = android.available()
        if not ok:
            raise ValueError(reason)
        address = (address or "").strip()
        if not address:
            raise ValueError("adresse manquante")
        ok2, message = await asyncio.to_thread(android.connect, address)
        if not ok2:
            raise ValueError(message)
        host = address.rpartition(":")[0] if ":" in address else address
        serial = address if ":" in address else f"{address}:{android.LEGACY_PORT}"
        model = ""
        devices = await asyncio.to_thread(android.devices)
        for device in devices:
            candidate = device["serial"]
            if android.is_wireless(candidate) and android.address_of(candidate).rpartition(":")[0] == host:
                serial, model = candidate, device.get("model") or ""
                break
        display = name or model or serial
        self._remember_android(serial, display)
        self._android_cache = (0.0, [])
        self.emit({"type": "android", "android": self.android_view()})
        return {"ok": True, "serial": serial, "name": display, "message": message,
                "android": self.android_view()}

    async def android_disconnect(self, serial: str) -> dict:
        """Coupe la liaison sans fil (l'appairage est gardé pour plus tard)."""
        serial = android.serial_of(serial or "") or (serial or "")
        if not serial:
            raise ValueError("appareil manquant")
        if self._android_serial == serial:
            self._stop_android()
            self._reset_screen("")
        ok, message = await asyncio.to_thread(android.disconnect, serial)
        if not ok:
            raise ValueError(message)
        self._android_cache = (0.0, [])
        self.log_activity("screen", f"Android déconnecté : {serial}")
        self.emit({"type": "android", "android": self.android_view()})
        return {"ok": True, "message": message, "android": self.android_view()}

    async def android_forget(self, address: str) -> dict:
        """Oublie un téléphone sans fil (il faudra le réappairer)."""
        serial = android.serial_of(address or "") or (address or "")
        if not serial:
            raise ValueError("appareil manquant")
        if self._android_serial == serial:
            self._stop_android()
            self._reset_screen("")
        if android.is_wireless(serial):
            try:
                await asyncio.to_thread(android.disconnect, serial)
            except (ValueError, OSError):
                pass
        self._forget_android(serial)
        self._android_cache = (0.0, [])
        self.emit({"type": "android", "android": self.android_view()})
        return {"ok": True, "android": self.android_view()}

    async def _android_reconnect(self, addresses: list[str]) -> None:
        """Tente de reconnecter les appareils sans fil connus, en silence."""
        results = await asyncio.to_thread(android.reconnect, addresses)
        self._android_cache = (0.0, [])
        for result in results:
            if not result["ok"]:
                continue
            self.log_activity("screen", f"Android reconnecté sans fil : {result['address']}")
            self.emit({"type": "android", "android": self.android_view()})

    def peers(self) -> list[dict]:
        return sorted(
            [self.peer_view(pid) for pid in self.all_peer_ids()] + self.android_peers(),
            key=lambda p: (p["status"] != "connected", p["name"].lower()),
        )

    def transfers_view(self) -> list[dict]:
        return sorted(self.transfers.values(), key=lambda t: -t["started_at"])[:40]

    def state(self) -> dict:
        return {
            "device": {
                **self.store.peer_info(),
                "fingerprint": self.store.fingerprint,
                "address": system.primary_ip(),
                "os": system.os_name(),
                "status": system.status(),
                "receive_dir": str(self.receive_dir),
            },
            "peers": self.peers(),
            "transfers": self.transfers_view(),
            "activities": list(self.activities),
            "settings": self.store.settings,
            "capabilities": system.capability_report(),
            "version": VERSION,
            "uptime": time.time() - self.started_at,
            "clipboard_available": self.clipboard.available,
            "screen": self.screen_view(),
            "android": self.android_view(),
        }

    # ------------------------------------------------------------------
    # Découverte et connexion
    # ------------------------------------------------------------------
    def _on_peer_seen(self, info: dict) -> None:
        pid = info["id"]
        entry = self.seen.setdefault(pid, {})
        entry.update(info)
        self.emit({"type": "peers", "peers": self.peers()})
        if (
            self.store.is_trusted(pid)
            and pid not in self.sessions
            and pid not in self._dialing
            and self.device_id < pid
        ):
            asyncio.create_task(self.connect(info["host"], info["port"], expect_id=pid))

    def _can_dial(self, peer_id: str) -> bool:
        if self.device_id > peer_id:
            return False
        return time.time() - self._last_dial.get(peer_id, 0) > RECONNECT_DELAY

    async def connect(self, host: str, port: int, expect_id: str | None = None) -> dict:
        key = expect_id or f"{host}:{port}"
        if key in self._dialing:
            return {"ok": False, "error": "connexion en cours"}
        self._dialing.add(key)
        self._last_dial[key] = time.time()
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(host, int(port)), timeout=6
            )
        except (OSError, asyncio.TimeoutError) as exc:
            self._dialing.discard(key)
            return {"ok": False, "error": f"impossible de joindre {host}:{port} ({exc.__class__.__name__})"}
        channel = SecureChannel(reader, writer, self.store)
        try:
            peer = await channel.handshake()
        except (HandshakeError, ConnectionError, OSError) as exc:
            await channel.close()
            self._dialing.discard(key)
            return {"ok": False, "error": f"poignée de main refusée : {exc}"}
        self._dialing.discard(key)
        if expect_id and peer["id"] != expect_id:
            await channel.close()
            return {"ok": False, "error": "appareil inattendu"}
        self.seen.setdefault(peer["id"], {}).update(peer)
        await self._register(channel)
        return {"ok": True, "peer": self.peer_view(peer["id"])}

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        channel = SecureChannel(reader, writer, self.store)
        try:
            peer = await channel.handshake()
        except (HandshakeError, ConnectionError, OSError) as exc:
            log.debug("connexion entrante refusée: %s", exc)
            await channel.close()
            return
        self.seen.setdefault(peer["id"], {}).update(peer)
        await self._register(channel)

    async def _register(self, channel: SecureChannel) -> None:
        pid = channel.peer_id
        existing = self.sessions.get(pid)
        if existing is not None and existing is not channel:
            self.sessions.pop(pid, None)
            await existing.close()
        if not channel.trusted:
            self.pending[pid] = channel
            self.log_activity("pairing", f"Demande d'appairage de {channel.peer['name']}", channel.peer)
            self.emit(
                {
                    "type": "pairing",
                    "peer": self.peer_view(pid),
                    "sas": channel.sas,
                    "expires_in": PAIRING_TIMEOUT,
                }
            )
            self.emit({"type": "peers", "peers": self.peers()})
            task = asyncio.create_task(self._pairing_loop(channel))
            self._pair_tasks[pid] = task
            self._tasks.append(task)
            return
        self.sessions[pid] = channel
        await self._after_trust(channel)

    async def _after_trust(self, channel: SecureChannel) -> None:
        pid = channel.peer_id
        self.sessions[pid] = channel
        self.pending.pop(pid, None)
        self.store.trust(
            pid,
            channel.peer["name"],
            channel.peer["public_key"],
            channel.peer.get("platform", "unknown"),
        )
        self._tasks.append(asyncio.create_task(self._read_loop(channel)))
        self.emit({"type": "peers", "peers": self.peers()})
        self.emit({"type": "pairing-end", "peer": self.peer_view(pid)})
        try:
            await channel.send({"t": "ready", "device": self.store.peer_info(), "version": VERSION})
            await channel.send(self._status_message())
        except (ConnectionError, OSError):
            pass
        self.log_activity("connect", f"Connexion établie avec {channel.peer['name']}", channel.peer)

    def _status_message(self) -> dict:
        status = system.status()
        return {
            "t": "status",
            "battery": status.get("battery"),
            "hostname": status.get("hostname"),
            "os": status.get("os"),
            "ip": status.get("ip"),
        }

    async def _pairing_loop(self, channel: SecureChannel) -> None:
        pid = channel.peer_id
        deadline = time.time() + PAIRING_TIMEOUT
        try:
            while time.time() < deadline:
                msg = await channel.recv(timeout=max(1.0, deadline - time.time()))
                if msg.get("t") == "pair-accepted":
                    channel.trusted = True
                    self.pending.pop(pid, None)
                    self.store.trust(
                        pid,
                        channel.peer["name"],
                        channel.peer["public_key"],
                        channel.peer.get("platform", "unknown"),
                    )
                    await self._after_trust(channel)
                    return
                if msg.get("t") == "pair-rejected":
                    self.log_activity("pairing", f"Appairage refusé par {channel.peer['name']}")
                    break
        except (asyncio.TimeoutError, ConnectionError, OSError):
            pass
        finally:
            self._pair_tasks.pop(pid, None)
            owned = self.pending.pop(pid, None) is channel
            if owned and not channel.trusted and pid not in self.sessions:
                await channel.close()
            self.emit({"type": "peers", "peers": self.peers()})
            self.emit({"type": "pairing-end", "peer": None})

    async def _stop_pairing_task(self, peer_id: str) -> None:
        """Libère la boucle d'appairage : un seul lecteur par canal à la fois."""
        task = self._pair_tasks.pop(peer_id, None)
        if task is None or task.done():
            return
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass

    async def confirm_pairing(self, peer_id: str, accept: bool) -> dict:
        channel = self.pending.get(peer_id)
        if channel is None:
            return {"ok": False, "error": "aucune demande d'appairage"}
        if not accept:
            try:
                await channel.send({"t": "pair-rejected"})
            except (ConnectionError, OSError):
                pass
            self.pending.pop(peer_id, None)
            await self._stop_pairing_task(peer_id)
            await channel.close()
            self.emit({"type": "peers", "peers": self.peers()})
            self.emit({"type": "pairing-end", "peer": None})
            self.log_activity("pairing", "Appairage refusé")
            return {"ok": True}
        self.pending.pop(peer_id, None)
        await self._stop_pairing_task(peer_id)
        try:
            await channel.send({"t": "pair-accepted"})
        except (ConnectionError, OSError) as exc:
            await channel.close()
            self.emit({"type": "peers", "peers": self.peers()})
            return {"ok": False, "error": str(exc)}
        channel.trusted = True
        await self._after_trust(channel)
        return {"ok": True}

    async def forget_peer(self, peer_id: str) -> dict:
        self.store.forget(peer_id)
        channel = self.sessions.pop(peer_id, None)
        if channel:
            await channel.close()
        self.emit({"type": "peers", "peers": self.peers()})
        self.log_activity("pairing", "Appareil oublié")
        return {"ok": True}

    async def _probe_android(self, now: float) -> None:
        """Réessaie de reconnecter les téléphones sans fil appairés, sans bruit."""
        if now - self._android_probe_at < 30:
            return
        known = self.android_known()
        if not known or not android.available()[0]:
            return
        self._android_probe_at = now
        connected = {d["serial"] for d in self._android_cache[1] if d["state"] == "device"}
        missing = [item["address"] for item in known if item["address"] not in connected]
        if missing:
            await self._android_reconnect(missing)

    async def _maintenance_loop(self) -> None:
        while self._running:
            await asyncio.sleep(10)
            try:
                if self.discovery:
                    self.discovery.expire()
                now = time.time()
                for channel in list(self.sessions.values()):
                    peer = self.seen.setdefault(channel.peer_id, {})
                    if now - peer.get("last_msg", peer.get("last_seen", now)) > 15:
                        try:
                            await channel.send({"t": "ping", "ts": now})
                        except (ConnectionError, OSError):
                            pass
                for pid in list(self.seen):
                    peer = self.seen[pid]
                    if (
                        self.store.is_trusted(pid)
                        and pid not in self.sessions
                        and peer.get("host")
                        and self._can_dial(pid)
                    ):
                        await self.connect(peer["host"], peer["port"], expect_id=pid)
                await self._probe_android(now)
                self.emit({"type": "peers", "peers": self.peers()})
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # pragma: no cover - défensif
                log.debug("maintenance: %s", exc)

    # ------------------------------------------------------------------
    # Boucle de lecture
    # ------------------------------------------------------------------
    async def _read_loop(self, channel: SecureChannel) -> None:
        pid = channel.peer_id
        try:
            while True:
                msg = await asyncio.wait_for(channel.recv(), timeout=IDLE_TIMEOUT)
                self.seen.setdefault(pid, {})["last_msg"] = time.time()
                await self._dispatch(channel, msg)
        except asyncio.CancelledError:
            raise
        except (asyncio.TimeoutError, ConnectionError, OSError, ValueError) as exc:
            log.debug("session %s terminée: %s", pid[:8], exc)
        finally:
            if self.sessions.get(pid) is channel:
                self.sessions.pop(pid, None)
                self.emit({"type": "peers", "peers": self.peers()})
                self.log_activity("disconnect", f"{channel.peer['name']} s'est déconnecté", channel.peer)
            await channel.close()
            for transfer in self.transfers.values():
                if transfer["peer_id"] == pid and transfer["status"] in {"sending", "receiving"}:
                    transfer["status"] = "error"
                    self._emit_transfer(transfer, force=True)

    async def _dispatch(self, channel: SecureChannel, msg: dict) -> None:
        kind = msg.get("t")
        peer = channel.peer or {}
        pid = channel.peer_id
        if kind == "ping":
            await channel.send({"t": "pong", "ts": msg.get("ts")})
        elif kind in {"pong", "ready"}:
            if kind == "ready":
                self.seen.setdefault(pid, {}).update(msg.get("device") or {})
                self.emit({"type": "peers", "peers": self.peers()})
        elif kind == "status":
            entry = self.seen.setdefault(pid, {})
            entry["battery"] = msg.get("battery")
            entry["hostname"] = msg.get("hostname")
            entry["os_label"] = msg.get("os")
            self.emit({"type": "peers", "peers": self.peers()})
        elif kind == "clipboard":
            await self._on_remote_clipboard(channel, msg)
        elif kind == "file-start":
            await self._on_file_start(channel, msg)
        elif kind == "file-chunk":
            await self._on_file_chunk(channel, msg)
        elif kind == "file-end":
            await self._on_file_end(channel, msg)
        elif kind == "file-abort":
            await self._on_file_abort(msg)
        elif kind == "notify":
            title = str(msg.get("title") or peer.get("name") or "Orbit")[:80]
            body = str(msg.get("body") or "")[:400]
            if self.store.settings.get("notifications", True):
                await asyncio.to_thread(system.notify, f"{peer.get('name', 'Orbit')} · {title}", body)
            self.log_activity("notification", f"{title} — {body}" if body else title, peer)
            self.emit(
                {
                    "type": "notification",
                    "peer": self.peer_view(pid),
                    "title": title,
                    "body": body,
                    "ts": time.time(),
                }
            )
        elif kind == "handoff":
            url = str(msg.get("url") or "")
            if url:
                await asyncio.to_thread(system.open_url, url)
                self.log_activity("handoff", f"Lien ouvert depuis {peer.get('name')} : {url}", peer)
                self.emit({"type": "handoff", "url": url, "peer": self.peer_view(pid)})
        elif kind == "input":
            await self._on_remote_input(channel, msg)
        elif kind == "screen":
            await self._on_screen_message(channel, msg)
        elif kind == "control":
            await self._on_control_message(channel, msg)
        elif kind == "audio":
            await self._on_audio_message(channel, msg)
        elif kind == "clipboard-request":
            text = await asyncio.to_thread(system.clipboard_get_text)
            if text:
                await channel.send({"t": "clipboard", "kind": "text", "text": text, "ts": time.time()})

    # ------------------------------------------------------------------
    # Presse-papiers
    # ------------------------------------------------------------------
    async def _on_local_clipboard(self, text: str) -> None:
        if not self.store.settings.get("clipboard_sync", True):
            return
        targets = [ch for ch in self.sessions.values() if ch.trusted]
        if not targets:
            return
        message = {"t": "clipboard", "kind": "text", "text": text, "ts": time.time()}
        for channel in targets:
            try:
                await channel.send(message)
            except (ConnectionError, OSError):
                continue
        preview = text.strip().replace("\n", " ")[:70]
        self.log_activity("clipboard", f"Copié : {preview}")
        self.emit({"type": "clipboard", "direction": "out", "preview": preview, "length": len(text)})

    async def _on_remote_clipboard(self, channel: SecureChannel, msg: dict) -> None:
        if msg.get("kind") != "text":
            return
        text = str(msg.get("text") or "")
        if not text:
            return
        if self.store.settings.get("clipboard_sync", True):
            await self.clipboard.apply(text)
        preview = text.strip().replace("\n", " ")[:70]
        self.log_activity("clipboard", f"Reçu de {channel.peer['name']} : {preview}", channel.peer)
        self.emit(
            {
                "type": "clipboard",
                "direction": "in",
                "preview": preview,
                "length": len(text),
                "peer": self.peer_view(channel.peer_id),
                "ts": time.time(),
            }
        )

    async def push_clipboard(self, text: str) -> dict:
        """Envoie un texte à tous les appareils appairés connectés."""
        text = text or ""
        if not text.strip():
            return {"ok": False, "error": "texte vide"}
        sent = 0
        message = {"t": "clipboard", "kind": "text", "text": text, "ts": time.time()}
        for channel in self.sessions.values():
            if not channel.trusted:
                continue
            try:
                await channel.send(message)
                sent += 1
            except (ConnectionError, OSError):
                continue
        self.clipboard.note(text)
        preview = text.strip().replace("\n", " ")[:70]
        self.log_activity("clipboard", f"Envoyé : {preview}")
        self.emit({"type": "clipboard", "direction": "out", "preview": preview, "length": len(text)})
        return {"ok": True, "sent": sent}

    async def apply_clipboard_local(self, text: str) -> dict:
        ok = await self.clipboard.apply(text)
        return {"ok": ok}

    # ------------------------------------------------------------------
    # Fichiers
    # ------------------------------------------------------------------
    def _emit_transfer(self, transfer: dict, force: bool = False) -> None:
        now = time.time()
        if not force and now - transfer.get("emitted_at", 0) < 0.15:
            return
        transfer["emitted_at"] = now
        self.emit({"type": "transfer", "transfer": dict(transfer)})

    async def send_file(self, peer_id: str, path: str | Path | None = None, data: bytes | None = None,
                        name: str | None = None) -> dict:
        channel = self.sessions.get(peer_id)
        if channel is None or not channel.trusted:
            return {"ok": False, "error": "appareil non connecté"}
        if path is not None:
            source = Path(path)
            if not source.is_file():
                return {"ok": False, "error": "fichier introuvable"}
            size = source.stat().st_size
            name = name or source.name
        elif data is not None:
            size = len(data)
            name = name or "fichier"
        else:
            return {"ok": False, "error": "aucune source"}

        name = safe_filename(name)
        transfer_id = uuid.uuid4().hex[:12]
        mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
        transfer = {
            "id": transfer_id,
            "peer_id": peer_id,
            "peer_name": channel.peer["name"],
            "name": name,
            "size": size,
            "transferred": 0,
            "direction": "out",
            "status": "sending",
            "started_at": time.time(),
            "mime": mime,
            "path": str(path) if path is not None else None,
        }
        self.transfers[transfer_id] = transfer
        self._emit_transfer(transfer, force=True)

        hasher = hashlib.sha256()
        try:
            await channel.send(
                {"t": "file-start", "id": transfer_id, "name": name, "size": size, "mime": mime}
            )
            if path is not None:
                handle = await asyncio.to_thread(open, path, "rb")
                try:
                    while True:
                        chunk = await asyncio.to_thread(handle.read, CHUNK)
                        if not chunk:
                            break
                        hasher.update(chunk)
                        await channel.send(
                            {
                                "t": "file-chunk",
                                "id": transfer_id,
                                "data": base64.b64encode(chunk).decode("ascii"),
                            }
                        )
                        transfer["transferred"] += len(chunk)
                        self._emit_transfer(transfer)
                        await asyncio.sleep(0)
                finally:
                    await asyncio.to_thread(handle.close)
            else:
                for offset in range(0, len(data or b""), CHUNK):
                    chunk = (data or b"")[offset : offset + CHUNK]
                    hasher.update(chunk)
                    await channel.send(
                        {
                            "t": "file-chunk",
                            "id": transfer_id,
                            "data": base64.b64encode(chunk).decode("ascii"),
                        }
                    )
                    transfer["transferred"] += len(chunk)
                    self._emit_transfer(transfer)
            await channel.send({"t": "file-end", "id": transfer_id, "sha256": hasher.hexdigest()})
            transfer["status"] = "done"
            transfer["transferred"] = size
            transfer["finished_at"] = time.time()
            self._emit_transfer(transfer, force=True)
            self.log_activity(
                "file",
                f"« {name} » envoyé à {channel.peer['name']} ({human_size(size)})",
                channel.peer,
            )
            return {"ok": True, "transfer": transfer}
        except (ConnectionError, OSError) as exc:
            transfer["status"] = "error"
            transfer["error"] = str(exc)
            self._emit_transfer(transfer, force=True)
            return {"ok": False, "error": str(exc)}

    async def _on_file_start(self, channel: SecureChannel, msg: dict) -> None:
        transfer_id = str(msg.get("id") or "")[:32]
        if not transfer_id:
            return
        name = safe_filename(msg.get("name"))
        size = int(msg.get("size") or 0)
        target = unique_path(self.receive_dir, name)
        temp = self.receive_dir / f".orbit-{transfer_id}.part"
        transfer = {
            "id": transfer_id,
            "peer_id": channel.peer_id,
            "peer_name": channel.peer["name"],
            "name": target.name,
            "size": size,
            "transferred": 0,
            "direction": "in",
            "status": "receiving",
            "started_at": time.time(),
            "mime": msg.get("mime"),
            "path": str(target),
        }
        self.transfers[transfer_id] = transfer
        self._incoming_files[transfer_id] = {
            "handle": await asyncio.to_thread(open, temp, "wb"),
            "temp": temp,
            "target": target,
            "hasher": hashlib.sha256(),
            "received": 0,
            "transfer": transfer,
        }
        self._emit_transfer(transfer, force=True)

    async def _on_file_chunk(self, channel: SecureChannel, msg: dict) -> None:
        rec = self._incoming_files.get(str(msg.get("id")))
        if rec is None:
            return
        try:
            chunk = base64.b64decode(msg.get("data") or "")
        except ValueError:
            return
        await asyncio.to_thread(rec["handle"].write, chunk)
        rec["hasher"].update(chunk)
        rec["received"] += len(chunk)
        transfer = rec["transfer"]
        transfer["transferred"] = rec["received"]
        self._emit_transfer(transfer)

    async def _on_file_end(self, channel: SecureChannel, msg: dict) -> None:
        transfer_id = str(msg.get("id") or "")
        rec = self._incoming_files.pop(transfer_id, None)
        if rec is None:
            return
        transfer = rec["transfer"]
        try:
            await asyncio.to_thread(rec["handle"].close)
            digest = rec["hasher"].hexdigest()
            if msg.get("sha256") and msg["sha256"] != digest:
                transfer["status"] = "error"
                transfer["error"] = "empreinte invalide"
                await asyncio.to_thread(rec["temp"].unlink, True)
                self._emit_transfer(transfer, force=True)
                self.log_activity("file", f"Transfert corrompu : {transfer['name']}", channel.peer)
                return
            await asyncio.to_thread(rec["temp"].replace, rec["target"])
            transfer["status"] = "done"
            transfer["transferred"] = rec["received"]
            transfer["finished_at"] = time.time()
            self._emit_transfer(transfer, force=True)
            self.log_activity(
                "file",
                f"« {transfer['name']} » reçu de {channel.peer['name']} ({human_size(rec['received'])})",
                channel.peer,
            )
            if self.store.settings.get("notifications", True):
                await asyncio.to_thread(
                    system.notify,
                    f"Reçu de {channel.peer['name']}",
                    f"{transfer['name']} · {human_size(rec['received'])}",
                )
            self.emit({"type": "file-received", "transfer": transfer})
        except OSError as exc:
            transfer["status"] = "error"
            transfer["error"] = str(exc)
            self._emit_transfer(transfer, force=True)

    async def _on_file_abort(self, msg: dict) -> None:
        transfer_id = str(msg.get("id") or "")
        rec = self._incoming_files.pop(transfer_id, None)
        if rec:
            try:
                await asyncio.to_thread(rec["handle"].close)
                await asyncio.to_thread(rec["temp"].unlink, True)
            except OSError:
                pass
        transfer = self.transfers.get(transfer_id)
        if transfer and transfer["status"] in {"sending", "receiving"}:
            transfer["status"] = "error"
            transfer["error"] = "annulé par l'appareil distant"
            self._emit_transfer(transfer, force=True)

    # ------------------------------------------------------------------
    # Actions à distance
    # ------------------------------------------------------------------
    async def send_notification(self, title: str, body: str = "", peer_id: str | None = None) -> dict:
        targets = (
            [self.sessions[peer_id]]
            if peer_id and peer_id in self.sessions
            else [c for c in self.sessions.values() if c.trusted]
        )
        if not targets:
            return {"ok": False, "error": "aucun appareil connecté"}
        sent = 0
        for channel in targets:
            try:
                await channel.send({"t": "notify", "title": title, "body": body, "ts": time.time()})
                sent += 1
            except (ConnectionError, OSError):
                continue
        self.log_activity("notification", f"Notification envoyée : {title}")
        return {"ok": True, "sent": sent}

    async def send_handoff(self, url: str, peer_id: str | None = None) -> dict:
        targets = (
            [self.sessions[peer_id]]
            if peer_id and peer_id in self.sessions
            else [c for c in self.sessions.values() if c.trusted]
        )
        if not targets:
            return {"ok": False, "error": "aucun appareil connecté"}
        sent = 0
        for channel in targets:
            try:
                await channel.send({"t": "handoff", "url": url, "ts": time.time()})
                sent += 1
            except (ConnectionError, OSError):
                continue
        self.log_activity("handoff", f"Lien transmis : {url[:80]}")
        return {"ok": True, "sent": sent}

    async def remote_type(self, peer_id: str, text: str) -> dict:
        channel = self.sessions.get(peer_id)
        if channel is None or not channel.trusted:
            return {"ok": False, "error": "appareil non connecté"}
        await channel.send({"t": "input", "kind": "text", "value": text[:2000]})
        return {"ok": True}

    async def remote_key(self, peer_id: str, key: str) -> dict:
        channel = self.sessions.get(peer_id)
        if channel is None or not channel.trusted:
            return {"ok": False, "error": "appareil non connecté"}
        await channel.send({"t": "input", "kind": "key", "value": key})
        return {"ok": True}

    async def _on_remote_input(self, channel: SecureChannel, msg: dict) -> None:
        value = str(msg.get("value") or "")
        if msg.get("kind") == "text":
            ok = await asyncio.to_thread(system.type_text, value)
            label = f"Texte saisi à distance ({len(value)} caractères)"
        else:
            ok = await asyncio.to_thread(system.press_key, value)
            label = f"Touche « {value} » envoyée"
        if ok:
            self.log_activity("input", f"{label} depuis {channel.peer['name']}", channel.peer)
        self.emit({"type": "input", "ok": ok, "value": value, "peer": self.peer_view(channel.peer_id)})


    # ------------------------------------------------------------------
    # Partage d'écran et contrôle d'appareil
    # ------------------------------------------------------------------
    def screen_view(self) -> dict:
        """État du partage, sans la trame (trop lourde pour un état complet)."""
        state = dict(self.screen_state)
        state["has_frame"] = self._screen_frame is not None
        state["share_ready"], state["share_reason"] = screen.available()
        state["control_ready"], state["control_reason"] = control.available()
        state["allow_share"] = bool(self.store.settings.get("allow_screen_share", True))
        state["allow_control"] = bool(self.store.settings.get("allow_remote_control", False))
        capture_ok, capture_reason = audio.available()
        play_ok, play_reason = audio.playback_available()
        state["audio_ready"] = bool(capture_ok and play_ok)
        state["audio_reason"] = capture_reason if not capture_ok else ("" if play_ok else play_reason)
        state["allow_audio"] = bool(self.store.settings.get("share_audio", True))
        adb_ok, adb_reason = android.available()
        stream_ok, stream_reason = android.stream_available()
        state["android_stream_ready"] = bool(adb_ok and stream_ok)
        state["android_stream_reason"] = stream_reason
        state["android_ready"] = adb_ok
        state["android_reason"] = adb_reason
        state["android_devices"] = len(self.android_peers()) if adb_ok else 0
        state["android_serial"] = self._android_serial or ""
        state["android_mode"] = (self.screen_state.get("mode") or "") if self._android_serial else ""
        state["sync"] = self.sync_view()
        if self._android_serial:
            stream = self._cast_stream
            if stream is not None:
                state["cast_host"] = stream.host
                state["audio_rate"] = int(stream.audio_rate or 0)
                state["allow_audio"] = bool(stream.audio_rate) and bool(
                    self.store.settings.get("share_audio", True))
                if not stream.audio_rate:
                    state["audio_reason"] = "le téléphone n'a pas donné le son"
                elif not state["allow_audio"]:
                    state["audio_reason"] = "le son est désactivé dans les réglages"
                state["cast_control_error"] = stream.control_error
                if self._cast_player is not None:
                    state["cast_audio_mode"] = self._cast_player.mode
            else:
                state["allow_audio"] = False
                state["audio_reason"] = "ADB ne transporte pas le son du téléphone (limite d'Android)"
        elif not state.get("audio_reason"):
            state["audio_reason"] = ""
        if self._capturer:
            state.update({k: v for k, v in self._capturer.summary().items() if k in {"frames", "error", "max_width"}})
        return state

    def latest_frame(self) -> bytes | None:
        return self._screen_frame

    def frame_meta(self) -> dict:
        """Séquence et estampille (horloge de l'hôte) de la dernière trame."""
        return dict(self._screen_meta)

    def audio_chunk(self, since: int = 0) -> dict | None:
        """Dernier morceau de son reçu après ``since`` (pour le navigateur)."""
        for item in reversed(self._audio_history):
            if int(item["seq"]) > int(since):
                return {
                    "seq": int(item["seq"]),
                    "at": round(float(item["at"]), 3),
                    "wav": base64.b64encode(item["wav"]).decode("ascii"),
                }
        return None

    def sync_view(self) -> dict:
        """Décalage son / image et compteurs, pour l'affichage."""
        view = dict(self._sync_stats)
        view.update(
            {
                "clock": round(self._video_clock.offset, 4) if self._video_clock.known else None,
                "chunks": len(self._audio_history),
            }
        )
        return view

    async def _play_audio_later(self, data: bytes, delay: float) -> None:
        """Joue un morceau à l'instant qui le recale sur l'image."""
        try:
            await asyncio.sleep(max(0.0, min(1.0, float(delay))))
        except asyncio.CancelledError:
            return
        if not (self.screen_state.get("active") and self.screen_state.get("role") == "viewer"):
            return
        if self._player is None:
            self._player = audio.Player()
        self._player.push(data)

    def _reset_screen(self, note: str = "") -> None:
        self.screen_state.update(
            {
                "role": "",
                "peer_id": "",
                "peer_name": "",
                "active": False,
                "control": False,
                "audio": False,
                "width": 0,
                "height": 0,
                "scale": 1.0,
                "sent": 0,
                "received": 0,
                "fps": 0.0,
                "last_frame_at": 0.0,
                "pending": None,
                "error": note,
            }
        )
        self._screen_frame = None
        self._capturer = None
        self._frame_times.clear()
        self._audio_history.clear()
        self._screen_meta = {"seq": 0, "at": 0.0}
        self._video_clock = sync.Clock()
        self._sync_stats = {"dropped": 0, "delayed": 0, "delay_ms": 0.0}
        self.emit({"type": "screen", "state": self.screen_view()})

    async def request_screen(self, peer_id: str, control: bool = False,
                             with_audio: bool = False, max_width: int | None = None) -> dict:
        """Demande à voir l'écran d'un appareil (et éventuellement à le contrôler)."""
        serial = android.serial_of(peer_id)
        if serial:
            return await self._start_android_session(serial, control, max_width)
        channel = self.sessions.get(peer_id)
        if channel is None:
            raise ValueError("appareil non connecté")
        if self.screen_state["active"] or self.screen_state["pending"]:
            raise ValueError("un partage est déjà en cours")
        ok, reason = screen.available()
        if not ok:
            raise ValueError(reason)
        hint = int(max_width) if max_width else 0
        await channel.send({"t": "screen", "kind": "request", "control": bool(control),
                            "audio": bool(with_audio), "width": hint, "at": time.time()})
        self.screen_state.update(
            {
                "role": "viewer",
                "peer_id": peer_id,
                "peer_name": channel.peer.get("name", ""),
                "active": False,
                "control": False,
                "width": 0,
                "height": 0,
                "error": "en attente de la réponse",
            }
        )
        self.emit({"type": "screen", "state": self.screen_view()})
        self.log_activity("screen", f"Demande de partage d'écran vers {channel.peer.get('name')}", channel.peer)
        return {"ok": True, "pending": True}

    async def answer_screen(self, accept: bool, control: bool = False,
                            with_audio: bool = False) -> dict:
        """Répond à une demande entrante (côté appareil qui partage)."""
        pending = self.screen_state.get("pending") or {}
        peer_id = pending.get("peer_id")
        channel = self.sessions.get(peer_id) if peer_id else None
        if not pending or channel is None:
            self.screen_state["pending"] = None
            self.emit({"type": "screen", "state": self.screen_view()})
            raise ValueError("aucune demande en attente")
        self.screen_state["pending"] = None
        if not accept:
            await channel.send({"t": "screen", "kind": "deny", "reason": "refusé"})
            self._reset_screen("")
            self.log_activity("screen", f"Partage refusé à {channel.peer.get('name')}", channel.peer)
            return {"ok": True, "accepted": False}
        granted = bool(control and self.store.settings.get("allow_remote_control", False))
        sound = bool(
            with_audio
            and self.store.settings.get("share_audio", True)
            and audio.available()[0]
        )
        await channel.send({"t": "screen", "kind": "accept", "control": granted,
                            "audio": sound, "at": time.time()})
        self.screen_state.update(
            {
                "role": "host",
                "peer_id": peer_id,
                "peer_name": channel.peer.get("name", ""),
                "active": True,
                "control": granted,
                "audio": sound,
                "error": "",
            }
        )
        self._screen_channel = channel
        self._start_host_stream(channel, requested_width=pending.get("width") or 0)
        if sound:
            self._start_audio_send(channel)
        self.log_activity(
            "screen",
            "Écran partagé avec " + channel.peer.get("name", "un appareil")
            + (" (contrôle autorisé)" if granted else "")
            + (" (son)" if sound else ""),
            channel.peer,
        )
        self.emit({"type": "screen", "state": self.screen_view()})
        return {"ok": True, "accepted": True, "control": granted}

    async def stop_screen(self) -> dict:
        if self._android_serial:
            name = self.screen_state.get("peer_name") or "Android"
            self._stop_android()
            self._stop_audio()
            self._reset_screen("")
            self.log_activity("screen", f"Écran Android de {name} fermé")
            return {"ok": True}

        channel = self.sessions.get(self.screen_state.get("peer_id") or "")
        if channel is not None:
            try:
                await channel.send({"t": "screen", "kind": "stop"})
            except (ConnectionError, OSError):
                pass
        was = self.screen_state["active"]
        self._screen_channel = None
        self._cancel_screen_task()
        self._stop_audio()
        self._reset_screen("")
        if was:
            self.log_activity("screen", "Partage d'écran terminé")
        return {"ok": True}

    def _cancel_screen_task(self) -> None:
        task = self._screen_task
        self._screen_task = None
        if task is not None and not task.done():
            task.cancel()

    def _start_host_stream(self, channel, requested_width: int = 0) -> None:
        self._cancel_screen_task()
        width = int(self.store.settings.get("screen_max_width", 1024))
        if requested_width >= 480:
            # le spectateur sait mieux quelle taille lui suffit : capturer plus
            # grand ne ferait que consommer du lien pour rien
            width = min(width, int(requested_width))
        self._capturer = screen.Capturer(
            max_width=width,
            fps=float(self.store.settings.get("screen_fps", 10.0)),
        )
        self._screen_task = asyncio.create_task(self._screen_loop(channel))

    async def _screen_loop(self, channel) -> None:
        """Envoie des trames tant que la session est active.

        Trois économies qui changent tout en pratique : une trame identique à la
        précédente n'est pas renvoyée (écran immobile = trafic nul), la largeur
        baisse d'elle-même quand le couple capture + envoi dépasse le rythme
        demandé, et elle remonte quand la machine respire. Une trame de
        « présence » part toutes les deux secondes pour que le spectateur sache
        que le partage est vivant.
        """
        capturer = self._capturer
        seq = 0
        skipped = 0
        fingerprint: bytes | None = None
        last_sent = 0.0
        configured = capturer.max_width if capturer else 1024
        try:
            while self.screen_state["active"] and self.screen_state["role"] == "host":
                started = time.time()
                frame = await asyncio.to_thread(capturer.grab) if capturer else None
                if frame is None:
                    self.screen_state["error"] = (
                        capturer.last_error if capturer else "capture impossible"
                    )
                    self.emit({"type": "screen", "state": self.screen_view()})
                    await asyncio.sleep(0.8)
                    continue
                digest = hashlib.blake2b(frame.data, digest_size=8).digest()
                now = time.time()
                if digest == fingerprint and now - last_sent < 2.0:
                    skipped += 1
                    self.screen_state["skipped"] = skipped
                    await asyncio.sleep(0.2)
                    continue
                seq += 1
                await channel.send(frame.as_message(seq))
                self._screen_meta = {"seq": seq, "at": float(frame.captured_at)}
                # l'hôte garde aussi sa dernière trame : /api/screen/frame la sert
                self._screen_frame = frame.data
                fingerprint = digest
                last_sent = time.time()
                self._frame_times.append(last_sent)
                self.screen_state.update(
                    {
                        "width": frame.width,
                        "height": frame.height,
                        "scale": frame.scale,
                        "sent": seq,
                        "skipped": skipped,
                        "last_frame_at": last_sent,
                        "fps": self._fps(),
                        "error": "",
                    }
                )
                elapsed = time.time() - started
                interval = capturer.interval if capturer else 0.4
                if capturer:
                    if elapsed > interval * 1.6 and capturer.max_width > 480:
                        capturer.max_width = max(480, int(capturer.max_width * 0.85))
                    elif elapsed < interval * 0.6 and capturer.max_width < configured:
                        capturer.max_width = min(configured, int(capturer.max_width * 1.1))
                    self.screen_state["width_setting"] = capturer.max_width
                self.emit({"type": "screen", "state": self.screen_view()})
                await asyncio.sleep(max(0.02, interval - elapsed))
        except asyncio.CancelledError:
            raise
        except (ConnectionError, OSError):
            self._reset_screen("connexion interrompue")
        finally:
            if self._screen_task is asyncio.current_task():
                self._screen_task = None

    def _fps(self) -> float:
        times = list(self._frame_times)
        if len(times) < 2:
            return 0.0
        span = times[-1] - times[0]
        return round((len(times) - 1) / span, 1) if span > 0 else 0.0

    async def _on_screen_message(self, channel, msg: dict) -> None:
        kind = msg.get("kind")
        peer = channel.peer or {}
        if not channel.trusted:
            return
        if kind == "request":
            if not self.store.settings.get("allow_screen_share", True):
                await channel.send({"t": "screen", "kind": "deny", "reason": "partage désactivé"})
                return
            if self.screen_state["active"] or self.screen_state["pending"]:
                await channel.send({"t": "screen", "kind": "deny", "reason": "déjà occupé"})
                return
            self.screen_state.update(
                {
                    "role": "host",
                    "peer_id": channel.peer_id,
                    "peer_name": peer.get("name", ""),
                    "active": False,
                    "control": False,
                    "pending": {
                        "peer_id": channel.peer_id,
                        "peer_name": peer.get("name", ""),
                        "control": bool(msg.get("control")),
                        "audio": bool(msg.get("audio")),
                        "width": int(msg.get("width") or 0),
                    },
                    "error": "",
                }
            )
            self._screen_channel = channel
            self.emit(
                {
                    "type": "screen-request",
                    "peer": self.peer_view(channel.peer_id),
                    "control": bool(msg.get("control")),
                    "state": self.screen_view(),
                }
            )
        elif kind == "accept":
            if self.screen_state["role"] != "viewer":
                return
            wants_audio = bool(msg.get("audio"))
            self.screen_state.update(
                {
                    "active": True,
                    "control": bool(msg.get("control")),
                    "audio": wants_audio,
                    "error": "",
                }
            )
            if wants_audio:
                self._player = self._player or audio.Player()
            self.log_activity("screen", f"{peer.get('name')} partage son écran", peer)
            self.emit({"type": "screen", "state": self.screen_view()})
        elif kind == "deny":
            reason = str(msg.get("reason") or "refusé")
            self._reset_screen(f"demande refusée ({reason})")
            self.log_activity("screen", f"{peer.get('name')} a refusé le partage", peer)
        elif kind == "stop":
            self._cancel_screen_task()
            self._stop_audio()
            self._reset_screen("")
            self.log_activity("screen", f"Partage terminé avec {peer.get('name')}", peer)
        elif kind == "frame" and self.screen_state["role"] == "viewer":
            raw = msg.get("data") or ""
            try:
                data = base64.b64decode(raw, validate=True)
            except (ValueError, TypeError):
                return
            if not data:
                return
            self._screen_frame = data
            now = time.time()
            at = float(msg.get("at") or now)
            self._screen_meta = {"seq": int(msg.get("seq") or 0), "at": at}
            self._video_clock.observe(at, time.perf_counter())
            self._sync_stats["clock_ms"] = round(self._video_clock.offset * 1000.0, 1)
            self._frame_times.append(now)
            self.screen_state.update(
                {
                    "active": True,
                    "width": int(msg.get("w") or 0),
                    "height": int(msg.get("h") or 0),
                    "scale": float(msg.get("scale") or 1.0),
                    "received": int(msg.get("seq") or self.screen_state["received"] + 1),
                    "last_frame_at": now,
                    "fps": self._fps(),
                    "error": "",
                }
            )
            self.emit({"type": "screen-frame"})

    # -- son pendant la session d'écran --------------------------------
    def _start_audio_send(self, channel) -> None:
        """Démarre la capture et l'envoi du son (hôte)."""
        self._stop_audio()
        recorder = audio.Recorder(source=str(self.store.settings.get("audio_source") or ""))
        if not recorder.start():
            self.screen_state["audio_error"] = recorder.error or "capture audio impossible"
            self.screen_state["audio"] = False
            self.emit({"type": "screen", "state": self.screen_view()})
            return
        self._recorder = recorder
        self.screen_state["audio_error"] = ""
        self._audio_task = asyncio.create_task(self._audio_loop(channel))

    async def _audio_loop(self, channel) -> None:
        recorder = self._recorder
        seq = 0
        try:
            while recorder and self.screen_state["active"] and self.screen_state["role"] == "host":
                chunk = await asyncio.to_thread(recorder.read, 2.0)
                if not chunk:
                    if recorder.error:
                        self.screen_state["audio_error"] = recorder.error
                        self.emit({"type": "screen", "state": self.screen_view()})
                        return
                    continue
                seq += 1
                await channel.send(
                    {
                        "t": "audio",
                        "kind": "chunk",
                        "seq": seq,
                        "at": round(time.time(), 3),
                        "data": base64.b64encode(chunk).decode("ascii"),
                    }
                )
                self.screen_state["audio_chunks"] = seq
        except asyncio.CancelledError:
            raise
        except (ConnectionError, OSError):
            pass
        finally:
            if self._audio_task is asyncio.current_task():
                self._audio_task = None

    def _stop_audio(self) -> None:
        task, self._audio_task = self._audio_task, None
        if task is not None and not task.done():
            task.cancel()
        if self._recorder is not None:
            self._recorder.stop()
            self._recorder = None
        if self._player is not None:
            self._player.close()
            self._player = None
        self.screen_state["audio"] = False

    async def _on_audio_message(self, channel, msg: dict) -> None:
        if not channel.trusted:
            return
        kind = msg.get("kind")
        if kind == "auto-stop":
            self._stop_audio()
        elif kind == "chunk":
            state = self.screen_state
            if not (state["active"] and state["role"] == "viewer" and state["audio"]):
                return
            if self._player is None:
                self._player = audio.Player()
            try:
                data = base64.b64decode(msg.get("data") or "", validate=True)
            except (ValueError, TypeError):
                return
            if data:
                at = float(msg.get("at") or time.time())
                seq = int(msg.get("seq") or state["audio_chunks"] + 1)
                self._audio_history.append({"seq": seq, "at": at, "wav": data})
                state["audio_chunks"] = seq
                action, delay = sync.plan(at, self._video_clock, time.perf_counter())
                self._sync_stats["delay_ms"] = round(delay * 1000.0, 1)
                self._sync_stats["clock_ms"] = round(self._video_clock.offset * 1000.0, 1)
                if action == "drop":
                    self._sync_stats["dropped"] += 1
                elif delay > 0.002:
                    self._sync_stats["delayed"] += 1
                    asyncio.create_task(self._play_audio_later(data, delay))
                else:
                    self._player.push(data)
        elif kind == "stop":
            self._stop_audio()

    # -- Android par ADB (session locale, sans canal réseau) -------------
    async def _start_android_session(self, serial: str, control: bool,
                                     max_width: int | None = None) -> dict:
        ok, reason = android.available()
        if not ok:
            raise ValueError(reason)
        info = android.device_info(serial)
        if info is None and android.is_wireless(serial):
            # Le port du débogage sans fil change : on retente la connexion.
            ok_connect, _message = await asyncio.to_thread(android.connect, serial)
            self._android_cache = (0.0, [])
            if ok_connect:
                info = await asyncio.to_thread(android.device_info, serial)
        if info is None:
            hint = (
                "téléphone sans fil injoignable : vérifie le Wi-Fi, puis reconnecte-le"
                if android.is_wireless(serial)
                else "cet appareil Android n'est plus connecté (adb devices)"
            )
            raise ValueError(hint)
        if info["state"] != "device":
            raise ValueError(
                "appareil non autorisé : réveille le téléphone et accepte le débogage"
                if android.is_wireless(serial)
                else "appareil non autorisé : accepte « Débogage USB » sur le téléphone"
            )
        if self.screen_state["active"] or self.screen_state["pending"]:
            raise ValueError("un partage est déjà en cours")
        width = int(self.store.settings.get("screen_max_width", 1024))
        if max_width and int(max_width) >= 480:
            width = min(width, int(max_width))
        name = info.get("model") or serial
        self._android_serial = serial
        self.screen_state.update(
            {
                "role": "viewer",
                "peer_id": android.peer_id(serial),
                "peer_name": name,
                "active": True,
                "control": bool(control),
                "audio": False,
                "received": 0,
                "sent": 0,
                "skipped": 0,
                "width": 0,
                "height": 0,
                "error": "",
            }
        )
        self._screen_frame = None
        self._android_task = asyncio.create_task(self._android_loop(serial, width))
        self.log_activity("screen", f"Écran Android de {name} affiché (ADB)"
                          + (" avec contrôle" if control else ""))
        self.emit({"type": "screen", "state": self.screen_view()})
        return {"ok": True, "accepted": True, "android": True, "control": bool(control)}

    async def _android_loop(self, serial: str, max_width: int) -> None:
        """Alimente la vue Écran depuis le téléphone, en H.264 si possible.

        Avec `ffmpeg`, `screenrecord` fournit un flux H.264 décodé en PNG au fil
        de l'eau : 15 à 30 images/s, latence d'une trame. Sans lui, Orbit garde
        la capture image par image (plus lente mais sans dépendance), et le dit
        dans l'état (`android_mode`).
        """
        fps = float(self.store.settings.get("screen_fps", 10.0))
        interval = 1.0 / max(0.2, min(30.0, fps))
        fingerprint: bytes | None = None
        last_sent = 0.0
        received = 0
        reader = None
        empty_restarts = 0
        cast_stream = self._cast_stream if serial.startswith("cast:") else None
        if cast_stream is not None:
            reader = cast_stream
            self._android_reader = cast_stream
            self.screen_state["mode"] = "cast"
        stream_ok, _reason = android.stream_available()
        if stream_ok and reader is None:
            candidate = android.stream(serial, max_width=max_width, fps=max(15.0, fps))
            if candidate.start():
                reader = candidate
                self._android_reader = candidate
                self.screen_state["mode"] = "h264"
            else:
                self.log_activity("screen", f"Flux H.264 indisponible ({candidate.error}) : capture image par image")
        if reader is None:
            self.screen_state["mode"] = "png"
        try:
            while self._android_serial == serial and self.screen_state["active"]:
                started = time.time()
                if reader is not None:
                    frame = reader.latest()
                    if frame is None:
                        if not reader.running:
                            if cast_stream is not None:
                                self.screen_state["error"] = reader.error or "flux interrompu"
                                self.emit({"type": "screen", "state": self.screen_view()})
                                break
                            # Flux terminé : soit les 180 s de screenrecord, soit
                            # un échec. Un flux qui meurt sans image deux fois de
                            # suite fait basculer la session en capture PNG.
                            lived = time.time() - reader.started_at
                            decoded = reader.decoded
                            error = reader.error
                            reader.stop()
                            if decoded == 0 or lived < 1.0:
                                empty_restarts += 1
                            else:
                                empty_restarts = 0
                            if empty_restarts >= 2:
                                self.log_activity(
                                    "screen",
                                    "Vidéo fluide impossible (" + (error or "aucune image")
                                    + ") : retour à la capture image par image",
                                )
                                reader = None
                                self._android_reader = None
                                self.screen_state["mode"] = "png"
                                continue
                            reader = android.stream(serial, max_width=max_width, fps=max(15.0, fps))
                            if not reader.start():
                                self.log_activity("screen", f"Flux vidéo interrompu : {reader.error}")
                                reader = None
                                self._android_reader = None
                                self.screen_state["mode"] = "png"
                            else:
                                self._android_reader = reader
                        await asyncio.sleep(0.01)
                        continue
                else:
                    frame = await asyncio.to_thread(android.capture, serial, max_width)
                    if frame is None:
                        self.screen_state["error"] = android.last_error() or "capture impossible"
                        self.emit({"type": "screen", "state": self.screen_view()})
                        await asyncio.sleep(1.2)
                        continue
                digest = hashlib.blake2b(frame.data, digest_size=8).digest()
                now = time.time()
                if digest == fingerprint and now - last_sent < 2.0:
                    self.screen_state["skipped"] = int(self.screen_state.get("skipped") or 0) + 1
                    await asyncio.sleep(max(0.01, interval - (time.time() - started)))
                    continue
                received += 1
                self._screen_frame = frame.data
                self._screen_meta = {"seq": received, "at": float(frame.captured_at)}
                fingerprint = digest
                last_sent = time.time()
                self._frame_times.append(last_sent)
                self.screen_state.update(
                    {
                        "width": frame.width,
                        "height": frame.height,
                        "scale": frame.scale,
                        "received": received,
                        "last_frame_at": last_sent,
                        "fps": self._fps(),
                        "error": "",
                    }
                )
                self.emit({"type": "screen-frame"})
                await asyncio.sleep(max(0.001, interval - (time.time() - started)))
        except asyncio.CancelledError:
            raise
        finally:
            if reader is not None:
                reader.stop()
                self._android_reader = None
            if self._android_task is asyncio.current_task():
                self._android_task = None

    def _stop_android(self) -> None:
        task, self._android_task = self._android_task, None
        if task is not None and not task.done():
            task.cancel()
        reader, self._android_reader = self._android_reader, None
        if reader is not None:
            reader.stop()
        stream, self._cast_stream = self._cast_stream, None
        if stream is not None:
            stream.stop()
        player, self._cast_player = self._cast_player, None
        if player is not None:
            player.close()
        self._cast_info = {}
        self._cast_audio_bytes.clear()
        self._cast_audio_at = 0.0
        self._android_serial = None
        self._android_down = None

    # -- Android par Orbit Cast (application installée, sans ADB) --------
    async def cast_scan(self) -> dict:
        """Cherche les téléphones qui font tourner Orbit Cast sur le Wi-Fi."""
        found = await asyncio.to_thread(cast.scan)
        return {"ok": True, "found": found, "port": cast.PORT}

    async def cast_connect(self, host: str, code: str, control: bool = True,
                           max_width: int | None = None) -> dict:
        """Ouvre une session avec un téléphone qui exécute Orbit Cast.

        Le code à six chiffres est celui affiché par l'application : il sert de
        mot de passe, pour qu'un autre appareil du réseau ne puisse pas prendre
        la place d'Orbit. Aucun câble, aucune option développeur.
        """
        host = (host or "").strip()
        code = re.sub(r"\D", "", str(code or ""))[:6]
        if not host:
            raise ValueError("adresse du téléphone manquante")
        if ":" in host:
            host, _, port_text = host.partition(":")
            try:
                port = int(port_text)
            except ValueError:
                port = cast.PORT
        else:
            port = cast.PORT
        if len(code) != 6:
            raise ValueError("le code d'appairage doit faire six chiffres")
        if self.screen_state["active"] or self.screen_state["pending"]:
            raise ValueError("un partage est déjà en cours")
        try:
            info = await asyncio.to_thread(cast.probe, host, code, port)
        except cast.CastError as exc:
            raise ValueError(str(exc)) from exc
        width = int(self.store.settings.get("screen_max_width", 1024))
        if max_width and int(max_width) >= 480:
            width = min(width, int(max_width))
        loop = asyncio.get_running_loop()
        stream = cast.CastStream(
            host,
            code,
            port=port,
            max_width=width,
            on_audio=lambda at, pcm: loop.call_soon_threadsafe(self._cast_audio, at, pcm),
        )
        started = await asyncio.to_thread(stream.start)
        if not started:
            raise ValueError(stream.error or "le téléphone a refusé la connexion")
        self._cast_stream = stream
        self._cast_info = info
        serial = f"cast:{host}"
        self._android_serial = serial
        self.screen_state.update(
            {
                "role": "viewer",
                "peer_id": serial,
                "peer_name": "Android · Orbit Cast",
                "active": True,
                "control": bool(control),
                "audio": bool(info.get("audio_rate")) and bool(
                    self.store.settings.get("share_audio", True)),
                "audio_chunks": 0,
                "received": 0,
                "sent": 0,
                "skipped": 0,
                "width": 0,
                "height": 0,
                "mode": "cast",
                "error": "",
            }
        )
        self._cast_audio_bytes.clear()
        self._cast_audio_at = 0.0
        self._screen_frame = None
        self._android_task = asyncio.create_task(self._android_loop(serial, width))
        self.log_activity("screen", f"Écran de {host} affiché (Orbit Cast)"
                          + (" avec contrôle et son" if control and info.get("audio_rate") else ""))
        self.emit({"type": "screen", "state": self.screen_view()})
        return {
            "ok": True,
            "accepted": True,
            "cast": True,
            "control": bool(control),
            "audio": bool(info.get("audio_rate")),
            "width": info.get("width"),
            "height": info.get("height"),
        }

    def _cast_audio(self, at: float, pcm: bytes) -> None:
        """Reçoit le son du téléphone : historique pour le web, lecture locale.

        Les paquets arrivent par 2 048 échantillons (46 ms) ; on les regroupe par
        0,15 s pour ne pas lancer un lecteur système vingt fois par seconde.
        """
        stream = self._cast_stream
        state = self.screen_state
        if stream is None or not state.get("active") or not pcm:
            return
        rate = int(stream.audio_rate or audio.RATE)
        self._cast_audio_bytes.extend(pcm)
        self._cast_audio_at = float(at or self._cast_audio_at or time.time())
        step = max(1, int(rate * 2 * 0.15))
        if len(self._cast_audio_bytes) < step:
            return
        data = bytes(self._cast_audio_bytes)
        self._cast_audio_bytes.clear()
        wav = audio.to_wav(data, rate)
        if not wav:
            return
        seq = int(state.get("audio_chunks") or 0) + 1
        state["audio_chunks"] = seq
        self._audio_history.append(
            {"seq": seq, "at": round(self._cast_audio_at, 3), "wav": wav}
        )
        if not state.get("audio"):
            return
        if self._cast_player is None:
            self._cast_player = cast.Playback(rate, stream.audio_channels)
        self._cast_player.push(data)

    def _cast_control(self, action: str, payload: dict) -> dict:
        """Traduit un événement de contrôle en geste pour Orbit Cast."""
        stream = self._cast_stream
        if stream is None:
            raise ValueError("aucune session Orbit Cast")
        info = self._cast_info or {}
        width = float(info.get("width") or 1080)
        height = float(info.get("height") or 2400)

        def place(nx: float, ny: float) -> tuple[float, float]:
            nx = min(1.0, max(0.0, float(nx)))
            ny = min(1.0, max(0.0, float(ny)))
            return nx * (width - 1), ny * (height - 1)

        try:
            x = float(payload["x"]) if "x" in payload else None
            y = float(payload["y"]) if "y" in payload else None
        except (TypeError, ValueError):
            x = y = None
        if action == "move":
            return {"ok": True, "ignored": True}  # pas de survol au doigt
        if action == "click" and x is not None and y is not None:
            ok = stream.tap(*place(x, y))
        elif action == "down" and x is not None and y is not None:
            self._android_down = (x, y, time.time())
            return {"ok": True, "pending": True}
        elif action == "up":
            started = self._android_down
            self._android_down = None
            if started is None or x is None or y is None:
                return {"ok": True, "ignored": True}
            x0, y0, ts = started
            distance = ((x - x0) ** 2 + (y - y0) ** 2) ** 0.5
            duration = time.time() - ts
            if distance <= 0.03:
                px, py = place(x0, y0)
                if duration >= 0.7:
                    ok = stream.send(f"tap {int(round(px))} {int(round(py))} 800")
                else:
                    ok = stream.tap(px, py)
            else:
                ok = stream.swipe(*place(x0, y0), *place(x, y), max(120, int(duration * 1000)))
        elif action == "scroll":
            amount = int(payload.get("amount") or 0)
            if not amount:
                return {"ok": True}
            step = min(0.4, 0.12 * min(3, abs(amount)))
            if amount > 0:
                start, finish = 0.62, 0.62 - step
            else:
                start, finish = 0.38, 0.38 + step
            ok = stream.swipe(*place(0.5, start), *place(0.5, finish), 200)
        elif action == "key":
            keys = payload.get("keys") or []
            if isinstance(keys, str):
                keys = keys.split("+")
            name = str(keys[-1]).lower() if keys else ""
            ok = self._cast_key(stream, name) if not keys[:-1] else False
        elif action == "back":
            ok = stream.key("back")
        elif action == "home":
            ok = stream.key("home")
        elif action == "text":
            value = str(payload.get("text") or "")
            if not value:
                return {"ok": True}
            ok = stream.text(value)
        else:
            ok = False
        if not ok:
            self.screen_state["error"] = stream.control_error or "geste refusé par le téléphone"
        return {"ok": bool(ok)}

    @staticmethod
    def _cast_key(stream, name: str) -> bool:
        if name in {"escape", "esc", "back", "backspace"}:
            return stream.key("back")
        if name in {"home", "menu"}:
            return stream.key("home")
        if name in {"recents", "appswitch", "tab"}:
            return stream.key("recents")
        return False

    def _android_control(self, action: str, payload: dict) -> dict:
        """Traduit un événement de contrôle en commande ADB."""
        if self._cast_stream is not None:
            return self._cast_control(action, payload)
        serial = self._android_serial
        if serial is None:
            raise ValueError("aucune session Android")
        try:
            x = float(payload["x"]) if "x" in payload else None
            y = float(payload["y"]) if "y" in payload else None
        except (TypeError, ValueError):
            x = y = None
        if action in {"move"}:
            return {"ok": True, "ignored": True}  # Android n'a pas de survol
        if action == "click" and x is not None and y is not None:
            ok = android.tap(serial, x, y)
        elif action == "down" and x is not None and y is not None:
            self._android_down = (x, y, time.time())
            return {"ok": True, "pending": True}
        elif action == "up":
            started = self._android_down
            self._android_down = None
            if started is None or x is None or y is None:
                return {"ok": True, "ignored": True}
            x0, y0, ts = started
            distance = ((x - x0) ** 2 + (y - y0) ** 2) ** 0.5
            duration = time.time() - ts
            if distance <= 0.03:
                ok = (android.long_press(serial, x0, y0, 800) if duration >= 0.7
                      else android.tap(serial, x0, y0))
            else:
                ok = android.swipe(serial, x0, y0, x, y, max(120, int(duration * 1000)))
        elif action == "scroll":
            ok = android.scroll(serial, int(payload.get("amount") or 0))
        elif action == "key":
            keys = payload.get("keys") or []
            if isinstance(keys, str):
                keys = keys.split("+")
            keys = [str(k) for k in keys]
            name = keys[-1] if keys else ""
            ok = android.key(serial, name) if not keys[:-1] else False
        elif action == "text":
            ok = android.text(serial, str(payload.get("text") or "")[:400])
        elif action == "back":
            ok = android.back(serial)
        elif action == "home":
            ok = android.home(serial)
        else:
            ok = False
        if not ok:
            self.screen_state["error"] = android.last_error() or "commande refusée"
        return {"ok": bool(ok)}

    async def send_control(self, action: str, payload: dict | None = None) -> dict:
        """Un événement de contrôle : vers ADB pour un Android, sinon vers l'appareil distant."""
        if not self.screen_state["active"]:
            raise ValueError("aucun partage en cours")
        if not self.screen_state["control"]:
            raise ValueError("le contrôle n'est pas autorisé pour ce partage")
        if self._android_serial:
            return await asyncio.to_thread(self._android_control, action, payload or {})
        if self.screen_state["role"] != "viewer":
            raise ValueError("aucun partage en cours")
        channel = self.sessions.get(self.screen_state["peer_id"])
        if channel is None:
            raise ValueError("appareil non connecté")
        message = {"t": "control", "action": action, "at": time.time()}
        for key in ("x", "y", "button", "count", "amount", "keys", "text"):
            if payload and key in payload:
                message[key] = payload[key]
        await channel.send(message)
        return {"ok": True}

    async def _on_control_message(self, channel, msg: dict) -> None:
        state = self.screen_state
        if not channel.trusted:
            return
        if not (state["active"] and state["role"] == "host" and state["control"]):
            return
        if state["peer_id"] != channel.peer_id:
            return
        action = str(msg.get("action") or "")
        peer = channel.peer or {}
        try:
            x = float(msg["x"]) if "x" in msg else None
            y = float(msg["y"]) if "y" in msg else None
        except (TypeError, ValueError):
            x = y = None
        if action == "move":
            if x is None or y is None:
                return
            now = time.time()
            if now - self._control_last < 0.016:  # ~60 événements/s au maximum
                return
            self._control_last = now
            control.remember(x, y)
            await asyncio.to_thread(control.move, x, y)
        elif action == "down":
            control.remember(x or 0.0, y or 0.0)
            await asyncio.to_thread(control.press, str(msg.get("button") or "left"), x, y)
        elif action == "up":
            control.remember(x or 0.0, y or 0.0)
            await asyncio.to_thread(control.release, str(msg.get("button") or "left"), x, y)
        elif action == "click":
            button = str(msg.get("button") or "left")
            count = int(msg.get("count") or 1)
            if x is not None and y is not None:
                control.remember(x, y)
            await asyncio.to_thread(control.click, button, x, y, count)
            self.log_activity("control", f"Clic {button} depuis {peer.get('name')}", peer)
        elif action == "scroll":
            await asyncio.to_thread(control.scroll, int(msg.get("amount") or 0))
        elif action == "key":
            keys = msg.get("keys") or []
            if isinstance(keys, str):
                keys = keys.split("+")
            ok = await asyncio.to_thread(control.hotkey, [str(k) for k in keys])
            if not ok:
                self.log_activity("control", f"Touche refusée : {control.last_error()}", peer)
        elif action == "text":
            text = str(msg.get("text") or "")[:400]
            if text:
                await asyncio.to_thread(control.type_text, text)
                self.log_activity("control", f"Texte tapé depuis {peer.get('name')}", peer)
        if control.last_error():
            self.screen_state["error"] = control.last_error()

    # ------------------------------------------------------------------
    # Réglages
    # ------------------------------------------------------------------
    async def update_settings(self, patch: dict) -> dict:
        settings = self.store.update_settings(patch)
        if "clipboard_poll_ms" in patch:
            self.clipboard.interval = max(200, int(settings["clipboard_poll_ms"])) / 1000.0
        if "receive_dir" in patch:
            self.receive_dir = Path(settings["receive_dir"]).expanduser()
            try:
                self.receive_dir.mkdir(parents=True, exist_ok=True)
            except OSError:
                pass
        self.emit({"type": "settings", "settings": settings})
        return settings

    async def rename(self, name: str) -> dict:
        self.store.name = name
        if self.discovery:
            self.discovery.info = self.store.peer_info()
            self.discovery.announce()
        self.emit({"type": "device", "device": self.store.peer_info()})
        return {"ok": True, "name": self.store.name}


def human_size(size: float) -> str:
    size = float(size or 0)
    for unit in ("o", "Ko", "Mo", "Go", "To"):
        if size < 1024 or unit == "To":
            return f"{size:.0f} {unit}" if unit == "o" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} To"
