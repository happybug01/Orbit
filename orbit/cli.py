"""Ligne de commande d'Orbit."""

from __future__ import annotations

import argparse
import asyncio
import json
import signal
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path
from urllib.parse import quote

from . import crypto
from .config import APP_NAME, VERSION, Store
from .httpserver import HttpApp
from .node import Node, human_size

BANNER = r"""
   ____       _     _ _
  / __ \     | |   (_) |
 | |  | |_ __| |__  _| |_
 | |  | | '__| '_ \| | __|
 | |__| | |  | |_) | | |_
  \____/|_|  |_.__/|_|\__|
"""


# ---------------------------------------------------------------------------
# Client local (l'interface tourne dans le démon)
# ---------------------------------------------------------------------------


class LocalClient:
    def __init__(self, store: Store):
        self.store = store
        self.base = f"http://127.0.0.1:{store.ui_port}"

    def _request(self, path: str, method: str = "GET", body: bytes | None = None,
                 content_type: str = "application/json") -> dict:
        request = urllib.request.Request(
            self.base + path,
            data=body,
            method=method,
            headers={"X-Orbit-Token": self.store.ui_token, "Content-Type": content_type},
        )
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                return json.loads(response.read().decode())
        except urllib.error.HTTPError as exc:
            try:
                return json.loads(exc.read().decode())
            except ValueError:
                return {"ok": False, "error": f"HTTP {exc.code}"}
        except (urllib.error.URLError, ConnectionError, TimeoutError):
            raise SystemExit(
                "Orbit n'est pas démarré. Lance `orbit start` dans un autre terminal."
            )

    def action(self, name: str, **extra) -> dict:
        payload = json.dumps({"action": name, **extra}).encode()
        return self._request("/api/action", "POST", payload)

    def state(self) -> dict:
        return self._request("/api/state")

    def upload(self, path: Path, peer_id: str) -> dict:
        with open(path, "rb") as handle:
            data = handle.read()
        query = f"?name={quote(path.name)}&peer={quote(peer_id)}"
        return self._request(
            "/api/upload" + query, "POST", data, content_type="application/octet-stream"
        )


# ---------------------------------------------------------------------------
# Commandes
# ---------------------------------------------------------------------------


def cmd_start(args) -> int:
    store = Store(args.home)
    store.override(port=args.port, ui_port=args.ui_port, discovery_port=args.discovery_port)
    if args.name:
        store.name = args.name

    async def runner() -> None:
        node = Node(store, host=args.host)
        app = HttpApp(store, node, bind=args.bind)
        await node.start()
        await app.start()
        url = app.ui_url()
        print(BANNER, flush=True)
        print(f"  Orbit {VERSION} · {store.name} · {store.peer_info()['platform']}", flush=True)
        print(f"  Interface : {url}", flush=True)
        print(f"  Invité    : http://{node_host()}:{store.ui_port}/join  (lien généré dans l'application)", flush=True)
        print(f"  Écoute    : TCP {store.port} · découverte UDP {store.discovery_port}", flush=True)
        print("  Ctrl+C pour arrêter.\n", flush=True)
        if not crypto.has_fast_backend():
            print(
                "  Astuce : `pip install cryptography` accélère fortement les transferts "
                "(sans lui, Orbit chiffre en Python pur).\n",
                flush=True,
            )
        if not args.no_browser and store.settings.get("open_ui", True):
            try:
                webbrowser.open(url)
            except Exception:
                pass
        stop = asyncio.Event()

        def _shutdown(*_):
            stop.set()

        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, _shutdown)
            except (NotImplementedError, RuntimeError):
                pass
        try:
            await stop.wait()
        finally:
            print("\nArrêt d'Orbit…")
            await app.stop()
            await node.stop()

    try:
        asyncio.run(runner())
    except KeyboardInterrupt:
        pass
    return 0


def node_host() -> str:
    from .system import primary_ip

    return primary_ip()


