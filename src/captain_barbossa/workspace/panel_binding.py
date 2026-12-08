"""Opt-in Herdr return binding and an identity-checked panel attach receipt."""

import hashlib
import json
import os
import re
import shlex
import stat
import sys
import tomllib
from contextlib import contextmanager
from pathlib import Path

from ..foundation import runtime, store
from ..foundation.runtime import CaptainError

KEY = "prefix+backspace"
CONFIG_LIMIT = 64 * 1024
RETURN_ARGS = ' -I -m captain_barbossa panel return "$HERDR_ACTIVE_PANE_ID"'


def config_path():
    explicit = os.environ.get("HERDR_CONFIG_PATH")
    if explicit:
        return Path(explicit).expanduser()
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "herdr/config.toml"


def command():
    return shlex.quote(sys.executable) + RETURN_ARGS


def stanza():
    return (
        '\n[[keys.command]]\nkey = "'
        + KEY
        + '"\ntype = "shell"\ncommand = '
        + json.dumps(command())
        + "\n"
    )


def _config_bytes(path):
    # Follow symlinks used by dotfile managers, but never wait on a FIFO.
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except FileNotFoundError:
        return b""
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise CaptainError(f"Herdr config must be a regular file: {path}.")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            data = stream.read(CONFIG_LIMIT + 1)
    finally:
        os.close(fd)
    if len(data) > CONFIG_LIMIT:
        raise CaptainError(f"Herdr config exceeds {CONFIG_LIMIT} bytes: {path}.")
    return data


def settings():
    path = config_path()
    original = _config_bytes(path)
    try:
        keys = tomllib.loads(original.decode()).get("keys", {})
    except (UnicodeError, tomllib.TOMLDecodeError) as exc:
        raise CaptainError(f"Invalid Herdr config at {path}: {exc}") from exc
    if not isinstance(keys, dict) or not isinstance(keys.get("prefix", ""), str):
        raise CaptainError(f"Invalid Herdr keys settings in {path}.")
    rows = keys.get("command", [])
    if not isinstance(rows, list) or any(
        not isinstance(row, dict)
        or not isinstance(row.get("key"), str)
        or not isinstance(row.get("type"), str)
        or (row["type"] == "shell" and not isinstance(row.get("command"), str))
        for row in rows
    ):
        raise CaptainError(f"Invalid Herdr keys.command settings in {path}.")
    return original, keys


def _matches(row):
    if row["key"] != KEY or row["type"] != "shell":
        return False
    installed_command = row["command"]
    if installed_command == command():
        return True
    # Keep the shell arguments verbatim: shlex alone loses the pane variable's quoting.
    if not installed_command.endswith(RETURN_ARGS):
        return False
    executable = installed_command.removesuffix(RETURN_ARGS)
    try:
        argv = shlex.split(executable)
        if len(argv) != 1 or shlex.quote(argv[0]) != executable:
            return False
        path = Path(argv[0])
        return path.is_absolute() and path.samefile(sys.executable)
    except (OSError, ValueError):
        return False


def installed():
    _, keys = settings()
    return any(map(_matches, keys.get("command", [])))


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
        ["-I", "-m", "captain_barbossa", "panel", "return"],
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
    bound = [row for row in keys.get("command", []) if row["key"] == KEY]
    if any(map(_matches, bound)):
        return True
    upgrade = len(bound) == 1 and _ours(bound[0])
    if any(value == KEY for key, value in keys.items() if key != "command") or (
        bound and not upgrade
    ):
        raise CaptainError(
            f"{KEY} is already bound in {config_path()}; choose a free binding first."
        )
    span = _upgrade_span(original, bound[0]) if upgrade else None
    action = "Update existing" if upgrade else "Add"
    note = "\nRe-confirm the installed binding to use isolated Python." if upgrade else ""
    if not confirm(f"{action} return binding in {config_path()}?{note}\n{stanza()}\n[y/N]"):
        return False
    path = config_path()
    if _config_bytes(path) != original:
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
