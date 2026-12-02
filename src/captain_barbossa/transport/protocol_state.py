"""Protocol crew records on disk: launch, published commands, control journal, display.

One private directory per crew incarnation. Publishers add commands atomically under a
short lock; only the owner appends the journal and display. Control evidence and display
deltas are separate files, so verbose output never evicts delivery or approval state.
The record types here are the adapter contract (docs/_internal/protocol-crew.md), so
adapters import nothing above this module.
"""

import io
import json
import logging
import os
import re
import time
import uuid
from dataclasses import dataclass, field

from ..foundation import store
from ..foundation.runtime import CaptainError

SCHEMA = 1
# Schemas this captain reads; an incompatible directory asks for a fresh recruit.
READABLE = {1}

COMMANDS = ("submit", "interrupt", "set_model", "shutdown")
# Adapter event kinds: control is journaled, display only reaches the pane, usage
# replaces one snapshot.
CONTROL = ("ready", "accepted", "consumed", "rejected", "turn", "model", "permission", "error")
DISPLAY = ("text", "tool")
EVENTS = (*CONTROL, *DISPLAY, "usage")
# A command's delivery states in order; evidence never moves one backwards and
# rejected is terminal.
PROGRESS = ("received", "sent", "accepted", "consumed")
TERMINAL = ("stopped", "failed", "abandoned")

FRAME_LIMIT = 16 * 1024 * 1024
RECORD_LIMIT = 64 * 1024
TEXT_LIMIT = 16 * 1024
DISPLAY_LIMIT = 1024 * 1024
STDERR_LIMIT = 256 * 1024
# ponytail: no compaction; an owner fails closed past this. Compact acknowledged control
# history once crews live long enough to reach it.
JOURNAL_LIMIT = 16 * 1024 * 1024

_ID = re.compile(r"[a-f0-9]{32}")


class ProtocolError(CaptainError):
    """Malformed, oversized or uncorrelated protocol: the owner fails closed."""


class Refused(CaptainError):
    """An adapter cannot act on this one command now; the owner rejects it and serves on."""


@dataclass(frozen=True)
class Command:
    id: str
    kind: str
    assignment: str | None
    data: dict


@dataclass(frozen=True)
class Event:
    kind: str
    command: str | None = None
    data: dict = field(default_factory=dict)


def new_id():
    return uuid.uuid4().hex


def is_id(value):
    return isinstance(value, str) and bool(_ID.fullmatch(value))


def directory(session, crew_id, incarnation):
    return session.directory / "protocol" / f"{crew_id}-{incarnation}"


def paths(base):
    return {
        "launch": base / "launch.json",
        "intent": base / "intent",
        "claimed": base / "claimed",
        "abandoned": base / "abandoned",
        "launch_lock": base / "launch.lock",
        "launch_update_lock": base / "launch-update.lock",
        "owner_lock": base / "owner.lock",
        "commands": base / "commands",
        "commands_lock": base / "commands.lock",
        "sequence": base / "commands.seq",
        "journal": base / "journal.jsonl",
        "display": base / "display.jsonl",
        "usage": base / "usage.json",
        "stderr": base / "native.err",
        "log": base / "owner.log",
    }


def encode(record, limit=RECORD_LIMIT):
    line = json.dumps(record, ensure_ascii=False, separators=(",", ":")).encode()
    if len(line) > limit:
        raise ProtocolError(f"[protocol-record] a protocol record exceeds {limit} bytes.")
    return line


def read_launch(base):
    record = store.read_json(paths(base)["launch"], max_bytes=RECORD_LIMIT)
    if not isinstance(record, dict) or record.get("schema") not in READABLE:
        raise CaptainError(
            f"[protocol-schema] {base.name} was written by an incompatible captain; "
            "dismiss the crew and recruit it again with this version."
        )
    return record


def write_launch(base, record):
    store.write_text(paths(base)["launch"], encode(record).decode())
    return record


def update_launch(base, *, timeout=None, **changes):
    with store.lock(paths(base)["launch_update_lock"], timeout=timeout):
        return write_launch(base, {**read_launch(base), **changes})


def publish(base, kind, *, epoch, assignment=None, data=None):
    """Queue one command for the owner; its id keys the journal acknowledgement."""
    if kind not in COMMANDS:
        raise CaptainError(f"Unknown protocol command {kind!r}.")
    launch = read_launch(base)
    if launch["state"] in TERMINAL:
        raise CaptainError(f"[protocol-stopped] {launch['crew']}'s owner has {launch['state']}.")
    command = {
        "schema": SCHEMA,
        "id": new_id(),
        "kind": kind,
        "session": launch["session"],
        "crew": launch["crew"],
        "incarnation": launch["incarnation"],
        "epoch": epoch,
        "assignment": assignment,
        "data": data or {},
        "at": time.time(),
    }
    encoded = encode(command).decode()
    files = paths(base)
    store.private_dir(files["commands"])
    with store.lock(files["commands_lock"]):
        sequence = store.read_json(files["sequence"]) if files["sequence"].exists() else 0
        # Count first: a crash between the writes leaves a gap, never an overwrite.
        store.write_json(files["sequence"], sequence + 1)
        store.write_text(files["commands"] / f"{sequence:012d}.json", encoded)
    return command["id"]


