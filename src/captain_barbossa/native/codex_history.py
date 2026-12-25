"""Codex rollout evidence: crew roots and explicitly parented guardian reviews."""

import json
import os
import select
import shutil
import stat
import subprocess
import time
import uuid
from pathlib import Path

from ..foundation import safe_read
from ..foundation.runtime import CaptainError
from ..transport import protocol_state
from . import usage
from .history_manifest import plain

PREFIX_BYTES = 1024 * 1024


def marker(incarnation):
    return f"Captain native-history crew incarnation: {incarnation}."


def _uuid(value):
    try:
        return str(uuid.UUID(value))
    except (ValueError, TypeError, AttributeError):
        return None


def crew_events(record):
    """Bound evidence reads; malformed hook lines are not identity evidence."""
    path = plain(record["events"])
    if not path.exists():
        return []
    data, truncated = safe_read.read_bytes(path.parent, path.name, limit=16 << 20)
    if truncated:
        raise CaptainError("Codex crew events exceed the evidence read limit.")
    events = []
    for line in data.splitlines():
        try:
            event = json.loads(line)
        except (ValueError, UnicodeError):
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


def protocol_start(session, record):
    """A correlated fresh thread/start reply is ownership even without native hooks."""
    base = protocol_state.directory(session, record["crew_id"], record["incarnation_id"])
    files = protocol_state.paths(base)
    if not plain(files["launch"]).exists():
        return None
    launch = protocol_state.read_launch(base)
    expected = {
        "session": session.directory.name,
        "crew": record["crew_id"],
        "incarnation": record["incarnation_id"],
        "lifetime_id": record["incarnation_id"],
        "provider": "codex",
        "cwd": record["execution_root"],
    }
    if any(launch.get(key) != value for key, value in expected.items()):
        raise CaptainError("Codex protocol history binding differs from the incarnation.")
    if launch.get("resume") is not False or not _uuid(launch.get("native_id")):
        return None
    created = launch.get("native_history_origin") == "thread/start"
    if not created:
        created = any(
            event.get("kind") == "ready"
            and event.get("epoch") == launch.get("epoch")
            and isinstance(event.get("data"), dict)
            and event["data"].get("native_id") == launch["native_id"]
            for event in usage.journal(
                plain(files["journal"]), max_bytes=protocol_state.JOURNAL_LIMIT
            )
        )
    if created:
        return {
            "hook_event_name": "SessionStart",
            "source": "startup",
            "provider": "codex",
            "incarnation_id": record["incarnation_id"],
            "session_id": launch["native_id"],
        }
    return None


def _prefix(root, path, deadline):
    if path.suffix != ".zst":
        return safe_read.read_bytes(root, path, limit=PREFIX_BYTES)[0]
    binary = shutil.which("zstd")
    if binary is None:
        raise CaptainError("Codex compressed history requires zstd to verify ownership.")
    # Pin every path component; the decompressor receives a read-only descriptor, not a path.
    with safe_read._open(root, path) as fd:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise CaptainError("Codex rollout is not a regular file.")
        process = subprocess.Popen(
            [binary, "-dc"], stdin=fd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        )
        try:
            data = bytearray()
            while len(data) < PREFIX_BYTES:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not select.select([process.stdout], [], [], remaining)[0]:
                    raise CaptainError("Codex history scan timed out; retry required.")
                block = os.read(process.stdout.fileno(), min(65536, PREFIX_BYTES - len(data)))
                if not block:
                    if process.wait(timeout=max(0.01, deadline - time.monotonic())):
                        raise CaptainError("Codex compressed history could not be read.")
                    break
                data.extend(block)
            return bytes(data)
        finally:
            if process.poll() is None:
                process.kill()
            process.wait()
            process.stdout.close()


