"""Système de mise à jour d'Orbit : manifeste signé, installation, retour arrière.

Principe de confiance
---------------------
Le client ne fait jamais confiance au réseau. Un manifeste n'est accepté que si
sa signature Ed25519 correspond à la clé publique de publication, et l'archive
n'est installée que si son SHA-256 correspond à celui du manifeste signé. Sans
les deux, rien n'est écrit dans le dossier de l'application.

Déroulé
-------
1. ``check()``   : lit le manifeste (HTTPS), vérifie la signature, compare les versions.
2. ``download()``: télécharge dans ``~/.orbit/updates``, vérifie le SHA-256 en flux.
3. ``stage()``   : extrait l'archive (en refusant les chemins qui sortent du dossier).
4. ``install()`` : lance un petit assistant qui attend la fermeture d'Orbit,
   met l'ancienne version de côté, installe la nouvelle et relance.

L'assistant est Orbit lui-même, rappelé avec ``--apply-update`` : aucun script
shell, donc le même code fonctionne sur macOS, Windows et Linux.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from . import config, ed25519

IS_MAC = sys.platform == "darwin"
IS_WIN = os.name == "nt"
MANIFEST_SCHEMA = 1
MAX_MANIFEST_BYTES = 512 * 1024
CHUNK = 256 * 1024


class UpdateError(Exception):
    """Erreur de mise à jour, toujours accompagnée d'un message lisible."""


# ---------------------------------------------------------------------------
# Versions
# ---------------------------------------------------------------------------


def parse_version(text: str) -> tuple[int, ...]:
    """``"1.2.3-rc1"`` → ``(1, 2, 3, 0)`` ; ``"1.2.3"`` → ``(1, 2, 3, 1)``."""
    if not text:
        raise UpdateError("version vide")
    core, _, prerelease = text.strip().lstrip("v").partition("-")
    numbers: list[int] = []
    for part in core.split("."):
        digits = "".join(ch for ch in part if ch.isdigit())
        if not digits:
            raise UpdateError(f"version invalide : {text!r}")
        numbers.append(int(digits))
    while len(numbers) < 3:
        numbers.append(0)
    # une version finale est plus récente que la même en pré-version
    numbers.append(0 if prerelease else 1)
    return tuple(numbers[:4])


def is_newer(remote: str, current: str) -> bool:
    return parse_version(remote) > parse_version(current)


# ---------------------------------------------------------------------------
# Manifeste
# ---------------------------------------------------------------------------


def canonical_bytes(payload: dict) -> bytes:
    """Représentation stable : même signature quel que soit le formatage JSON."""
    body = {key: value for key, value in payload.items() if key != "signature"}
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def sign_manifest(payload: dict, seed: bytes) -> dict:
    signed = dict(payload)
    signed["signature"] = base64.b64encode(ed25519.sign(seed, canonical_bytes(payload))).decode()
    return signed


def verify_manifest(payload: dict, public_key: bytes) -> bool:
    signature = payload.get("signature")
    if not isinstance(signature, str):
        return False
    try:
        raw = base64.b64decode(signature, validate=True)
    except (ValueError, TypeError):
        return False
    return ed25519.verify(public_key, raw, canonical_bytes(payload))


def platform_key() -> str:
    """Nom de l'archive correspondant à cette machine."""
    system = "macos" if IS_MAC else ("windows" if IS_WIN else "linux")
    machine = platform.machine().lower()
    if system == "macos":
        return "macos-universal"
    if machine in {"arm64", "aarch64"}:
        return f"{system}-arm64"
    return f"{system}-x64"


@dataclass
class Asset:
    key: str
    url: str
    sha256: str
    size: int = 0
    kind: str = "zip"


@dataclass
class CheckResult:
    ok: bool
    available: bool = False
    version: str = ""
    current: str = ""
    notes: str = ""
    released_at: float = 0
    asset: Asset | None = None
    error: str = ""
    manifest_url: str = ""
    extra: dict = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Mise à jour
# ---------------------------------------------------------------------------