def append(path, line, limit):
    """Append one durable line as the sole writer. A torn predecessor stays invalid."""
    fd = os.open(path, os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        size = os.fstat(fd).st_size
        prefix = b"\x00\n" if size and os.pread(fd, 1, size - 1) != b"\n" else b""
        remaining = memoryview(prefix + line + b"\n")
        if size + len(remaining) > limit:
            raise ProtocolError(f"[protocol-journal] {path.name} reached its {limit}-byte bound.")
        try:
            while remaining:
                count = os.write(fd, remaining)
                if not count:
                    raise OSError("Protocol journal write made no progress.")
                remaining = remaining[count:]
            os.fsync(fd)
        except OSError:
            os.ftruncate(fd, size)
            raise
    finally:
        os.close(fd)


def ring(path, data, limit):
    """Append, keeping about the newest half once the file passes limit."""
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        os.write(fd, data)
        size = os.fstat(fd).st_size
    finally:
        os.close(fd)
    if size > limit:
        tail = path.read_bytes()[-(limit // 2) :]
        store.write_text(path, tail[tail.find(b"\n") + 1 :].decode("utf-8", "replace"))


def journal(base, offset=0):
    """Complete journal records from offset, and the offset after them."""
    try:
        with paths(base)["journal"].open("rb") as file:
            file.seek(offset)
            data = file.read(JOURNAL_LIMIT)
    except FileNotFoundError:
        return [], offset
    records = []
    logger = logging.getLogger(__name__)
    for line in io.BytesIO(data):
        if not line.endswith(b"\n"):
            logger.warning("Incomplete protocol journal line at byte %d in %s", offset, base)
            break
        try:
            record = json.loads(line)
            if not isinstance(record, dict):
                raise ValueError("expected an object")
        except ValueError:
            logger.warning(
                "Skipping malformed protocol journal line at byte %d in %s", offset, base
            )
        else:
            records.append(record)
        offset += len(line)
    return records, offset


def command_states(base):
    """Each command's latest delivery state; the owner journals only forward moves."""
    return {
        record["command"]: record["kind"]
        for record in journal(base)[0]
        if record.get("command") and record.get("kind") in (*PROGRESS, "rejected")
    }


def alive(base):
    """Whether a recruiter or the owner holds this launch: flocks, never PIDs or clocks."""
    files = paths(base)
    for name in ("launch_lock", "owner_lock"):
        if files[name].exists():
            try:
                with store.lock(files[name], timeout=0):
                    pass
            except CaptainError:
                return True
    return False


def status(base):
    """The launch state, or lost when no holder remains for an unfinished launch."""
    # Holder first: the owner writes its final state before releasing the lock.
    holding = alive(base)
    state = read_launch(base)["state"]
    return state if holding or state in TERMINAL else "lost"


def outcome(base, command, timeout, settled=("accepted", "consumed", "rejected")):
    """Poll the journal for one command until it reaches a settled state; its last record."""
    deadline = time.monotonic() + timeout
    while True:
        found = None
        for record in journal(base)[0]:
            if record.get("command") == command and record.get("kind") in (*PROGRESS, "rejected"):
                found = record
        if (found and found["kind"] in settled) or time.monotonic() >= deadline:
            return found
        if status(base) in (*TERMINAL, "lost"):
            return found
        time.sleep(0.1)


def describe(base, assignment):
    """(state, source, detail) for status: the owner's liveness, then its last turn."""
    try:
        state = status(base)
        launch = read_launch(base)
    except (CaptainError, OSError, ValueError):
        return "unknown", "owner", "launch record unreadable"
    if state in ("failed", "lost", "abandoned", "stopped"):
        return "failed", "owner", f"owner {state}: {launch.get('reason') or 'no reason'}"
    if assignment and assignment.get("state") == "done":
        return "done", "mail", assignment.get("report") or "assignment completed"
    if assignment and assignment.get("question"):
        return "needs-decision", "mail", "assignment has an unanswered question"
    if state != "ready":
        return "working", "owner", f"owner {state}"
    turns = [record for record in journal(base)[0] if record.get("kind") == "turn"]
    turn = turns[-1]["data"].get("state") if turns else None
    if turn == "started":
        return "working", "owner", "native turn running"
    return "unknown", "owner", f"native idle ({turn or 'no turn yet'}), not assignment completion"


def running(roots):
    """Launch directories under these state roots whose owner or recruiter still holds a lock."""
    found = []
    for root in roots:
        for launch in sorted(root.glob("*/sessions/*/protocol/*/launch.json")):
            if alive(launch.parent):
                found.append(launch.parent)
    return found