def inventory(record):
    """Return verified rollout prefixes and a count of skipped, unusable files."""
    root = plain(record["native_root"])
    deadline = time.monotonic() + safe_read.TIMEOUT
    found, rejected, skipped = {}, set(), 0
    for directory in ("sessions", "archived_sessions"):
        path = plain(root / directory)
        if not path.exists():
            continue
        for relative in safe_read.walk_files(root, Path(directory), deadline):
            if not str(relative).endswith((".jsonl", ".jsonl.zst")):
                continue
            try:
                data = _prefix(root, relative, deadline)
                lines = data.splitlines(keepends=True)
                first = json.loads(lines[0])
            except (CaptainError, OSError, IndexError, ValueError, subprocess.SubprocessError):
                skipped += 1
                continue
            meta = first.get("payload") if isinstance(first, dict) else None
            if (
                not isinstance(first, dict)
                or first.get("type") != "session_meta"
                or not isinstance(meta, dict)
            ):
                skipped += 1
                continue
            identity = _uuid(meta.get("id"))
            if not identity or not relative.name.endswith(
                (f"{identity}.jsonl", f"{identity}.jsonl.zst")
            ):
                skipped += 1
                continue
            developer_parts = []
            for line in lines[1:]:
                if not line.endswith(b"\n"):
                    break
                try:
                    item = json.loads(line)
                except ValueError:
                    break
                if not isinstance(item, dict):
                    break
                payload = item.get("payload")
                if (
                    item.get("type") == "response_item"
                    and isinstance(payload, dict)
                    and payload.get("type") == "message"
                ):
                    # A marker echoed later in a conversation cannot prove creation.
                    if payload.get("role") in ("user", "assistant"):
                        break
                    if payload.get("role") == "developer":
                        content = payload.get("content")
                        if isinstance(content, list):
                            developer_parts.extend(
                                part["text"]
                                for part in content
                                if isinstance(part, dict) and isinstance(part.get("text"), str)
                            )
            value = {"meta": meta, "developer_parts": developer_parts, "path": str(root / relative)}
            if identity in found or identity in rejected:
                found.pop(identity, None)
                rejected.add(identity)
                skipped += 1
                continue
            found[identity] = value
    return found, skipped


def _fresh_instructions(launch):
    argv = launch.get("argv", [])
    # Only the managed fresh TUI launch is eligible for hook-independent recovery.
    if any(
        arg.split("=", 1)[0] in {"resume", "fork", "exec", "app-server", "--resume", "--fork", "-r"}
        for arg in argv[1:]
    ):
        return None
    values = [arg.partition("=")[2] for arg in argv if arg.startswith("developer_instructions=")]
    if len(values) != 1:
        return None
    try:
        value = json.loads(values[0])
    except ValueError:
        return None
    return value if isinstance(value, str) and value.startswith("You are crew member ") else None


def recover(record, launch, events, rollouts):
    """Never promote a notify ID itself: it may name a title or guardian thread."""
    expected = _fresh_instructions(launch)
    notified = {
        event.get("thread-id")
        for event in events
        if event.get("incarnation_id") == record["incarnation_id"]
        and event.get("provider", "codex") == "codex"
        and event.get("type") == "agent-turn-complete"
        and _uuid(event.get("thread-id")) is not None
    }
    notified_parents = {
        evidence["meta"].get("parent_thread_id")
        for child, evidence in rollouts.items()
        if child in notified
        and _uuid(evidence["meta"].get("parent_thread_id")) is not None
        and evidence["meta"].get("parent_thread_id") == evidence["meta"].get("session_id")
    }
    candidates = set()
    for identity, rollout in rollouts.items():
        meta = rollout["meta"]
        if (
            meta.get("source") != "cli"
            or meta.get("parent_thread_id")
            or meta.get("forked_from_id")
            or meta.get("session_id", identity) != identity
            or meta.get("cwd") != record["execution_root"]
            or not expected
            or not any(part.startswith(expected) for part in rollout["developer_parts"])
        ):
            continue
        bound = identity in notified or identity in notified_parents
        if bound or (
            record.get("launch_marker") == marker(record["incarnation_id"])
            and record["launch_marker"] in expected.splitlines()
        ):
            candidates.add(identity)
    if candidates:
        if len(candidates | set(record["session_ids"])) != 1:
            record["ambiguous"] = True
        elif not record["ambiguous"]:
            record["session_ids"] = sorted(candidates)
            record["observed"] = True
    parents = record.setdefault("guardian_parents", {})
    for identity, parent in parents.items():
        if identity in rollouts:
            meta = rollouts[identity]["meta"]
            if (
                meta.get("parent_thread_id") != parent
                or meta.get("session_id") != parent
                or meta.get("source") != {"subagent": {"other": "guardian"}}
                or meta.get("thread_source") != "guardian_review"
            ):
                record["ambiguous"] = True
    for identity, rollout in rollouts.items():
        meta = rollout["meta"]
        parent = meta.get("parent_thread_id")
        if (
            meta.get("source") == {"subagent": {"other": "guardian"}}
            and meta.get("thread_source") == "guardian_review"
            and parent in record["session_ids"]
            and meta.get("session_id") == parent
            and identity != parent
        ):
            parents[identity] = parent
    for identity in record["session_ids"]:
        rollout = rollouts.get(identity)
        if (
            rollout
            and rollout["path"].endswith(".jsonl")
            and rollout["path"] not in record["transcripts"]
        ):
            record["transcripts"].append(rollout["path"])
