"""The crew pane: a read-only plain-text view of the owner's display records.

It only reads files the owner writes, so a slow or dead viewer stalls and loses nothing.
Text is stripped of terminal controls and clipped; raw protocol payloads never reach
the display file, and fields not rendered here are never shown.
"""

import json
import os
import re
import signal
import sys
import time
from pathlib import Path

from .protocol_state import DISPLAY_LIMIT, PROGRESS, paths, read_launch

LINE_LIMIT = 4000
TOOL_LIMIT = 300
POLL = 0.2
# CSI, OSC (BEL or ST terminated) and two-byte escapes; remaining C0/C1 controls go next.
_ESCAPE = re.compile(r"\x1b(\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(\x07|\x1b\\)?|[@-_])")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def clean(value, limit=LINE_LIMIT):
    text = _CONTROL.sub("", _ESCAPE.sub("", str(value)))
    return text if len(text) <= limit else f"{text[:limit]}... ({len(text) - limit} more)"


def header(launch):
    return clean(
        f"{launch['crew']} | {launch['provider']} {launch.get('model') or 'default model'} | "
        f"incarnation {launch['incarnation'][:8]} | read-only: use captain commands"
    )


def render(record):
    kind, data = record.get("kind"), record.get("data") or {}
    if kind == "text":
        return clean(data.get("text", ""))
    if kind == "tool":
        arrow = ">" if data.get("phase") == "start" else "<"
        return f"{arrow} {clean(data.get('name', 'tool'), 80)}: {clean(data.get('summary', ''), TOOL_LIMIT)}"
    if kind in (*PROGRESS, "rejected"):
        what = f"{record.get('what') or 'command'} {(record.get('command') or '')[:8]}".strip()
        reason = f": {clean(data['reason'], 200)}" if data.get("reason") else ""
        return f"[{what} {kind}{reason}]"
    if kind == "turn":
        return f"-- turn {clean(data.get('state', ''), 40)}"
    if kind in ("ready", "model"):
        return f"[{kind}: {clean(data.get('model') or 'default', 80)}]"
    if kind == "permission":
        return f"[permission requested: {clean(data.get('tool', ''), 80)}]"
    if kind == "decision":
        verdict = "allowed" if data.get("allow") else "denied"
        return f"[permission {verdict}: {clean(data.get('reason', ''), 200)}]"
    if kind == "error":
        return f"[error: {clean(data.get('reason', ''), 400)}]"
    if kind == "exit":
        return f"[owner exited: {clean(data.get('reason', ''), 400)}]"
    return None


def follow(base, out=sys.stdout):
    """Print the header, replay the bounded display, then follow it until the owner exits."""
    base = Path(base)
    out.write(header(read_launch(base)) + "\n")
    out.flush()
    path = paths(base)["display"]
    last, inode, offset = 0, None, 0
    while True:
        try:
            with path.open("rb") as file:
                info = os.fstat(file.fileno())
                # The owner's ring rewrite replaces the file; record numbers skip repeats.
                if info.st_ino != inode or info.st_size < offset:
                    inode, offset = info.st_ino, 0
                file.seek(offset)
                data = file.read(DISPLAY_LIMIT)
        except FileNotFoundError:
            data = b""
        end = data.rfind(b"\n") + 1
        offset += end
        for line in data[:end].splitlines():
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if not isinstance(record, dict) or record.get("n", 0) <= last:
                continue
            last = record["n"]
            text = render(record)
            if text is not None:
                out.write(text + "\n")
            if record.get("kind") == "exit":
                out.flush()
                return
        out.flush()
        time.sleep(POLL)


def pane(base):
    launch = read_launch(Path(base))
    if launch.get("provider") != "codex" or not launch.get("endpoint"):
        return follow(base)
    print("Waiting for Codex's first persisted turn...", flush=True)
    while not launch.get("tui_ready"):
        if launch.get("state") in ("failed", "stopped", "abandoned"):
            print(clean(launch.get("reason", "Owner stopped")), flush=True)
            return
        time.sleep(POLL)
        launch = read_launch(Path(base))
    argv = [
        launch["binary"],
        "--remote",
        launch["endpoint"],
        "resume",
        launch["native_id"],
        "--no-alt-screen",
    ]
    os.execv(argv[0], argv)


if __name__ == "__main__":
    try:
        pane(sys.argv[1])
        signal.pause()  # keep the final transcript until dismissal closes the pane
    except KeyboardInterrupt:
        pass
