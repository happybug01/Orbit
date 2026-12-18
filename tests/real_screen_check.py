"""Vérification réelle : capture d'écran + contrôle, entre deux nœuds Orbit.

Le nœud A partage son écran pour de vrai (screencapture) ; le nœud B reçoit les
trames par le canal chiffré et envoie un mouvement de souris, qui est réellement
injecté (CoreGraphics). On relit la position du pointeur pour le prouver.
"""

from __future__ import annotations

import asyncio
import ctypes
import socket
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from orbit import audio, screen  # noqa: E402
from orbit.config import Store  # noqa: E402
from orbit.node import Node  # noqa: E402


def free_port(kind: int = socket.SOCK_STREAM) -> int:
    with socket.socket(socket.AF_INET, kind) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def wait_until(predicate, timeout: float = 30.0, label: str = "condition"):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = predicate()
        if asyncio.iscoroutine(value):
            value = await value
        if value:
            return value
        await asyncio.sleep(0.05)
    raise AssertionError(f"délai dépassé : {label}")


class CGPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


def pointer() -> tuple[float, float]:
    cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
    cg.CGEventCreate.restype = ctypes.c_void_p
    cg.CGEventCreate.argtypes = [ctypes.c_void_p]
    cg.CGEventGetLocation.restype = CGPoint
    cg.CGEventGetLocation.argtypes = [ctypes.c_void_p]
    event = cg.CGEventCreate(None)
    point = cg.CGEventGetLocation(event)
    return point.x, point.y


class CollectPlayer:
    """Lecteur de test : garde les morceaux au lieu de les jouer."""

    received: list[bytes] = []

    def __init__(self, max_queue: int = 3):
        self.error = ""

    def push(self, data: bytes) -> None:
        CollectPlayer.received.append(data)

    def close(self) -> None:
        pass

    def summary(self) -> dict:
        return {"played": len(CollectPlayer.received), "dropped": 0, "error": "", "queued": 0}


async def main() -> int:
    root = Path(tempfile.mkdtemp(prefix="orbit-real-"))
    store_a = Store(root / "a")
    store_b = Store(root / "b")
    store_a.override(port=free_port(), ui_port=free_port(), discovery_port=free_port(socket.SOCK_DGRAM))
    store_b.override(port=free_port(), ui_port=free_port(), discovery_port=free_port(socket.SOCK_DGRAM))
    store_a.name = "Hôte réel"
    store_b.name = "Spectateur réel"
    store_a.update_settings({"allow_screen_share": True, "allow_remote_control": True,
                             "screen_max_width": 900, "screen_fps": 2.0})

    print("capture annoncée :", screen.available())
    import orbit.node as node_module

    RealPlayer = audio.Player
    node_module.audio.Player = CollectPlayer  # type: ignore[assignment]
    CollectPlayer.received = []

    node_a = Node(store_a, host="127.0.0.1", discovery_targets=[])
    node_b = Node(store_b, host="127.0.0.1", discovery_targets=[])
    await node_a.start()
    await node_b.start()
    try:
        connected = await node_a.connect("127.0.0.1", store_b.port)
        assert connected["ok"], connected
        a_id, b_id = store_a.device_id, store_b.device_id
        await wait_until(lambda: a_id in node_b.pending and b_id in node_a.pending, label="appairage")
        await node_b.confirm_pairing(a_id, True)
        await wait_until(lambda: b_id in node_a.sessions and a_id in node_b.sessions, label="sessions")
        print("appairés :", store_a.name, "(A) et", store_b.name, "(B)")

        await node_b.request_screen(a_id, control=True, with_audio=True)
        await wait_until(lambda: node_a.screen_state["pending"], label="demande")
        answer = await node_a.answer_screen(True, control=True, with_audio=True)
        print("accord donné :", answer)

        await wait_until(lambda: node_b.screen_state["received"] >= 2, timeout=40, label="deux trames")
        state = node_b.screen_state
        frame = node_b.latest_frame()
        print(f"trames reçues : {state['received']} · {state['width']}×{state['height']} "
              f"· {len(frame) / 1024:.0f} Ko · {state['fps']} im/s · contrôle={state['control']}")
        png = screen._png_size(frame or b"")
        print("trame PNG valide :", png)
        Path("/tmp/orbit-real-frame.png").write_bytes(frame or b"")

        # --- son : capture réelle, morceaux reçus ------------------------
        await wait_until(lambda: node_b.screen_state["audio_chunks"] >= 2, timeout=25, label="morceaux audio")
        chunks = list(CollectPlayer.received)
        durations = [audio.wav_duration(c) for c in chunks[:3]]
        print(f"son : {len(chunks)} morceaux reçus, durées {[round(d, 2) for d in durations]} s")
        sound_ok = bool(chunks) and all(d > 0 for d in durations)

        # lecture réelle d'un silence (prouve le lecteur sans faire de bruit)
        player = RealPlayer()
        player.push(audio.to_wav(b"\x00\x00" * 4800))
        for _ in range(40):
            await asyncio.sleep(0.1)
            if player.played:
                break
        print("lecture :", "OK" if player.played else f"ÉCHEC ({player.error})")
        player.close()
        sound_ok = sound_ok and bool(player.played)

        before = pointer()
        await node_b.send_control("move", {"x": 0.5, "y": 0.5})
        await asyncio.sleep(0.35)
        after = pointer()
        info = screen.display_info()
        expected = (info["points_w"] * 0.5, info["points_h"] * 0.5)
        print(f"pointeur avant {before} → après {after} (attendu ≈ {expected})")
        moved = abs(after[0] - expected[0]) < 6 and abs(after[1] - expected[1]) < 6
        print("contrôle réel :", "OK" if moved else "ÉCHEC")

        await node_b.stop_screen()
        await wait_until(lambda: not node_a.screen_state["active"], label="arrêt")
        print("partage arrêté proprement")
        return 0 if (png and moved and sound_ok) else 1
    finally:
        await node_a.stop()
        await node_b.stop()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
