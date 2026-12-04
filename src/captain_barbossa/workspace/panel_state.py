"""Read-only side-panel snapshots; missing evidence stays unknown."""

import json
import math
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from ..coordination.crew import Crew
from ..foundation import config, runtime
from ..foundation.safe_read import git_command, git_environment, hardened_git, read_bytes
from ..foundation.sessions import Session
from ..foundation.store import read_json
from ..native.usage import usage_for_events

_GIT_CHECKS = {}


@dataclass(frozen=True)
class CrewRow:
    name: str
    state: str
    text: str
    age_s: float | None
    provider: str
    model: str | None
    cost_usd: float | None


@dataclass(frozen=True)
class Snapshot:
    project: str
    branch: str
    added: int | None
    removed: int | None
    age_s: float | None
    crew: tuple[CrewRow, ...]
    background: tuple[CrewRow, ...]
    cost_usd: float | None
    tokens: int | None


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _json(path):
    try:
        return _mapping(read_json(path, max_bytes=2_000_000))
    except (runtime.CaptainError, OSError, ValueError, TypeError):
        return {}


def _number(value):
    return (
        value if isinstance(value, (int, float)) and math.isfinite(value) and value >= 0 else None
    )


def _age(at, now):
    at = _number(at)
    return max(0, now - at) if at is not None else None


def _usage(path):
    try:
        return _mapping(usage_for_events(path, cached_only=True))
    except Exception:
        return {}


