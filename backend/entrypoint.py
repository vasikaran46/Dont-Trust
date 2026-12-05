"""Native process supervisor for dont-trust backend.

Runs `uvicorn app.main:app` in a managed child process and cleanly restarts
whenever the application exits with RESTART_EXIT_CODE (42) from POST /admin/restart.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

RESTART_EXIT_CODE = 42


def main() -> int:
    backend_dir = Path(__file__).resolve().parent
    host = os.environ.get("HOST", "0.0.0.0")
    port = os.environ.get("PORT", "8000")

    cmd = [
        sys.executable,
        "-m",
        "uvicorn",
        "app.main:app",
        "--host",
        host,
        "--port",
        port,
    ]

    while True:
        proc = subprocess.Popen(cmd, cwd=str(backend_dir))
        try:
            code = proc.wait()
        except KeyboardInterrupt:
            proc.terminate()
            proc.wait(timeout=5)
            return 0

        if code == RESTART_EXIT_CODE:
            print("[supervisor] Clean restart requested (exit code 42). Respawning backend...")
            time.sleep(0.3)
            continue
        return code


if __name__ == "__main__":
    raise SystemExit(main())
