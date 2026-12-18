"""Configuration, identité et pairs de confiance d'Orbit (stockage JSON)."""

from __future__ import annotations

import json
import os
import platform as _platform
import secrets
import socket
import time
import uuid
from pathlib import Path

from . import crypto

VERSION = "1.7.1"
APP_NAME = "Orbit"

# Clé publique Ed25519 (32 octets, hexadécimal) qui vérifie les manifestes de
# mise à jour. La clé privée correspondante n'est jamais dans le dépôt : elle
# vit hors ligne et signe les manifestes au moment de publier (docs/UPDATES.md).
# Une compilation peut la remplacer par la variable d'environnement
# ORBIT_UPDATE_PUBLIC_KEY ; un utilisateur peut la changer dans ses réglages.
UPDATE_PUBLIC_KEY = os.environ.get(
    "ORBIT_UPDATE_PUBLIC_KEY",
    "0233ce10d51122a907cc844f1eeb4511fc935086c3dee5b994b5169480398b42",
).strip()


def _build_update_url() -> str:
    """URL du manifeste de mise à jour, dans l'ordre : environnement, puis
    ``orbit/_buildinfo.py`` généré au moment de compiler (voir packaging/build.sh),
    puis rien — la vérification reste alors désactivée jusqu'à ce que
    l'utilisateur la renseigne dans les réglages."""
    env = os.environ.get("ORBIT_UPDATE_URL", "").strip()
    if env:
        return env
    try:
        from ._buildinfo import UPDATE_URL as baked  # type: ignore[attr-defined]
    except Exception:
        return ""
    return str(baked or "").strip()


UPDATE_URL = _build_update_url()


DEFAULT_TCP_PORT = 47800
DEFAULT_DISCOVERY_PORT = 47801


def default_home() -> Path:
    env = os.environ.get("ORBIT_HOME")
    if env:
        return Path(env).expanduser()
    return Path.home() / ".orbit"


def _clean_hostname() -> str:
    name = socket.gethostname().split(".")[0]
    return name.replace("_", " ").strip() or "Appareil"


def platform_key() -> str:
    return {"darwin": "macos", "win32": "windows"}.get(
        _platform.system().lower(), _platform.system().lower()
    )


def default_receive_dir() -> str:
    downloads = Path.home() / "Downloads"
    if not downloads.exists():
        downloads = Path.home()
    return str(downloads / "Orbit Transfers")


