"""Transport chiffré d'Orbit : TCP + X25519 + ChaCha20-Poly1305.

Une connexion est établie ainsi :

    1. chaque côté envoie un « hello » en clair (id, nom, OS, clé publique, nonce) ;
    2. les deux dérivent le même secret X25519, puis deux clés directionnelles
       (HKDF-SHA256) et un code d'appairage à 6 chiffres ;
    3. toutes les trames suivantes sont chiffrées et authentifiées, avec un
       nonce à compteur croissant, donc jamais réutilisé.

Le format d'une trame est : ``longueur u32 | nonce 12 octets | chiffré+tag``.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import struct

from . import crypto

MAGIC = "orbit/1"
MAX_FRAME = 32 * 1024 * 1024
DEFAULT_TIMEOUT = 20.0
LARGE_FRAME = 32 * 1024

log = logging.getLogger("orbit.protocol")


class HandshakeError(Exception):
    pass


async def _read_exact(reader: asyncio.StreamReader, n: int) -> bytes:
    try:
        return await reader.readexactly(n)
    except asyncio.IncompleteReadError as exc:
        if not exc.partial:
            raise ConnectionError("connexion fermée") from exc
        raise ConnectionError("trame incomplète") from exc


async def write_message(writer: asyncio.StreamWriter, payload: bytes) -> None:
    writer.write(struct.pack(">I", len(payload)) + payload)
    await writer.drain()


async def read_message(reader: asyncio.StreamReader) -> bytes:
    (size,) = struct.unpack(">I", await _read_exact(reader, 4))
    if size == 0 or size > MAX_FRAME:
        raise ConnectionError(f"taille de trame invalide: {size}")
    return await _read_exact(reader, size)


class SecureChannel:
    """Canal chiffré entre deux appareils, orienté messages JSON."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, store):
        self.reader = reader
        self.writer = writer
        self.store = store
        self.peer: dict | None = None
        self.sas: str | None = None
        self.trusted: bool = False
        self._send_key: bytes | None = None
        self._recv_key: bytes | None = None
        self._send_counter = 0
        self._recv_counter = 0
        self._write_lock = asyncio.Lock()
        self._closed = False

    # -- helpers ----------------------------------------------------------
    @property
    def peer_id(self) -> str:
        return (self.peer or {}).get("id", "")

    def _hello(self) -> dict:
        info = self.store.peer_info()
        return {
            "magic": MAGIC,
            "t": "hello",
            "id": info["id"],
            "name": info["name"],
            "platform": info["platform"],
            "public_key": info["public_key"],
            "version": info["version"],
            "nonce": crypto.new_private_key().hex(),
        }

    async def handshake(self, timeout: float = DEFAULT_TIMEOUT) -> dict:
        try:
            return await asyncio.wait_for(self._handshake(), timeout)
        except asyncio.TimeoutError as exc:
            raise HandshakeError("délai de poignée de main dépassé") from exc

    async def _handshake(self) -> dict:
        mine = self._hello()
        await write_message(self.writer, json.dumps(mine).encode())
        raw = await read_message(self.reader)
        try:
            theirs = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise HandshakeError("hello illisible") from exc
        if not isinstance(theirs, dict) or theirs.get("magic") != MAGIC or theirs.get("t") != "hello":
            raise HandshakeError("protocole inconnu")
        for field in ("id", "public_key", "nonce"):
            if not theirs.get(field):
                raise HandshakeError(f"champ hello manquant: {field}")
        if theirs["id"] == self.store.device_id:
            raise HandshakeError("connexion vers soi-même")

        try:
            peer_pub = bytes.fromhex(theirs["public_key"])
            our_nonce = bytes.fromhex(mine["nonce"])
            their_nonce = bytes.fromhex(theirs["nonce"])
        except ValueError as exc:
            raise HandshakeError("hello mal formé") from exc
        if len(peer_pub) != 32:
            raise HandshakeError("clé publique invalide")

        shared = crypto.x25519(self.store.private_key, peer_pub)
        if shared == b"\x00" * 32:
            raise HandshakeError("secret partagé dégénéré")

        transcript = b"".join(sorted([our_nonce, their_nonce]))
        salt = hashlib.sha256(transcript).digest()
        okm = crypto.hkdf(shared, salt, b"orbit-session-v1", 64)
        k_low, k_high = okm[:32], okm[32:]
        # Les clés sont attribuées de façon déterministe : le plus petit id
        # envoie avec k_low, l'autre avec k_high.
        if self.store.device_id < theirs["id"]:
            self._send_key, self._recv_key = k_low, k_high
        else:
            self._send_key, self._recv_key = k_high, k_low

        self.sas = crypto.sas_code(shared, b"orbit-sas-v1" + transcript)
        self.peer = {
            "id": theirs["id"],
            "name": theirs.get("name") or "Appareil",
            "platform": theirs.get("platform") or "unknown",
            "public_key": theirs["public_key"],
            "version": theirs.get("version"),
        }
        self.trusted = self.store.is_trusted(theirs["id"], theirs["public_key"])
        log.info(
            "session ouverte avec %s (%s) — appairé=%s",
            self.peer["name"],
            self.peer["id"][:8],
            self.trusted,
        )
        return dict(self.peer)

    # -- io ---------------------------------------------------------------
    def _nonce(self, counter: int) -> bytes:
        return b"\x00\x00\x00\x00" + counter.to_bytes(8, "big")

    async def send(self, msg: dict) -> None:
        if self._send_key is None:
            raise RuntimeError("canal non établi")
        payload = json.dumps(msg, ensure_ascii=False, separators=(",", ":")).encode()
        async with self._write_lock:
            nonce = self._nonce(self._send_counter)
            self._send_counter += 1
            if len(payload) > LARGE_FRAME:
                # chiffrement hors de la boucle d'événements pour les gros morceaux
                frame = await asyncio.to_thread(
                    crypto.chacha20_poly1305_seal, self._send_key, nonce, payload, b"orbit-frame-v1"
                )
            else:
                frame = crypto.chacha20_poly1305_seal(self._send_key, nonce, payload, b"orbit-frame-v1")
            self.writer.write(struct.pack(">I", 12 + len(frame)) + nonce + frame)
            await self.writer.drain()

    async def recv(self, timeout: float | None = None) -> dict:
        if self._recv_key is None:
            raise RuntimeError("canal non établi")

        async def _recv() -> dict:
            size = struct.unpack(">I", await _read_exact(self.reader, 4))[0]
            if size < 13 or size > MAX_FRAME:
                raise ConnectionError(f"taille de trame invalide: {size}")
            nonce = await _read_exact(self.reader, 12)
            body = await _read_exact(self.reader, size - 12)
            counter = int.from_bytes(nonce[4:], "big")
            if counter != self._recv_counter:
                raise ConnectionError("trame rejouée ou hors séquence")
            try:
                if len(body) > LARGE_FRAME:
                    plain = await asyncio.to_thread(
                        crypto.chacha20_poly1305_open, self._recv_key, nonce, body, b"orbit-frame-v1"
                    )
                else:
                    plain = crypto.chacha20_poly1305_open(
                        self._recv_key, nonce, body, b"orbit-frame-v1"
                    )
            except ValueError as exc:
                raise ConnectionError("trame non authentifiée") from exc
            self._recv_counter += 1
            try:
                return json.loads(plain.decode("utf-8"))
            except (ValueError, UnicodeDecodeError) as exc:
                raise ConnectionError("message illisible") from exc

        if timeout is not None:
            return await asyncio.wait_for(_recv(), timeout)
        return await _recv()

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.writer.close()
            await self.writer.wait_closed()
        except (OSError, ConnectionError, asyncio.CancelledError):
            pass