def cmd_app(args) -> int:
    from .app import main as app_main

    argv = []
    if getattr(args, "home", None):
        argv += ["--home", args.home]
    if getattr(args, "geometry", None):
        argv += ["--geometry", args.geometry]
    if getattr(args, "dump_geometry", None):
        argv += ["--dump-geometry", args.dump_geometry]
    return app_main(argv)


def cmd_devices(args) -> int:
    client = LocalClient(Store(args.home))
    state = client.state()
    peers = state.get("peers", [])
    print(f"\n  {state['device']['name']} — {state['device'].get('os', '')}")
    print(f"  {'=' * 56}")
    if not peers:
        print("  Aucun appareil connu. Ouvre Orbit sur un autre appareil du même réseau.\n")
        return 0
    for peer in peers:
        status = {
            "connected": "● connecté",
            "available": "◐ détecté",
            "pairing": "◑ appairage",
            "connecting": "◔ connexion",
        }.get(peer["status"], "○ hors ligne")
        battery = (peer.get("battery") or {}).get("percent")
        battery_txt = f"{battery}%" if isinstance(battery, int) else ""
        print(f"  {peer['name'][:24]:<24} {peer['platform']:<8} {status:<12} {battery_txt}")
    print()
    return 0


def cmd_clip(args) -> int:
    client = LocalClient(Store(args.home))
    if args.text:
        result = client.action("clipboard.push", text=" ".join(args.text))
        if result.get("ok"):
            print(f"Envoyé à {result.get('sent', 0)} appareil(s).")
            return 0
        print(f"Échec : {result.get('error')}")
        return 1
    result = client.action("clipboard.copy")
    if result.get("ok"):
        print(result.get("text", ""))
        return 0
    print(f"Échec : {result.get('error')}")
    return 1


def _resolve_peer(client, wanted: str | None) -> dict | None:
    peers = client.state().get("peers", [])
    connected = [p for p in peers if p["status"] == "connected"]
    if not connected:
        print("Aucun appareil connecté.")
        return None
    if not wanted:
        return connected[0]
    wanted_lower = wanted.lower()
    for peer in peers:
        if peer["id"] == wanted or peer["id"].startswith(wanted):
            return peer
    for peer in peers:
        if wanted_lower in peer["name"].lower():
            return peer
    print(f"Appareil introuvable : {wanted}")
    return None


def cmd_send(args) -> int:
    client = LocalClient(Store(args.home))
    peer = _resolve_peer(client, args.to)
    if peer is None:
        return 1
    if peer["status"] != "connected":
        print(f"{peer['name']} n'est pas connecté.")
        return 1
    failures = 0
    for pattern in args.files:
        for path in sorted(Path().glob(pattern)):
            if not path.is_file():
                continue
            result = client.upload(path, peer["id"])
            if result.get("ok"):
                print(f"  {path.name} → {peer['name']} ({human_size(path.stat().st_size)})")
            else:
                failures += 1
                print(f"  {path.name} : échec — {result.get('error')}")
    return 1 if failures else 0


def cmd_notify(args) -> int:
    client = LocalClient(Store(args.home))
    result = client.action("notify.send", title=args.title, body=" ".join(args.body))
    if result.get("ok"):
        print(f"Notification envoyée à {result.get('sent', 0)} appareil(s).")
        return 0
    print(f"Échec : {result.get('error')}")
    return 1


def cmd_handoff(args) -> int:
    client = LocalClient(Store(args.home))
    result = client.action("handoff.send", url=args.url)
    if result.get("ok"):
        print(f"Lien ouvert sur {result.get('sent', 0)} appareil(s).")
        return 0
    print(f"Échec : {result.get('error')}")
    return 1


def cmd_web(args) -> int:
    client = LocalClient(Store(args.home))
    result = client.action("guest.link")
    if result.get("ok"):
        print(result["url"])
        return 0
    print(f"Échec : {result.get('error')}")
    return 1