class Updater:
    def __init__(self, store, manifest_url: str | None = None, public_key_hex: str | None = None,
                 timeout: float = 12.0):
        self.store = store
        self.settings = store.settings
        self.manifest_url = (manifest_url or str(self.settings.get("update_url") or "")).strip()
        key_hex = (public_key_hex or str(self.settings.get("update_public_key") or "")).strip()
        if not key_hex:
            # Repli sur la clé embarquée dans la compilation : un utilisateur qui
            # a effacé le réglage garde la vérification des signatures.
            key_hex = str(getattr(config, "UPDATE_PUBLIC_KEY", "") or "").strip()
        try:
            self.public_key = bytes.fromhex(key_hex) if key_hex else b""
        except ValueError:
            self.public_key = b""
        self.timeout = timeout
        self.root = Path(store.home) / "updates"
        self.root.mkdir(parents=True, exist_ok=True)
        self.state_path = self.root / "state.json"
        self.state = self._load_state()

    # -- état ------------------------------------------------------------
    def _load_state(self) -> dict:
        try:
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"last_check": 0, "history": []}

    def _save_state(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.state_path)

    def configured(self) -> bool:
        return bool(self.manifest_url and len(self.public_key) == 32)

    # -- 1. vérification --------------------------------------------------
    def check(self) -> CheckResult:
        current = _current_version()
        if not self.manifest_url:
            return CheckResult(ok=False, current=current, error="aucune source de mise à jour configurée")
        if len(self.public_key) != 32:
            return CheckResult(ok=False, current=current, error="clé publique de mise à jour absente ou invalide")
        try:
            raw = self._fetch(self.manifest_url)
        except UpdateError as exc:
            return CheckResult(ok=False, current=current, error=str(exc))
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return CheckResult(ok=False, current=current, error="manifeste illisible")
        if not isinstance(payload, dict):
            return CheckResult(ok=False, current=current, error="manifeste invalide")
        if payload.get("schema") != MANIFEST_SCHEMA:
            return CheckResult(ok=False, current=current, error="schéma de manifeste inconnu")
        if not verify_manifest(payload, self.public_key):
            return CheckResult(
                ok=False,
                current=current,
                error="signature du manifeste invalide : mise à jour refusée",
                manifest_url=self.manifest_url,
            )
        version = str(payload.get("version") or "")
        try:
            newer = is_newer(version, current)
        except UpdateError as exc:
            return CheckResult(ok=False, current=current, error=str(exc))
        assets = payload.get("assets") or {}
        key = platform_key()
        asset_data = assets.get(key) or next(
            (assets[k] for k in assets if k.startswith(key.split("-")[0])), None
        )
        asset = None
        if isinstance(asset_data, dict) and asset_data.get("url"):
            asset = Asset(
                key=key,
                url=str(asset_data["url"]),
                sha256=str(asset_data.get("sha256") or "").lower(),
                size=int(asset_data.get("size") or 0),
                kind=str(asset_data.get("kind") or "zip"),
            )
        result = CheckResult(
            ok=True,
            available=newer and asset is not None,
            version=version,
            current=current,
            notes=str(payload.get("notes") or ""),
            released_at=float(payload.get("released_at") or 0),
            asset=asset,
            manifest_url=self.manifest_url,
        )
        self.state["last_check"] = time.time()
        if newer:
            self.state["available"] = {
                "version": version,
                "notes": result.notes,
                "checked_at": time.time(),
            }
        self._save_state()
        return result

    def _fetch(self, url: str) -> bytes:
        scheme = urllib.parse.urlparse(url).scheme.lower()
        if scheme == "file":
            path = Path(urllib.request.url2pathname(urllib.parse.urlparse(url).path))
            try:
                return path.read_bytes()[:MAX_MANIFEST_BYTES]
            except OSError as exc:
                raise UpdateError(f"manifeste introuvable : {exc}") from exc
        if scheme not in {"http", "https"}:
            raise UpdateError(f"schéma d'URL non supporté : {scheme or 'aucun'}")
        request = urllib.request.Request(url, headers={"User-Agent": f"Orbit/{_current_version()}"})
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return response.read(MAX_MANIFEST_BYTES)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise UpdateError(f"source injoignable : {exc}") from exc

    # -- 2. téléchargement ------------------------------------------------
    def download(self, asset: Asset, progress=None) -> Path:
        if not asset.sha256 or len(asset.sha256) != 64:
            raise UpdateError("empreinte manquante dans le manifeste")
        suffix = ".tar.gz" if asset.kind == "tar.gz" else ".zip"
        target = self.root / "downloads" / f"orbit-{asset.sha256[:12]}{suffix}"
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() and self._sha256(target) == asset.sha256:
            if progress:
                progress(1.0, asset.size)
            return target
        scheme = urllib.parse.urlparse(asset.url).scheme.lower()
        if scheme == "file":
            source = Path(urllib.request.url2pathname(urllib.parse.urlparse(asset.url).path))
            if not source.is_file():
                raise UpdateError("archive introuvable")
            shutil.copyfile(source, target)
            done = total = target.stat().st_size
            if progress:
                progress(1.0, done)
        elif scheme in {"http", "https"}:
            request = urllib.request.Request(asset.url, headers={"User-Agent": f"Orbit/{_current_version()}"})
            digest = hashlib.sha256()
            done = 0
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response, open(target, "wb") as handle:
                    total = int(response.headers.get("Content-Length") or asset.size or 0)
                    while True:
                        chunk = response.read(CHUNK)
                        if not chunk:
                            break
                        handle.write(chunk)
                        digest.update(chunk)
                        done += len(chunk)
                        if progress:
                            progress(done / total if total else 0.0, done)
            except (urllib.error.URLError, OSError) as exc:
                target.unlink(missing_ok=True)
                raise UpdateError(f"téléchargement interrompu : {exc}") from exc
            if digest.hexdigest() != asset.sha256:
                target.unlink(missing_ok=True)
                raise UpdateError("empreinte de l'archive invalide : installation refusée")
            return target
        else:
            raise UpdateError(f"schéma d'URL non supporté : {scheme or 'aucun'}")

        if self._sha256(target) != asset.sha256:
            target.unlink(missing_ok=True)
            raise UpdateError("empreinte de l'archive invalide : installation refusée")
        return target

    @staticmethod
    def _sha256(path: Path) -> str:
        digest = hashlib.sha256()
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(CHUNK), b""):
                digest.update(chunk)
        return digest.hexdigest()

    # -- 3. extraction ----------------------------------------------------
    def stage(self, archive: Path, version: str) -> Path:
        target = self.root / "staging" / version
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
        target.mkdir(parents=True, exist_ok=True)
        try:
            if archive.suffix == ".zip" or archive.name.endswith(".zip"):
                _safe_extract_zip(archive, target)
            else:
                _safe_extract_tar(archive, target)
        except (OSError, zipfile.BadZipFile, tarfile.TarError) as exc:
            shutil.rmtree(target, ignore_errors=True)
            raise UpdateError(f"archive illisible : {exc}") from exc
        self._check_payload(target)
        return target

    @staticmethod
    def _check_payload(target: Path) -> None:
        entries = [p for p in target.iterdir() if not p.name.startswith(".")]
        if len(entries) == 1 and entries[0].is_dir():
            entries = list(entries[0].iterdir())
        if not entries:
            raise UpdateError("archive vide")

    # -- 4. installation --------------------------------------------------
    def install(self, staged: Path, restart: bool = True, wait_pid: int | None = None) -> dict:
        root = install_root()
        if root is None:
            raise UpdateError(
                "Orbit n'est pas lancé depuis une application empaquetée : "
                "mets à jour avec `pip install --upgrade` ou remplace le dossier à la main."
            )
        payload = self._payload_item(staged, root)
        if payload is None:
            raise UpdateError("l'archive ne contient pas l'application attendue")
        command = _helper_command(
            [
                "--apply-update",
                str(payload),
                str(root),
                str(wait_pid if wait_pid is not None else os.getpid()),
                "--relaunch" if restart else "--no-relaunch",
            ]
        )
        try:
            subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                cwd=str(self.root),
            )
        except OSError as exc:
            raise UpdateError(f"impossible de lancer l'assistant : {exc}") from exc
        self.state.setdefault("history", []).append(
            {"version": staged.name, "at": time.time(), "action": "install"}
        )
        self.state.pop("available", None)
        self._save_state()
        return {"ok": True, "root": str(root), "payload": str(payload)}

    def _payload_item(self, staged: Path, root: Path) -> Path | None:
        entries = [p for p in staged.iterdir() if not p.name.startswith(".")]
        if len(entries) == 1:
            entries = [entries[0]]
        if root.suffix == ".app":
            for entry in entries:
                if entry.suffix == ".app":
                    return entry
            return None
        for entry in entries:
            if entry.is_dir() or entry.is_file():
                if entry.name in {"Orbit", "Orbit.exe"} or entry.is_dir():
                    return entry
        return entries[0] if entries else None

    def rollback(self) -> dict:
        backup = self.root / "backup"
        candidates = sorted(backup.glob("*"), key=lambda p: p.stat().st_mtime, reverse=True) if backup.exists() else []
        if not candidates:
            raise UpdateError("aucune sauvegarde disponible")
        latest = candidates[0]
        item = next((p for p in latest.iterdir() if not p.name.startswith(".")), None)
        root = install_root()
        if item is None or root is None:
            raise UpdateError("sauvegarde inutilisable")
        command = _helper_command(["--apply-update", str(item), str(root), "0", "--relaunch"])
        subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
        return {"ok": True, "from": str(item), "root": str(root)}

    # -- divers -----------------------------------------------------------
    def status(self) -> dict:
        return {
            "configured": self.configured(),
            "manifest_url": self.manifest_url,
            "current": _current_version(),
            "platform": platform_key(),
            "last_check": self.state.get("last_check", 0),
            "available": self.state.get("available"),
            "history": self.state.get("history", [])[-5:],
        }


