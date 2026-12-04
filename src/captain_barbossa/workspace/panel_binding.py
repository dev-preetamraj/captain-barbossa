"""Opt-in Herdr return binding and an identity-checked panel attach receipt."""

import hashlib
import json
import os
import re
import shlex
import sys
import tomllib
from contextlib import contextmanager
from pathlib import Path

from ..foundation import runtime, store
from ..foundation.runtime import CaptainError

KEY = "prefix+backspace"


def config_path():
    explicit = os.environ.get("HERDR_CONFIG_PATH")
    if explicit:
        return Path(explicit).expanduser()
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "herdr/config.toml"


def command():
    argv = [sys.executable, "-m", "captain_barbossa", "panel", "return"]
    return shlex.join(argv) + ' "$HERDR_ACTIVE_PANE_ID"'


def stanza():
    return (
        '\n[[keys.command]]\nkey = "'
        + KEY
        + '"\ntype = "shell"\ncommand = '
        + json.dumps(command())
        + "\n"
    )


def settings():
    path = config_path()
    original = path.read_bytes() if path.exists() else b""
    return original, tomllib.loads(original.decode()).get("keys", {})


def installed():
    _, keys = settings()
    return any(
        row.get("key") == KEY and row.get("type") == "shell" and row.get("command") == command()
        for row in keys.get("command", [])
    )


def hint():
    _, keys = settings()
    return KEY.replace("prefix", keys.get("prefix", "ctrl+b"), 1)


def _ours(row):
    if row.get("type") != "shell":
        return False
    try:
        argv = shlex.split(row.get("command", ""))
    except ValueError:
        return False
    if not argv or argv[-1] != "$HERDR_ACTIVE_PANE_ID":
        return False
    if Path(argv[0]).name == "captain":
        return argv[1:-1] == ["panel", "return"]
    if not re.fullmatch(r"python(?:\d+(?:\.\d+)*)?", Path(argv[0]).name):
        return False
    return argv[1:-1] in (
        ["-m", "captain_barbossa", "panel", "return"],
        ["-m", "captain_barbossa.workspace.panel_binding"],
        ["-m", "captain_barbossa.panel_binding"],
    )


def _upgrade_span(original, row):
    """Locate only the old command value; leave all other TOML bytes untouched."""
    headers = list(re.finditer(rb"(?m)^[ \t]*\[.+\][ \t]*(?:#[^\r\n]*)?\r?$", original))
    for index, header in enumerate(headers):
        end = headers[index + 1].start() if index + 1 < len(headers) else len(original)
        block = original[header.start() : end]
        try:
            entries = tomllib.loads(block.decode()).get("keys", {}).get("command", [])
        except tomllib.TOMLDecodeError:
            continue
        if entries != [row]:
            continue
        field = re.search(
            rb"""(?m)^[ \t]*command[ \t]*=[ \t]*("(?:[^"\\\r\n]|\\.)*"|'[^'\r\n]*')[ \t]*(?:#[^\r\n]*)?\r?$""",
            block,
        )
        if field:
            return header.start() + field.start(1), header.start() + field.end(1)
    raise CaptainError("Cannot safely locate the old return command; update it manually.")


def install(confirm):
    """Confirm additions or upgrades; preserve unrelated config and refuse conflicts."""
    original, keys = settings()
    if installed():
        return True
    bound = [row for row in keys.get("command", []) if row.get("key") == KEY]
    upgrade = len(bound) == 1 and _ours(bound[0])
    if any(value == KEY for key, value in keys.items() if key != "command") or (
        bound and not upgrade
    ):
        raise CaptainError(
            f"{KEY} is already bound in {config_path()}; choose a free binding first."
        )
    span = _upgrade_span(original, bound[0]) if upgrade else None
    action = "Update existing" if upgrade else "Add"
    if not confirm(f"{action} return binding in {config_path()}?\n{stanza()}\n[y/N]"):
        return False
    path = config_path()
    current = path.read_bytes() if path.exists() else b""
    if current != original:
        raise CaptainError("Herdr config changed during confirmation; no binding was written.")
    path.parent.mkdir(parents=True, exist_ok=True)
    # Follow the existing symlink so dotfile managers retain their target.
    if span:
        start, end = span
        with path.open("r+b") as stream:
            stream.seek(start)
            stream.write(json.dumps(command()).encode() + original[end:])
            stream.truncate()
    else:
        with path.open("ab") as stream:
            stream.write(stanza().encode())
    runtime.herdr("server", "reload-config")
    return True


def _receipt(pane):
    socket = os.environ.get("HERDR_SOCKET_PATH")
    if not socket or not pane:
        raise CaptainError("A Herdr pane and server socket are required for panel return.")
    digest = hashlib.sha256(f"{socket}\0{pane}".encode()).hexdigest()
    # The Herdr command does not inherit a captain's per-session root overrides.
    root = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
    return root / "captain-barbossa/panel-views" / (digest + ".json")


@contextmanager
def attached():
    pane = runtime.current_pane()
    if not pane.get("terminal_id"):
        raise CaptainError("Panel terminal identity is unavailable.")
    path = _receipt(pane["pane_id"])
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    store.write_json(path, {"pid": os.getpid(), "terminal_id": pane["terminal_id"]})
    try:
        yield
    finally:
        path.unlink(missing_ok=True)


def return_to_list(pane):
    """No-op outside an active panel view; never send an outer prefix sequence."""
    try:
        path = _receipt(pane)
        receipt = store.read_json(path)
        os.kill(receipt["pid"], 0)
        actual = runtime.herdr("pane", "get", pane).get("pane", {})
        if actual.get("terminal_id") != receipt["terminal_id"]:
            return
        if store.read_json(path) != receipt:
            return
        # Herdr 0.7.5's direct-attach protocol is fixed, unlike the user's prefix.
        runtime.herdr("pane", "send-keys", pane, "ctrl+b", "q", expect_output=False)
    except (OSError, ValueError, KeyError, TypeError, *runtime.HERDR_ERRORS):
        return


if __name__ == "__main__" and len(sys.argv) == 2:
    return_to_list(sys.argv[1])
