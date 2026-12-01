from __future__ import annotations

import os
import sys
import time
from pathlib import Path


def stubborn(path: Path, record: Path, *, preamble: str = "") -> None:
    """Record both PIDs and the environment after the child starts ignoring TERM."""
    path.write_text(
        f"#!{sys.executable}\n"
        "import json, os, pathlib, subprocess, sys, time\n"
        f"{preamble}"
        "child = subprocess.Popen([sys.executable, '-c', 'import signal, time; "
        "signal.signal(signal.SIGTERM, signal.SIG_IGN); print(flush=True); time.sleep(30)'], "
        "stdout=subprocess.PIPE)\n"
        "child.stdout.readline()\n"
        f"pathlib.Path({str(record)!r}).write_text("
        "json.dumps([os.getpid(), child.pid, dict(os.environ)]))\n"
        "time.sleep(30)\n"
    )
    path.chmod(0o755)


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def wait_for_exit(pids: list[int], timeout: float = 3) -> list[int]:
    deadline = time.monotonic() + timeout
    while any(alive(pid) for pid in pids) and time.monotonic() < deadline:
        time.sleep(0.02)
    return [pid for pid in pids if alive(pid)]
