#!/usr/bin/env python3
"""Vérifie un manifeste de mise à jour signé, sans lancer l'application.

    python3 packaging/verify_manifest.py release/latest.json packaging/update_public_key.txt

Sortie 0 si la signature Ed25519 correspond à la clé publique fournie, 1 sinon.
Utilisé par la CI avant de publier une release, et utilisable à la main pour
contrôler un manifeste téléchargé.
"""

from __future__ import annotations

import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from orbit.updater import verify_manifest  # noqa: E402  (après le sys.path)


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__.strip())
        return 2
    manifest_path, key_path = pathlib.Path(argv[1]), pathlib.Path(argv[2])
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        public = bytes.fromhex(key_path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError) as exc:
        print(f"lecture impossible : {exc}", file=sys.stderr)
        return 1

    if not verify_manifest(payload, public):
        print(f"signature invalide pour {manifest_path}", file=sys.stderr)
        return 1

    version = payload.get("version", "?")
    print(f"manifeste valide : version {version}, canal {payload.get('channel', 'stable')}")
    for platform_name, asset in sorted((payload.get("assets") or {}).items()):
        size = asset.get("size", 0)
        digest = str(asset.get("sha256", ""))[:16]
        print(f"  {platform_name:<18} {asset.get('url', '')}")
        print(f"  {'':<18} {size / 1048576:.1f} Mo  sha256 {digest}…")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