def cmd_update(args) -> int:
    from .updater import UpdateError, Updater

    store = Store(args.home)
    updater = Updater(store, manifest_url=args.manifest_url, public_key_hex=args.public_key)

    if args.rollback:
        try:
            result = updater.rollback()
        except UpdateError as exc:
            print(f"Retour arrière impossible : {exc}")
            return 1
        print(f"Retour arrière lancé ({result['from']}) ; Orbit redémarre.")
        return 0

    status = updater.status()
    if not status["configured"] and not args.check:
        print("Aucune source de mise à jour configurée.")
        print("Renseigne les réglages update_url et update_public_key (voir docs/UPDATES.md).")
        return 1
    print(f"Version installée : {status['current']} · plateforme {status['platform']}")
    result = updater.check()
    if not result.ok:
        print(f"Vérification impossible : {result.error}")
        return 1
    if not result.available:
        print(f"À jour (dernière version publiée : {result.version}).")
        return 0
    print(f"Mise à jour disponible : {result.version}")
    if result.notes:
        print("\n" + result.notes.strip() + "\n")
    if result.asset:
        print(f"Archive : {result.asset.url} ({human_size(result.asset.size)})")
    if args.check:
        return 0

    def progress(ratio: float, done: int) -> None:
        width = 28
        filled = int(width * ratio)
        print(f"\r  [{'█' * filled}{'·' * (width - filled)}] {ratio * 100:5.1f}%  {human_size(done)}", end="", flush=True)

    try:
        archive = updater.download(result.asset, progress=progress)
        print()
        staged = updater.stage(archive, result.version)
    except UpdateError as exc:
        print(f"\nÉchec : {exc}")
        return 1
    try:
        outcome = updater.install(staged, restart=True, wait_pid=0)
    except UpdateError as exc:
        print(f"Installation impossible : {exc}")
        print(f"L'archive vérifiée reste disponible : {staged}")
        return 1
    print("Installation en attente : ferme Orbit, la nouvelle version prendra sa place.")
    print(f"  cible : {outcome['root']}")
    return 0


