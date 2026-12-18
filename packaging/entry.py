"""Point d'entrée utilisé par PyInstaller (bundle de l'application)."""

import sys
from pathlib import Path

if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import multiprocessing

from orbit.app import main

if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(main())
