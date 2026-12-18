"""Exécute les scripts Python factices aussi sous Windows.

Les faux adb/ffmpeg sont des scripts avec un shebang Unix. Windows ne les
lance pas directement ; on réécrit seulement ces commandes de test en
``python script.py …`` et on laisse intactes les vraies commandes.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from unittest import mock


def _command(command):
    if os.name != "nt" or not isinstance(command, (list, tuple)) or not command:
        return command
    try:
        script = Path(command[0])
        with script.open("rb") as handle:
            first_line = handle.readline(256)
    except (OSError, TypeError, ValueError):
        return command
    if first_line.startswith(b"#!") and b"python" in first_line.lower():
        return [sys.executable, str(script), *command[1:]]
    return command


def install(testcase) -> None:
    """Installe l'adaptateur et le détache avec les cleanups du test."""
    if os.name != "nt":
        return
    real_run = subprocess.run
    real_popen = subprocess.Popen

    def run(command, *args, **kwargs):
        return real_run(_command(command), *args, **kwargs)

    def popen(command, *args, **kwargs):
        return real_popen(_command(command), *args, **kwargs)

    for name, replacement in (("run", run), ("Popen", popen)):
        patch = mock.patch.object(subprocess, name, new=replacement)
        patch.start()
        testcase.addCleanup(patch.stop)