def _git(project, timeout, recheck):
    try:
        root = Path(project).resolve(strict=True)
    except (OSError, ValueError):
        return "-", None, None

    now = time.monotonic()
    checked = _GIT_CHECKS.get(root)
    if checked is None or now - checked[0] > recheck:
        try:
            executable = hardened_git(root, now + timeout)
        except (runtime.CaptainError, OSError, ValueError):
            executable = None
        _GIT_CHECKS[root] = now, executable
    else:
        executable = checked[1]
    if executable is None:
        return "-", None, None

    def run(*args):
        result = subprocess.run(
            [*git_command(executable), "-C", str(root), *args],
            env=git_environment(),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=True,
        )
        return result.stdout.strip()

    try:
        branch = run("symbolic-ref", "--short", "HEAD")
        text = run(
            "diff",
            "--no-ext-diff",
            "--no-textconv",
            "--ignore-submodules=all",
            "--shortstat",
            "HEAD",
            "--",
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return "-", None, None
    added = re.search(r"(\d+) insertion", text)
    removed = re.search(r"(\d+) deletion", text)
    return branch, int(added[1]) if added else 0, int(removed[1]) if removed else 0


def _live(endpoint, timeout):
    try:
        agents = runtime.herdr("agent", "list", timeout=timeout, endpoint=endpoint).get(
            "agents", []
        )
        return {
            a["name"]: a.get("agent_status")
            for a in agents
            if isinstance(a, dict) and isinstance(a.get("name"), str)
        }
    except Exception:
        return {}


def _event_state(directory, stem, incarnation):
    # Oversized logs are not fresh evidence; the bulk native status still works.
    try:
        data, truncated = read_bytes(directory / "events", f"{stem}.jsonl", limit=256_000)
    except (runtime.CaptainError, OSError, ValueError):
        return None
    if truncated:
        return None

    for line in reversed(data.decode("utf-8", errors="replace").splitlines()):
        try:
            event = _mapping(json.loads(line))
        except ValueError:
            continue
        if event.get("incarnation_id") != incarnation:
            continue
        kind = event.get("hook_event_name", event.get("type"))
        if kind in ("Stop", "agent-turn-complete"):
            return "idle"
        if kind in ("UserPromptSubmit", "PreToolUse", "PostToolUse", "SessionStart"):
            return "working"
    return None


def snapshot(session: Session, query_timeout=None, git_recheck=None) -> Snapshot:
    query_timeout = (
        config.number("panel", "query_timeout") if query_timeout is None else query_timeout
    )
    git_recheck = config.number("panel", "git_recheck") if git_recheck is None else git_recheck
    now = time.time()
    meta = _json(session.meta_path) or _mapping(session.meta)
    directory = session.directory
    current = Session(directory, meta)
    project = Path(str(meta.get("project") or "."))
    protocol = _json(directory / "protocol.json")
    active = _mapping(protocol.get("active"))
    assignments = _mapping(protocol.get("assignments"))
    live = {}
    crew, background, accounting = [], [], {}
    for name, record in _mapping(meta.get("crew")).items():
        if not isinstance(record, dict):
            continue
        incarnation = record.get("incarnation_id")
        stem = f"{name}-{incarnation}" if incarnation else name
        usage = accounting[stem] = _usage(directory / "events" / f"{stem}.jsonl")
        if record.get("status") == "dismissed":
            continue
        assignment = _mapping(assignments.get(str(active.get(name))))
        if assignment.get("incarnation_id") != incarnation:
            assignment = {}
        question = _mapping(assignment.get("question"))
        label = assignment.get("label")
        text = (label.strip() if isinstance(label, str) else "") or str(
            assignment.get("original_task") or ""
        )
        state = "idle"
        at = assignment.get("created_at")
        messages = assignment.get("messages")
        if isinstance(messages, list) and messages:
            message = _mapping(messages[0])
            at = message.get("queued_at", at)
            message_id = message.get("id")
            if isinstance(message_id, str) and message_id.isalnum() and name.isalnum():
                mail = _json(directory / "mail" / name / f"{message_id}.json")
                at = mail.get("queued_at", at)
        if assignment.get("state") == "done":
            state = "done"
        elif question:
            state = "grant" if str(question.get("text") or "").startswith("grant: ") else "asked"
            at = question.get("at", question.get("created_at", at))
        elif record.get("execution") == "background":
            run = _json(directory / "background" / f"{stem}.json")
            state = "running" if run.get("state") in ("running", "launching") else "idle"
            if run.get("state") in ("finished", "abandoned", "done", "failed", "cancelled", "lost"):
                state = "done"
        elif record.get("execution") == "protocol":
            # Like status, use the owner rather than the parked display pane.
            try:
                if Crew(name, record, current).current_state().state == "working":
                    state = "working"
            except (*runtime.HERDR_ERRORS, AttributeError, KeyError, TypeError, ValueError):
                pass
        else:
            endpoint = record.get("herdr")
            route = _mapping(endpoint).get("name")
            if isinstance(route, str) or endpoint is None:
                if route not in live:
                    live[route] = _live(endpoint, query_timeout)
                native = live[route].get(str(record.get("agent")))
            else:
                native = None
            if native == "working":
                state = "working"
            elif native is not None:
                state = _event_state(directory, stem, incarnation) or "idle"
        row = CrewRow(
            str(record.get("name") or name),
            state,
            text,
            _age(at, now),
            str(record.get("provider") or "-"),
            str(usage.get("model") or record.get("model") or "") or None,
            _number(usage.get("cost")),
        )
        (background if record.get("execution") == "background" else crew).append(row)
    # Retired incarnations and the captain remain part of session accounting.
    try:
        paths = set((directory / "events").glob("*.jsonl"))
        paths.update(
            p.with_suffix("").with_suffix(".jsonl")
            for p in (directory / "events").glob("*.usage.json")
        )
        for path in paths:
            if path.stem not in accounting:
                accounting[path.stem] = _usage(path)
    except OSError:
        pass
    totals = {}
    for field in ("cost", "tokens"):
        values = [_number(value.get(field)) for value in accounting.values()]
        totals[field] = (
            sum(v for v in values if v is not None) if any(v is not None for v in values) else None
        )
    order = {
        state: rank
        for rank, state in enumerate(("grant", "asked", "working", "running", "idle", "done"))
    }
    crew.sort(key=lambda row: (order[row.state], row.name))
    background.sort(key=lambda row: (order[row.state], row.name))
    branch, added, removed = _git(project, query_timeout, git_recheck)
    return Snapshot(
        project.name,
        branch,
        added,
        removed,
        _age(meta.get("created_at"), now),
        tuple(crew),
        tuple(background),
        totals["cost"],
        totals["tokens"],
    )
