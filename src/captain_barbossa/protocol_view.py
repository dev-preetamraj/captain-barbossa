"""Attach a native Codex pane after the owner persists its first turn."""

import os
import re
import signal
import sys
import time
from pathlib import Path

from .transport.protocol_state import TERMINAL, read_launch, status

LINE_LIMIT = 4000
POLL = 0.2
# CSI, OSC (BEL or ST terminated) and two-byte escapes; remaining C0/C1 controls go next.
_ESCAPE = re.compile(r"\x1b(\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(\x07|\x1b\\)?|[@-_])")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def clean(value, limit=LINE_LIMIT):
    text = _CONTROL.sub("", _ESCAPE.sub("", str(value)))
    return text if len(text) <= limit else f"{text[:limit]}... ({len(text) - limit} more)"


def pane(base):
    launch = read_launch(Path(base))
    if launch.get("provider") != "codex" or not launch.get("endpoint"):
        raise SystemExit("Codex attachment requires a Codex launch with a remote endpoint.")
    print("Waiting for Codex's first persisted turn...", flush=True)
    while not launch.get("tui_ready"):
        state = status(Path(base))
        if state in (*TERMINAL, "lost"):
            reason = read_launch(Path(base)).get("reason", f"Owner {state}")
            print(clean(reason), flush=True)
            return
        time.sleep(POLL)
        launch = read_launch(Path(base))
    argv = [
        launch["binary"],
        "--remote",
        launch["endpoint"],
        "resume",
        launch["native_id"],
    ]
    os.execv(argv[0], argv)


if __name__ == "__main__":
    try:
        pane(sys.argv[1])
        signal.pause()  # keep the startup error visible until dismissal closes the pane
    except KeyboardInterrupt:
        pass
