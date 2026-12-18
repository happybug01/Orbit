# -*- mode: python ; coding: utf-8 -*-
"""Recette PyInstaller pour fabriquer une vraie application Orbit.

    pip install pyinstaller
    pyinstaller packaging/orbit.spec --noconfirm

Le résultat apparaît dans dist/ : Orbit.app (macOS), Orbit/Orbit.exe
(Windows) ou dist/Orbit (Linux). À construire sur chaque système.
"""

import os
import sys
from pathlib import Path

ROOT = Path(SPECPATH).resolve().parent

# Version lue à la source unique : orbit/config.py
sys.path.insert(0, str(ROOT))
try:
    from orbit.config import VERSION as ORBIT_VERSION
except Exception:  # pragma: no cover - repli si l'import échoue
    ORBIT_VERSION = "0.0.0"

a = Analysis(
    [str(ROOT / "packaging" / "entry.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=[(str(ROOT / "orbit" / "web"), "orbit/web")],
    hiddenimports=["tkinter", "tkinter.filedialog", "tkinter.font"],
    hookspath=[],
    runtime_hooks=[],
    excludes=["pytest", "unittest", "pydoc_data", "test"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Orbit",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    target_arch=os.environ.get("ORBIT_ARCH") or None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="Orbit")

if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name="Orbit.app",
        icon=None,
        bundle_identifier="dev.orbit.continuity",
        info_plist={
            "CFBundleName": "Orbit",
            "CFBundleDisplayName": "Orbit",
            "CFBundleShortVersionString": ORBIT_VERSION,
            "NSHighResolutionCapable": True,
            "LSMinimumSystemVersion": "11.0",
            "NSHumanReadableCopyright": "MIT",
        },
    )
