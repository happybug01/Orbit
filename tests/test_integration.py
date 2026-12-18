"""Test de bout en bout : deux nœuds Orbit se parlent vraiment.

Ce test couvre le chemin complet : connexion TCP, poignée de main chiffrée,
code d'appairage identique des deux côtés, presse-papiers, transfert de fichier
avec vérification d'empreinte, notifications, et API HTTP de l'interface.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from orbit.config import Store
from orbit.httpserver import HttpApp
from orbit.node import Node


def free_port(kind: int = socket.SOCK_STREAM) -> int:
    with socket.socket(socket.AF_INET, kind) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def wait_until(predicate, timeout: float = 12.0, interval: float = 0.04, label: str = "condition"):
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        value = predicate()
        if asyncio.iscoroutine(value):
            value = await value
        if value:
            return value
        await asyncio.sleep(interval)
    raise AssertionError(f"délai dépassé en attendant : {label}")


class TwoNodesTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.clipboard: list[str] = []
        self.notifications: list[tuple[str, str]] = []
        self.opened: list[str] = []
        self.typed: list[str] = []

        self.patches = [
            mock.patch("orbit.system.clipboard_get_text", return_value=None),
            mock.patch("orbit.system.clipboard_set_text", side_effect=self._record_clipboard),
            mock.patch("orbit.system.notify", side_effect=lambda t, b: self.notifications.append((t, b))),
            mock.patch("orbit.system.open_url", side_effect=lambda url: self.opened.append(url) or True),
            mock.patch("orbit.system.type_text", side_effect=lambda text: self.typed.append(text) or True),
            mock.patch("orbit.system.press_key", return_value=True),
            # Les tests doivent être isolés des téléphones/émulateurs du poste.
            mock.patch("orbit.android.devices", return_value=[]),
            mock.patch("orbit.android.mdns_services", return_value=[]),
        ]
        for patch in self.patches:
            patch.start()

        self.store_a = Store(root / "a")
        self.store_b = Store(root / "b")
        self.store_a.override(port=free_port(), ui_port=free_port(), discovery_port=free_port(socket.SOCK_DGRAM))
        self.store_b.override(port=free_port(), ui_port=free_port(), discovery_port=free_port(socket.SOCK_DGRAM))
        self.store_a.update_settings({"receive_dir": str(root / "recv-a")})
        self.store_b.update_settings({"receive_dir": str(root / "recv-b")})
        self.store_a.name = "Alpha"
        self.store_b.name = "Bravo"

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

    def _record_clipboard(self, text: str) -> bool:
        self.clipboard.append(text)
        return True

    # ------------------------------------------------------------------
    async def _pair(self):
        result = await self.node_a.connect("127.0.0.1", self.store_b.port)
        self.assertTrue(result["ok"], result)
        a_id, b_id = self.store_a.device_id, self.store_b.device_id
        await wait_until(
            lambda: a_id in self.node_b.pending and b_id in self.node_a.pending,
            label="demandes d'appairage",
        )
        sas_a = self.node_a.pending[b_id].sas
        sas_b = self.node_b.pending[a_id].sas
        self.assertEqual(sas_a, sas_b, "le code affiché doit être identique des deux côtés")
        self.assertEqual(len(sas_a), 6)
        confirmation = await self.node_b.confirm_pairing(a_id, True)
        self.assertTrue(confirmation["ok"], confirmation)
        await wait_until(
            lambda: b_id in self.node_a.sessions and a_id in self.node_b.sessions,
            label="sessions établies",
        )
        self.assertTrue(self.store_a.is_trusted(b_id))
        self.assertTrue(self.store_b.is_trusted(a_id))
        return a_id, b_id, sas_a

    # ------------------------------------------------------------------
    async def test_full_flow(self):
        a_id, b_id, sas = await self._pair()
        self.assertTrue(a_id != b_id)

        # --- presse-papiers universel ------------------------------------
        result = await self.node_a.push_clipboard("Bonjour depuis Alpha ✓")
        self.assertTrue(result["ok"])
        self.assertEqual(result["sent"], 1)
        await wait_until(lambda: "Bonjour depuis Alpha ✓" in self.clipboard, label="presse-papiers reçu")

        # retour Bravo -> Alpha dans l'autre sens
        await self.node_b.push_clipboard("réponse de Bravo")
        await wait_until(lambda: "réponse de Bravo" in self.clipboard, label="presse-papiers retour")

        # --- transfert de fichier ---------------------------------------
        payload = os.urandom(420_000)
        source = Path(self.tmp.name) / "clip vidéo.bin"
        source.write_bytes(payload)
        sent = await self.node_a.send_file(b_id, path=source)
        self.assertTrue(sent["ok"], sent)
        await wait_until(
            lambda: any(
                t["direction"] == "in" and t["status"] == "done" for t in self.node_b.transfers.values()
            ),
            label="fichier reçu",
        )
        incoming = [t for t in self.node_b.transfers.values() if t["direction"] == "in"][0]
        received = Path(incoming["path"])
        self.assertTrue(received.is_file())
        self.assertEqual(received.read_bytes(), payload, "le fichier reçu doit être identique à l'octet")
        self.assertEqual(incoming["size"], len(payload))
        self.assertEqual(incoming["name"], "clip vidéo.bin")

        # --- notification, handoff, clavier ------------------------------
        await self.node_a.send_notification("Réunion dans 5 min", "Salle 3")
        await wait_until(lambda: any("Réunion dans 5 min" in t for t, _ in self.notifications), label="notification")
        await self.node_a.send_handoff("https://example.com/article")
        await wait_until(lambda: self.opened == ["https://example.com/article"], label="handoff")
        await self.node_a.remote_type(b_id, "texte tapé à distance")
        await wait_until(lambda: self.typed == ["texte tapé à distance"], label="clavier distant")

        # --- état de l'API ----------------------------------------------
        state = self.http.public_state()
        self.assertEqual(state["device"]["name"], "Alpha")
        self.assertEqual(len(state["peers"]), 1)
        self.assertEqual(state["peers"][0]["status"], "connected")
        self.assertEqual(state["peers"][0]["name"], "Bravo")
        self.assertTrue(state["device"]["fingerprint"])

        # --- HTTP : authentification ------------------------------------
        status, body = await self._get("/api/state")
        self.assertEqual(status, 401)
        status, body = await self._get(f"/api/state?t={self.store_a.ui_token}")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["device"]["name"], "Alpha")

        # --- HTTP : page et action --------------------------------------
        status, body = await self._get(f"/?t={self.store_a.ui_token}")
        self.assertEqual(status, 200)
        self.assertIn("Orbit", body.decode())
        status, body = await self._post_json(
            "/api/action", {"action": "clipboard.push", "text": "envoyé depuis l'interface"}
        )
        self.assertTrue(json.loads(body)["ok"])
        await wait_until(lambda: "envoyé depuis l'interface" in self.clipboard, label="clipboard via HTTP")

        # --- invité web --------------------------------------------------
        status, body = await self._post_json("/api/action", {"action": "guest.link"})
        guest = json.loads(body)
        self.assertTrue(guest["url"].startswith("http://"))
        token = guest["token"]
        status, body = await self._get(f"/join?t={token}")
        self.assertEqual(status, 200)
        self.assertIn("Invité", body.decode())
        status, body = await self._post_raw(
            f"/api/guest/text?t={token}", b"texte d'un telephone", "text/plain"
        )
        self.assertTrue(json.loads(body)["ok"])
        await wait_until(lambda: "texte d'un telephone" in self.clipboard, label="texte invité")
        status, body = await self._get(f"/api/guest/state?t={token}")
        self.assertEqual(status, 200)
        # jeton invité ne doit pas donner accès aux actions d'administration
        status, body = await self._post_json(
            "/api/action", {"action": "peer.forget", "peer": b_id}, token=token
        )
        self.assertEqual(status, 403)

        # --- oubli d'un appareil -----------------------------------------
        forgotten = await self.node_a.forget_peer(b_id)
        self.assertTrue(forgotten["ok"])
        self.assertFalse(self.store_a.is_trusted(b_id))
        await wait_until(lambda: b_id not in self.node_a.sessions, label="session fermée")

    async def test_untrusted_peer_cannot_use_features(self):
        result = await self.node_a.connect("127.0.0.1", self.store_b.port)
        self.assertTrue(result["ok"])
        b_id = self.store_b.device_id
        await wait_until(lambda: b_id in self.node_a.pending, label="appairage en attente")
        refused = await self.node_a.confirm_pairing(b_id, False)
        self.assertTrue(refused["ok"])
        await wait_until(lambda: b_id not in self.node_a.pending, label="appairage annulé")
        denied = await self.node_a.push_clipboard("interdit")
        self.assertEqual(denied["sent"], 0)

    async def test_clipboard_toggle(self):
        a_id, b_id, _ = await self._pair()
        await self.node_a.update_settings({"clipboard_sync": False})
        result = await self.node_a.push_clipboard("ne doit pas passer")
        self.assertEqual(result["sent"], 1)  # l'envoi explicite reste possible
        await self.node_a.update_settings({"clipboard_sync": True})
        self.assertTrue(self.store_a.settings["clipboard_sync"])

    # ------------------------------------------------------------------
    async def _get(self, path: str):
        def run():
            url = f"http://127.0.0.1:{self.http.port}{path}"
            try:
                with urllib.request.urlopen(url, timeout=10) as response:
                    return response.status, response.read()
            except urllib.error.HTTPError as exc:
                return exc.code, exc.read()

        return await asyncio.to_thread(run)

    async def _post_json(self, path: str, payload: dict, token: str | None = None):
        def run():
            url = f"http://127.0.0.1:{self.http.port}{path}"
            data = json.dumps(payload).encode()
            request = urllib.request.Request(
                url,
                data=data,
                method="POST",
                headers={
                    "Content-Type": "application/json",
                    "X-Orbit-Token": token or self.store_a.ui_token,
                },
            )
            try:
                with urllib.request.urlopen(request, timeout=10) as response:
                    return response.status, response.read()
            except urllib.error.HTTPError as exc:
                return exc.code, exc.read()

        return await asyncio.to_thread(run)

    async def _post_raw(self, path: str, body: bytes, content_type: str):
        def run():
            url = f"http://127.0.0.1:{self.http.port}{path}"
            request = urllib.request.Request(
                url, data=body, method="POST", headers={"Content-Type": content_type}
            )
            try:
                with urllib.request.urlopen(request, timeout=10) as response:
                    return response.status, response.read()
            except urllib.error.HTTPError as exc:
                return exc.code, exc.read()

        return await asyncio.to_thread(run)


if __name__ == "__main__":
    unittest.main()