class Store:
    """Petit magasin JSON : config, identité, pairs de confiance."""

    def __init__(self, home: Path | str | None = None):
        self.home = Path(home) if home else default_home()
        self.home.mkdir(parents=True, exist_ok=True)
        self.config_path = self.home / "config.json"
        self.identity_path = self.home / "identity.json"
        self.trusted_path = self.home / "trusted.json"
        self._config = self._read(self.config_path, {})
        self._identity = self._read(self.identity_path, {})
        self._trusted = self._read(self.trusted_path, {})
        self._ensure_identity()
        self._ensure_config()

    # -- io ---------------------------------------------------------------
    @staticmethod
    def _read(path: Path, default):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return default

    @staticmethod
    def _write(path: Path, data) -> None:
        tmp = path.with_suffix(path.suffix + ".tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
        os.replace(tmp, path)

    # -- identity ---------------------------------------------------------
    def _ensure_identity(self) -> None:
        if "private_key" in self._identity and "device_id" in self._identity:
            return
        priv = crypto.new_private_key()
        self._identity = {
            "device_id": uuid.uuid4().hex,
            "private_key": priv.hex(),
            "public_key": crypto.x25519_public(priv).hex(),
            "created_at": time.time(),
        }
        self._write(self.identity_path, self._identity)

    @property
    def device_id(self) -> str:
        return self._identity["device_id"]

    @property
    def private_key(self) -> bytes:
        return bytes.fromhex(self._identity["private_key"])

    @property
    def public_key(self) -> bytes:
        return bytes.fromhex(self._identity["public_key"])

    @property
    def fingerprint(self) -> str:
        return crypto.fingerprint(self.public_key)

    # -- config -----------------------------------------------------------
    def _ensure_config(self) -> None:
        defaults = {
            "name": _clean_hostname(),
            "port": DEFAULT_TCP_PORT,
            "discovery_port": DEFAULT_DISCOVERY_PORT,
            "ui_port": 47802,
            "ui_token": secrets.token_urlsafe(24),
            "settings": {
                "clipboard_sync": True,
                "clipboard_poll_ms": 800,
            "window_geometry": "",
                "receive_dir": default_receive_dir(),
                "notifications": True,
                "open_ui": True,
            "check_updates": True,
            "update_url": UPDATE_URL,
            "update_public_key": UPDATE_PUBLIC_KEY,
            "allow_screen_share": True,
            "share_audio": True,
            "audio_source": "",
            "allow_remote_control": False,
            "screen_max_width": 960,
            "screen_fps": 15.0,
            "android_wireless": [],
                "theme": "auto",
                "language": "fr",
            },
            "created_at": time.time(),
        }
        changed = False
        for key, value in defaults.items():
            if key not in self._config:
                self._config[key] = value
                changed = True
        for key, value in defaults["settings"].items():
            if key not in self._config["settings"]:
                self._config["settings"][key] = value
                changed = True
        # Migration douce : les réglages d'image d'avant la synchro (2,5 i/s,
        # 1024 px) bridaient la fluidité ; on les passe une seule fois aux
        # nouvelles valeurs, en laissant intact un choix explicite plus récent.
        if not self._config.get("settings_migrated"):
            settings = self._config["settings"]
            if settings.get("screen_fps") == 2.5:
                settings["screen_fps"] = 15.0
            if settings.get("screen_max_width") == 1024:
                settings["screen_max_width"] = 960
            self._config["settings_migrated"] = 2
            changed = True
        if changed:
            self._write(self.config_path, self._config)

    @property
    def name(self) -> str:
        return self._config["name"]

    @name.setter
    def name(self, value: str) -> None:
        value = (value or "").strip()[:40] or _clean_hostname()
        self._config["name"] = value
        self._write(self.config_path, self._config)

    @property
    def port(self) -> int:
        return int(self._config["port"])

    @property
    def ui_port(self) -> int:
        return int(self._config["ui_port"])

    @property
    def discovery_port(self) -> int:
        return int(self._config["discovery_port"])

    @property
    def ui_token(self) -> str:
        return self._config["ui_token"]

    @property
    def settings(self) -> dict:
        return self._config["settings"]

    def override(self, **values) -> None:
        """Surcharge en mémoire (options de ligne de commande, tests)."""
        for key, value in values.items():
            if value is not None:
                self._config[key] = value

    def update_settings(self, patch: dict) -> dict:
        allowed = {
            "window_geometry",
            "check_updates",
            "update_url",
            "update_public_key",
            "allow_screen_share",
            "share_audio",
            "audio_source",
            "allow_remote_control",
            "screen_max_width",
            "screen_fps",
            "clipboard_sync",
            "clipboard_poll_ms",
            "receive_dir",
            "notifications",
            "open_ui",
            "theme",
            "language",
            "android_wireless",
        }
        for key, value in (patch or {}).items():
            if key in allowed:
                self._config["settings"][key] = value
        self._write(self.config_path, self._config)
        return self.settings

    # -- trusted peers ----------------------------------------------------
    @property
    def trusted(self) -> dict:
        return self._trusted

    def is_trusted(self, device_id: str, pubkey_hex: str | None = None) -> bool:
        entry = self._trusted.get(device_id)
        if not entry:
            return False
        if pubkey_hex and entry.get("public_key") != pubkey_hex:
            return False
        return True

    def trust(self, device_id: str, name: str, pubkey_hex: str, platform: str) -> None:
        self._trusted[device_id] = {
            "name": name,
            "public_key": pubkey_hex,
            "platform": platform,
            "paired_at": time.time(),
        }
        self._write(self.trusted_path, self._trusted)

    def forget(self, device_id: str) -> None:
        if self._trusted.pop(device_id, None) is not None:
            self._write(self.trusted_path, self._trusted)

    def peer_info(self) -> dict:
        return {
            "id": self.device_id,
            "name": self.name,
            "platform": platform_key(),
            "hostname": _clean_hostname(),
            "public_key": self.public_key.hex(),
            "version": VERSION,
        }