def cmd_keygen(args) -> int:
    from . import ed25519

    path = Path(args.out).expanduser() if args.out else Store(args.home).home / "update-keys.json"
    seed, public = ed25519.keypair()
    payload = {
        "seed": seed.hex(),
        "public_key": public.hex(),
        "created_at": time.time(),
        "comment": "clé de signature des manifestes ; ne jamais publier 'seed'",
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass
    print(f"Clé écrite dans {path} (garde-la hors du dépôt).")
    print(f"Clé publique à inscrire dans le client :\n  {public.hex()}")
    return 0


def cmd_release(args) -> int:
    from .updater import UpdateError, build_manifest

    assets_dir = Path(args.assets).expanduser()
    if not assets_dir.is_dir():
        print(f"Dossier d'archives introuvable : {assets_dir}")
        return 1
    archives = sorted(
        p for p in assets_dir.iterdir()
        if p.is_file() and (p.suffix in {".zip"} or p.name.endswith(".tar.gz"))
    )
    if not archives:
        print("Aucune archive à publier (…zip ou …tar.gz).")
        return 1
    seed = None
    if args.key:
        try:
            key_data = json.loads(Path(args.key).expanduser().read_text())
            seed = bytes.fromhex(key_data["seed"])
        except (OSError, ValueError, KeyError) as exc:
            print(f"Clé de signature illisible : {exc}")
            return 1
    elif args.seed:
        seed = bytes.fromhex(args.seed)
    if seed is None:
        print("Signature obligatoire : passe --key ou --seed.")
        return 1
    try:
        manifest = build_manifest(
            version=args.version,
            assets=archives,
            notes=args.notes or "",
            channel=args.channel,
            base_url=args.base_url or "",
            seed=seed,
        )
    except UpdateError as exc:
        print(f"Publication impossible : {exc}")
        return 1
    out = Path(args.out) if args.out else assets_dir / "latest.json"
    out.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Manifeste signé : {out}")
    for key, asset in manifest["assets"].items():
        print(f"  {key:18s} {human_size(asset['size']):>9s}  {asset['sha256'][:16]}…")
    return 0


def cmd_doctor(args) -> int:
    from . import updater

    print()
    print(updater.diagnose(Store(args.home)))
    print()
    return 0


def cmd_screen(args) -> int:
    """Demande un partage d'écran et enregistre les trames reçues."""
    import asyncio
    import time

    from .node import Node

    store = Store(args.home)
    node = Node(store)
    output = Path(args.out) if getattr(args, "out", None) else None

    async def run() -> int:
        await node.start()
        try:
            peers = [p for p in node.peers() if p["status"] == "connected"]
            if not peers:
                await asyncio.sleep(1.5)
                peers = [p for p in node.peers() if p["status"] == "connected"]
            if args.peer:
                needle = args.peer.lower()
                peers = [p for p in peers if needle in p["name"].lower() or p["id"].lower().startswith(needle)]
            if not peers:
                print("Aucun appareil connecté. Appaire-le d'abord avec `orbit devices`.")
                return 1
            target = peers[0]
            await node.request_screen(target["id"], control=args.control)
            print(f"Demande envoyée à {target['name']} ; accepte-la sur l'autre appareil…")
            deadline = time.time() + 120
            while time.time() < deadline and not node.screen_state["active"]:
                if node.screen_state.get("error", "").startswith("demande refusée"):
                    print(node.screen_state["error"])
                    return 1
                await asyncio.sleep(0.3)
            if not node.screen_state["active"]:
                print("Pas de réponse.")
                return 1
            print("Partage accepté. Ctrl-C pour arrêter.")
            end = time.time() + args.seconds if args.seconds else None
            saved = 0
            while end is None or time.time() < end:
                await asyncio.sleep(0.4)
                frame = node.latest_frame()
                if frame and output is not None and saved < 3:
                    output.write_bytes(frame)
                    print(f"  trame enregistrée : {output} ({len(frame) / 1024:.0f} Ko)")
                    saved += 1
                if not node.screen_state["active"]:
                    break
            await node.stop_screen()
            return 0
        finally:
            await node.stop()

    try:
        return asyncio.run(run())
    except KeyboardInterrupt:
        print("\nArrêté.")
        return 0


def cmd_status(args) -> int:
    store = Store(args.home)
    print(f"\n  {APP_NAME} {VERSION}")
    print(f"  Dossier   : {store.home}")
    print(f"  Appareil  : {store.name} ({store.device_id[:12]})")
    print(f"  Empreinte : {store.fingerprint}")
    print(f"  Clé pub   : {store.public_key.hex()[:32]}…")
    print(f"  Appairés  : {len(store.trusted)}")
    for peer_id, info in store.trusted.items():
        print(f"    - {info.get('name')} [{info.get('platform')}] {peer_id[:12]}")
    print(f"  Serveur   : TCP {store.port} · UI {store.ui_port} · UDP {store.discovery_port}\n")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="orbit",
        description="Orbit — presse-papiers, fichiers et continuité entre tous tes appareils.",
    )
    parser.add_argument("--version", action="version", version=f"Orbit {VERSION}")
    parser.add_argument("--home", help="dossier de configuration (défaut : ~/.orbit)")
    sub = parser.add_subparsers(dest="command", required=True)

    start = sub.add_parser("start", help="démarrer Orbit et ouvrir l'interface")
    start.add_argument("--port", type=int, help="port TCP (défaut : 47800)")
    start.add_argument("--ui-port", type=int, help="port de l'interface (défaut : 47802)")
    start.add_argument("--discovery-port", type=int, help="port UDP de découverte (défaut : 47801)")
    start.add_argument("--bind", default="0.0.0.0", help="adresse d'écoute de l'interface")
    start.add_argument("--host", default="0.0.0.0", help="adresse d'écoute du transport")
    start.add_argument("--name", help="nom affiché de cet appareil")
    start.add_argument("--no-browser", action="store_true", help="ne pas ouvrir le navigateur")
    start.set_defaults(func=cmd_start)

    app = sub.add_parser("app", help="ouvrir l'application de bureau (fenêtre native)")
    app.add_argument("--geometry", help="taille de la fenêtre, ex. 1020x680")
    app.add_argument("--dump-geometry", help=argparse.SUPPRESS)
    app.set_defaults(func=cmd_app)

    devices = sub.add_parser("devices", help="lister les appareils")
    devices.set_defaults(func=cmd_devices)

    clip = sub.add_parser("clip", help="envoyer un texte, ou lire le presse-papiers")
    clip.add_argument("text", nargs="*", help="texte à envoyer (sinon lecture)")
    clip.set_defaults(func=cmd_clip)

    send = sub.add_parser("send", help="envoyer des fichiers")
    send.add_argument("files", nargs="+", help="chemins ou motifs (ex. *.pdf)")
    send.add_argument("--to", help="nom de l'appareil destinataire")
    send.set_defaults(func=cmd_send)

    notify = sub.add_parser("notify", help="envoyer une notification")
    notify.add_argument("title")
    notify.add_argument("body", nargs="*")
    notify.set_defaults(func=cmd_notify)

    handoff = sub.add_parser("handoff", help="ouvrir un lien sur un autre appareil")
    handoff.add_argument("url")
    handoff.set_defaults(func=cmd_handoff)

    update = sub.add_parser("update", help="vérifier et installer une mise à jour")
    update.add_argument("--check", action="store_true", help="vérifier seulement")
    update.add_argument("--rollback", action="store_true", help="revenir à la version précédente")
    update.add_argument("--manifest-url", help="URL du manifeste (sinon réglage update_url)")
    update.add_argument("--public-key", help="clé publique Ed25519 (hexadécimal)")
    update.set_defaults(func=cmd_update)

    keygen = sub.add_parser("keygen", help="créer la paire de clés de publication")
    keygen.add_argument("--out", help="fichier de sortie (défaut : ~/.orbit/update-keys.json)")
    keygen.set_defaults(func=cmd_keygen)

    release = sub.add_parser("release", help="signer un manifeste de publication")
    release.add_argument("--version", required=True)
    release.add_argument("--assets", default="dist", help="dossier contenant les archives")
    release.add_argument("--notes", default="", help="notes de version")
    release.add_argument("--channel", default="stable")
    release.add_argument("--base-url", default="", help="préfixe des URL d'archives")
    release.add_argument("--out", help="chemin du manifeste (défaut : <assets>/latest.json)")
    release.add_argument("--key", help="fichier de clé produit par keygen")
    release.add_argument("--seed", help="graine Ed25519 en hexadécimal (déconseillé)")
    release.set_defaults(func=cmd_release)

    screen_parser = sub.add_parser("screen", help="demander l'écran d'un appareil appairé")
    screen_parser.add_argument("--peer", help="nom (ou début d'identifiant) de l'appareil")
    screen_parser.add_argument("--control", action="store_true", help="demander aussi le contrôle")
    screen_parser.add_argument("--seconds", type=float, default=0.0,
                               help="durée d'observation (0 = jusqu'à Ctrl-C)")
    screen_parser.add_argument("--out", help="enregistrer une trame PNG à ce chemin")
    screen_parser.set_defaults(func=cmd_screen)

    web = sub.add_parser("web", help="créer un lien invité (navigateur, sans installation)")
    web.set_defaults(func=cmd_web)

    doctor = sub.add_parser("doctor", help="diagnostic du système et des mises à jour")
    doctor.set_defaults(func=cmd_doctor)

    status = sub.add_parser("status", help="identité, ports et appairages")
    status.set_defaults(func=cmd_status)

    return parser


def main(argv: list[str] | None = None) -> int:
    from .updater import maybe_run_helper

    argv = list(sys.argv[1:] if argv is None else argv)
    if "--audio-capture" in argv:
        from . import audio_native

        return audio_native.main(argv)
    maybe_run_helper(argv)
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except SystemExit as exc:
        if isinstance(exc.code, str):
            print(exc.code)
            return 1
        raise


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
