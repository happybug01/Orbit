"""Lance la suite et expose une sortie d’échec complète dans la CI."""

from __future__ import annotations

import base64
import subprocess
import sys


def main() -> int:
    result = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    output = result.stdout or ""
    print(output, end="")
    if result.returncode:
        # Une seule annotation évite la limite de GitHub et conserve le contexte
        # complet des tracebacks, y compris les erreurs hors FAIL/ERROR.
        encoded = base64.b64encode(output[-2800:].encode("utf-8", "replace")).decode("ascii")
        print(f"::error title=Sortie tests base64::{encoded}")
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
