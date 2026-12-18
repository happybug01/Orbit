#!/bin/sh
# Construit l'application autonome pour le système courant.
#
#   ORBIT_ARCH=universal2 packaging/build.sh     # macOS Intel + Apple Silicon
#   ORBIT_UPDATE_URL=https://…/latest.json packaging/build.sh
#
set -e
cd "$(dirname "$0")/.."
python3 -m pip install --quiet --upgrade pyinstaller

# URL du manifeste de mise à jour gravée dans la compilation (facultatif).
rm -f orbit/_buildinfo.py
if [ -n "${ORBIT_UPDATE_URL:-}" ]; then
    printf 'UPDATE_URL = %s\n' "$(python3 -c 'import json,sys; print(json.dumps(sys.argv[1]))' "$ORBIT_UPDATE_URL")" > orbit/_buildinfo.py
    echo "Source de MAJ gravée : $ORBIT_UPDATE_URL"
fi

python3 -m PyInstaller packaging/orbit.spec --noconfirm --clean
rm -f orbit/_buildinfo.py

echo
echo "Terminé :"
ls -d dist/* 2>/dev/null