# ---------------------------------------------------------------------------
# Assistant d'installation (relancé avec --apply-update)
# ---------------------------------------------------------------------------


def install_root() -> Path | None:
    if not getattr(sys, "frozen", False):
        return None
    executable = Path(sys.executable).resolve()
    if IS_MAC:
        parts = executable.parts
        if ".app" in executable.name or "Contents" in parts:
            for parent in executable.parents:
                if parent.suffix == ".app":
                    return parent
    return executable.parent


def _helper_command(args: list[str]) -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, *args]
    return [sys.executable, "-m", "orbit", *args]


def _process_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def wait_for_exit(pid: int, timeout: float = 120.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not _process_alive(pid):
            return True
        time.sleep(0.25)
    return not _process_alive(pid)


def apply_update(
    payload: Path,
    target: Path,
    wait_pid: int,
    relaunch: bool = True,
    backup_root: Path | None = None,
) -> int:
    """Remplace ``target`` par ``payload`` après la fermeture du processus parent."""
    wait_for_exit(wait_pid)
    if not payload.exists():
        return 3
    backup_root = backup_root or config.default_home() / "updates" / "backup"
    backup = backup_root / time.strftime("%Y%m%d-%H%M%S")
    backup.mkdir(parents=True, exist_ok=True)
    previous = backup / target.name
    moved = False
    try:
        if target.exists():
            shutil.move(str(target), str(previous))
            moved = True
        target.parent.mkdir(parents=True, exist_ok=True)
        if payload.is_dir():
            shutil.copytree(payload, target, symlinks=True)
        else:
            shutil.copy2(payload, target)
            if not IS_WIN:
                target.chmod(0o755)
    except OSError:
        # Copie interrompue : on efface la cible partielle avant de remettre la
        # version précédente, sinon le bundle resterait à moitié remplacé.
        if target.is_dir() and not target.is_symlink():
            shutil.rmtree(target, ignore_errors=True)
        else:
            target.unlink(missing_ok=True)
        if moved and previous.exists():
            shutil.move(str(previous), str(target))
        return 4
    if relaunch:
        _relaunch(target)
    return 0


def _relaunch(target: Path) -> None:
    try:
        if IS_MAC and target.suffix == ".app":
            subprocess.Popen(["open", "-n", str(target)], start_new_session=True)
        elif target.is_dir():
            executable = target / ("Orbit.exe" if IS_WIN else "Orbit")
            if executable.exists():
                subprocess.Popen([str(executable)], start_new_session=True, cwd=str(target))
        elif target.is_file():
            subprocess.Popen([str(target)], start_new_session=True, cwd=str(target.parent))
    except OSError:
        pass


def maybe_run_helper(argv: list[str]) -> bool:
    """Point d'entrée caché : exécute l'assistant si ``--apply-update`` est présent."""
    if "--apply-update" not in argv:
        return False
    index = argv.index("--apply-update")
    rest = argv[index + 1 :]
    if len(rest) < 3:
        return True
    payload, target, pid = Path(rest[0]), Path(rest[1]), int(rest[2])
    relaunch = "--no-relaunch" not in rest
    code = apply_update(payload, target, pid, relaunch=relaunch)
    raise SystemExit(code)


# ---------------------------------------------------------------------------
# Extraction sûre
# ---------------------------------------------------------------------------


def _inside(base: Path, candidate: Path) -> bool:
    try:
        candidate.resolve().relative_to(base.resolve())
        return True
    except (ValueError, OSError):
        return False


def _safe_link_target(name: str, link: str) -> str:
    """Valide la cible d'un lien symbolique : relative et confinée à l'archive.

    Les bundles macOS contiennent de vrais liens symboliques légitimes
    (``Contents/Resources/Python`` → ``../Frameworks/…``) : on ne les refuse donc
    plus en bloc, mais un lien absolu ou qui sortirait du dossier d'extraction
    fait échouer toute l'archive.
    """
    text = str(link or "").replace("\\", "/")
    if not text:
        raise UpdateError(f"lien vide dans l'archive : {name}")
    if text.startswith("/") or (len(text) > 1 and text[1] == ":"):
        raise UpdateError(f"lien absolu refusé : {name} -> {link}")
    base = PurePosixPath(name.replace("\\", "/")).parent
    combined = os.path.normpath(str(base / text)).replace(os.sep, "/")
    if combined == ".." or combined.startswith("../") or combined.startswith("/"):
        raise UpdateError(f"lien qui sort de l'archive : {name} -> {link}")
    return text


def _apply_mode(path: Path, mode: int) -> None:
    """Rend les droits du fichier extrait : ``zipfile`` les oublie, et un bundle
    dont l'exécutable perd le bit « x » ne démarre plus."""
    if not mode or path.is_symlink() or not path.exists():
        return
    try:
        os.chmod(path, mode & 0o777)
    except OSError:
        pass


def _write_link(target: Path, name: str, link: str) -> None:
    destination = target / name
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.is_symlink() or destination.exists():
        destination.unlink()
    os.symlink(link, destination)


def _safe_extract_zip(archive: Path, target: Path) -> None:
    with zipfile.ZipFile(archive) as bundle:
        links: list[tuple[str, str]] = []
        for info in bundle.infolist():
            destination = target / info.filename
            if info.filename.startswith("/") or not _inside(target, destination):
                raise UpdateError(f"chemin dangereux dans l'archive : {info.filename}")
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                raw = bundle.read(info)
                links.append((info.filename, raw.decode("utf-8", "replace").strip()))
                continue
            bundle.extract(info, target)
            _apply_mode(target / info.filename, (info.external_attr >> 16) & 0o777)
        for name, link in links:
            _write_link(target, name, _safe_link_target(name, link))


def _safe_extract_tar(archive: Path, target: Path) -> None:
    with tarfile.open(archive, "r:gz") as bundle:
        members = bundle.getmembers()
        for member in members:
            if member.name.startswith("/") or not _inside(target, target / member.name):
                raise UpdateError(f"chemin dangereux dans l'archive : {member.name}")
            if member.islnk():
                raise UpdateError(f"lien physique refusé dans l'archive : {member.name}")
            if not (member.isreg() or member.isdir() or member.issym()):
                raise UpdateError(f"entrée spéciale refusée dans l'archive : {member.name}")
        links = [(m.name, m.linkname) for m in members if m.issym()]
        for member in members:
            if member.issym():
                continue
            try:
                bundle.extract(member, target, filter="data")
            except TypeError:  # Python < 3.11.4
                bundle.extract(member, target)
            _apply_mode(target / member.name, member.mode & 0o777)
        for name, link in links:
            _write_link(target, name, _safe_link_target(name, link))


def diagnose(store) -> str:
    """Résumé lisible de l'état du système de mise à jour (et de l'application)."""
    instance = Updater(store)
    root = install_root()
    lines = [
        "Orbit — diagnostic",
        f"  version installée : {_current_version()}",
        f"  plateforme        : {platform_key()} ({platform.platform()})",
        f"  exécutable        : {sys.executable}",
        f"  empaqueté         : {'oui' if getattr(sys, 'frozen', False) else 'non (source)'}",
        f"  dossier installé  : {root or '— (lancé depuis les sources)'}",
        f"  configuration     : {store.home}",
        f"  source de MAJ     : {instance.manifest_url or '— (non configurée)'}",
        f"  clé publique MAJ  : {instance.public_key.hex()[:32] + '…' if instance.public_key else '—'}",
        f"  assistant MAJ     : {_helper_command(['--apply-update', 'X', 'Y', '0'])}",
        f"  état              : {json.dumps(instance.state, ensure_ascii=False)[:300]}",
    ]
    from . import android, audio, control, screen

    share_ok, share_reason = screen.available()
    control_ok, control_reason = control.available()
    info = screen.display_info()
    lines.append(f"  partage d'écran   : {'oui' if share_ok else 'non'} — {share_reason}")
    lines.append(f"  contrôle distant  : {'oui' if control_ok else 'non'} — {control_reason}")
    lines.append(f"  écran             : {info['pixel_w']}×{info['pixel_h']} pixels "
                 f"({info['points_w']:.0f}×{info['points_h']:.0f} points)")
    audio_ok, audio_reason = audio.available()
    play_ok, play_reason = audio.playback_available()
    lines.append(f"  son (capture)     : {'oui' if audio_ok else 'non'} — {audio_reason}")
    lines.append(f"  son (lecture)     : {'oui' if play_ok else 'non'} — {play_reason}")
    stream_ok, stream_reason = android.stream_available()
    lines.append(
        "  Android vidéo     : "
        + ("flux H.264 (ffmpeg) — 15 à 30 i/s" if stream_ok else f"capture PNG (~5 i/s) — {stream_reason}")
    )
    adb_ok, adb_reason = android.available()
    if adb_ok:
        phones = android.devices()
        ready = [d for d in phones if d["state"] == "device"]
        detail = ", ".join(f"{d['model'] or d['serial']} ({d['state']})" for d in phones) or "aucun appareil"
        lines.append(f"  Android (ADB)     : oui — {len(ready)}/{len(phones)} prêt(s) : {detail}")
        wireless = [d["serial"] for d in phones if android.is_wireless(d["serial"])]
        mdns = android.mdns_reason()
        lines.append(
            "  Android sans fil  : "
            + (f"{len(wireless)} connecté(s) — " if wireless else "")
            + ("découverte mDNS prête" if not mdns else mdns)
        )
    else:
        lines.append(f"  Android (ADB)     : non — {adb_reason}")
    return "\n".join(lines)


def _current_version() -> str:
    from .config import VERSION

    return VERSION


# ---------------------------------------------------------------------------
# Publication (outil développeur, jamais appelé par l'application)
# ---------------------------------------------------------------------------


def build_manifest(
    version: str,
    assets: list[Path],
    notes: str = "",
    channel: str = "stable",
    base_url: str = "",
    seed: bytes | None = None,
) -> dict:
    """Construit (et signe) un manifeste à partir des archives produites."""
    payload: dict = {
        "schema": MANIFEST_SCHEMA,
        "app": "Orbit",
        "channel": channel,
        "version": version,
        "released_at": time.time(),
        "notes": notes,
        "assets": {},
    }
    for asset in assets:
        key = _asset_key(asset.name)
        digest = Updater._sha256(asset)
        payload["assets"][key] = {
            "url": f"{base_url.rstrip('/')}/{asset.name}" if base_url else asset.name,
            "sha256": digest,
            "size": asset.stat().st_size,
            "kind": "tar.gz" if asset.name.endswith(".tar.gz") else "zip",
        }
    if seed:
        payload = sign_manifest(payload, seed)
    return payload


def _asset_key(filename: str) -> str:
    name = filename.lower()
    for system in ("macos", "windows", "linux"):
        if system in name:
            if system == "macos":
                return "macos-universal"
            if "arm64" in name or "aarch64" in name:
                return f"{system}-arm64"
            return f"{system}-x64"
    raise UpdateError(f"nom d'archive non reconnu : {filename}")
