"""Read-only side-panel snapshots; missing evidence stays unknown."""

import json
import math
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from ..coordination.background_state import FAILED
from ..coordination.crew import CODEX_TITLE_PROMPT
from ..foundation import checkout_identity, config, hosts, runtime
from ..foundation.safe_read import TIMEOUT, git_metadata_and_executable, read_bytes
from ..foundation.sessions import Session, session_name
from ..foundation.store import read_json
from ..native.usage import usage_for_events
from ..transport import protocol_state
from . import panel_changes
from .panel_changes import FileChange

_GIT_METADATA_CHECKS = {}
_GIT_ERRORS = {}
_LAST_OBSERVED = {}


@dataclass(frozen=True)
class CrewRow:
    name: str
    state: str
    text: str
    age_s: float | None
    model: str | None
    cost_usd: float | None
    context: int | None = None
    limit: int | None = None
    observed_age_s: float | None = None
    incarnation_id: str | None = None
    assignment_id: str | None = None
    execution: str = "native"
    terminal_id: str | None = None


@dataclass(frozen=True)
class Snapshot:
    project: str
    branch: str
    added: int | None
    removed: int | None
    files: int | None
    age_s: float | None
    crew: tuple[CrewRow, ...]
    background: tuple[CrewRow, ...]
    cost_usd: float | None
    tokens: int | None
    # Same diff as the counts; empty when unknown or too many files to list.
    changes: tuple[FileChange, ...] = ()
    git_error: str | None = None
    cost_unknown: bool = False
    tokens_unknown: bool = False
    filtered: bool = False
    title: str | None = None
    captain_terminal_id: str | None = None
    captain_model: str | None = None


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _json(path):
    try:
        return _mapping(read_json(path))
    except (runtime.CaptainError, OSError, ValueError, TypeError):
        return {}


def _terminal_id(record):
    # Display-only deduplication hint; navigation requires fresh host verification.
    if record.get("execution") == "background":
        return None
    saved = record.get("host")
    value = _mapping(saved).get("terminal_id") if saved is not None else record.get("terminal_id")
    return value if isinstance(value, str) and value else None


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


def _git_error_label(error):
    if isinstance(error, panel_changes.UntrackedLimitError):
        return "Too many untracked files"
    if isinstance(error, subprocess.TimeoutExpired) or "Inspection timeout:" in str(error):
        return "Git timed out"
    if isinstance(error, PermissionError):
        return "Git permission denied"
    if isinstance(error, FileNotFoundError):
        return "Git metadata missing"
    if isinstance(error, runtime.CaptainError):
        return "Git safety refusal"
    if isinstance(error, subprocess.CalledProcessError):
        return "Git read failed"
    return "Git unavailable"


def _checked(project, timeout, recheck):
    """Cache the metadata scan and executable check; Git config is checked per command."""
    try:
        root = Path(project).resolve(strict=True)
    except (OSError, ValueError):
        _GIT_ERRORS[str(project)] = "Project unavailable"
        return None, None

    now = time.monotonic()
    checked = _GIT_METADATA_CHECKS.get(root)
    if checked is None or now - checked[0] > recheck:
        try:
            executable = git_metadata_and_executable(root, now + timeout)
        except (runtime.CaptainError, OSError, subprocess.SubprocessError, ValueError) as exc:
            label = _git_error_label(exc)
            if isinstance(exc, FileNotFoundError) and not (root / ".git").is_symlink():
                try:
                    (root / ".git").lstat()
                except FileNotFoundError:
                    label = (
                        "Git root not selected"
                        if any((parent / ".git").exists() for parent in root.parents)
                        else "No Git repository"
                    )
            _GIT_ERRORS[str(project)] = label
            executable = None
        _GIT_METADATA_CHECKS[root] = now, executable
    else:
        executable = checked[1]
    return root, executable


def _git(project, timeout, recheck):
    root, executable = _checked(project, timeout, recheck)
    if executable is None:
        error = _GIT_ERRORS.setdefault(str(project), "Git unavailable")
        branch = "" if error == "No Git repository" else "-"
        return branch, None, None, None, ()

    branch = "-"
    try:
        branch = panel_changes.head_label(executable, root, timeout)
        changes = panel_changes.read(executable, root, timeout)
    except (runtime.CaptainError, OSError, subprocess.SubprocessError, ValueError) as exc:
        _GIT_ERRORS[str(project)] = _git_error_label(exc)
        return branch, None, None, None, ()
    _GIT_ERRORS.pop(str(project), None)
    return branch, changes.added, changes.removed, changes.count, changes.files


def diff(session: Session, path: str, query_timeout=None, git_recheck=None, *, untracked=False):
    """One changed file's bounded diff text and whether it was cut."""
    meta = _json(session.meta_path) or _mapping(session.meta)
    return project_diff(
        checkout_identity.resolve(meta), path, query_timeout, git_recheck, untracked=untracked
    )


def project_changes(project):
    """Checkout-only Git data, without session or terminal inspection."""
    branch, added, removed, files, changes = _git(
        project, config.number("panel", "query_timeout"), config.number("panel", "git_recheck")
    )
    return {
        "project": project.name,
        "branch": branch,
        "added": added,
        "removed": removed,
        "files": files,
        "changes": changes,
        "git_error": _GIT_ERRORS.get(str(project)),
    }


def project_diff(project, path, query_timeout=None, git_recheck=None, *, untracked=False):
    """Read the same bounded diff without requiring a session."""
    query_timeout = (
        config.number("panel", "query_timeout") if query_timeout is None else query_timeout
    )
    git_recheck = config.number("panel", "git_recheck") if git_recheck is None else git_recheck
    root, executable = _checked(project, query_timeout, git_recheck)
    if executable is None:
        raise runtime.CaptainError("Git is unavailable for this checkout.")
    try:
        return panel_changes.diff(executable, root, path, TIMEOUT, untracked=untracked)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise runtime.CaptainError(f"Could not read the diff of {path}.") from exc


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


def _app_live(record):
    try:
        host, terminal = hosts.restore(record)
        if host.name != "herdr-app":
            return None
        state = host.terminal_state(terminal)
        if state.live and state.provider == record.get("provider"):
            return state.status
    except (runtime.CaptainError, OSError, ValueError, TypeError):
        pass
    return None


def _event_time(event):
    stamp = event.get("timestamp")
    if isinstance(stamp, str):
        try:
            parsed = datetime.fromisoformat(stamp)
            if parsed.tzinfo is not None:
                return parsed.timestamp()
        except (OSError, OverflowError, ValueError):
            pass
    return None


def _event_state(directory, stem, incarnation):
    # Oversized logs are not fresh evidence; the bulk native status still works.
    try:
        data, truncated = read_bytes(directory / "events", f"{stem}.jsonl", limit=256_000)
    except (runtime.CaptainError, OSError, ValueError):
        return None, None
    if truncated:
        return None, None

    working = False
    for line in reversed(data.decode("utf-8", errors="replace").splitlines()):
        try:
            event = _mapping(json.loads(line))
        except ValueError:
            continue
        if event.get("incarnation_id") != incarnation:
            continue
        kind = event.get("hook_event_name", event.get("type"))
        if kind == "agent-turn-complete":
            messages = event.get("input-messages")
            if (
                isinstance(messages, list)
                and messages
                and isinstance(messages[0], str)
                and CODEX_TITLE_PROMPT in messages[0]
            ):
                continue
        if kind in ("Stop", "agent-turn-complete"):
            if working:
                break  # A tool hook proves activity, not when the turn started.
            return "idle", _event_time(event)
        if kind in ("UserPromptSubmit", "SessionStart"):
            return "working", _event_time(event)
        if kind in ("PreToolUse", "PostToolUse", "PostToolUseFailure"):
            working = True
    return ("working" if working else None), None


def _owner_state(session, name, incarnation):
    try:
        base = protocol_state.directory(session, name, incarnation)
        owner = protocol_state.status(base)
        if owner == "lost":
            return "lost", None
        if owner in protocol_state.TERMINAL:
            return "failed", None
        if owner != "ready":
            return "working", None
        for entry in reversed(protocol_state.journal(base)[0]):
            event = _mapping(entry)
            if event.get("kind") == "turn":
                turn = _mapping(event.get("data")).get("state")
                if turn == "started":
                    return "working", event.get("at")
                if turn in ("completed", "interrupted", "failed"):
                    return "idle", event.get("at")
                break
    except (runtime.CaptainError, OSError, KeyError, TypeError, ValueError):
        pass
    return "unknown", None


def _background_state(directory, stem):
    run = _json(directory / "background" / f"{stem}.json")
    state = run.get("state")
    if state == "finished":
        outcome = run.get("outcome")
        return (outcome if outcome in FAILED else "done"), run.get("at")
    if state in FAILED:
        return state, run.get("at")
    if state in ("abandoned", "done"):
        return "done", run.get("at")
    if state in ("launching", "running"):
        # A running record still carries the launch time, not the claim time.
        return "running", run.get("at") if state == "launching" else None
    return "unknown", None


def snapshot(session: Session, query_timeout=None, git_recheck=None) -> Snapshot:
    query_timeout = (
        config.number("panel", "query_timeout") if query_timeout is None else query_timeout
    )
    git_recheck = config.number("panel", "git_recheck") if git_recheck is None else git_recheck
    now = time.time()
    meta = _json(session.meta_path) or _mapping(session.meta)
    directory = session.directory
    project = checkout_identity.resolve(meta)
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
        state, at = "unknown", None
        execution = record.get("execution")
        if assignment.get("state") == "done":
            outcome = assignment.get("outcome")
            state, at = (outcome if outcome in FAILED else "done"), assignment.get("done_at")
            if at is None and execution == "background":
                run_state, run_at = _background_state(directory, stem)
                if state == "done" and run_state in FAILED:
                    state = run_state
                if run_state == state:
                    at = run_at
        elif question:
            state = "grant" if str(question.get("text") or "").startswith("grant: ") else "asked"
            at = question.get("at")
        elif execution == "background":
            state, at = _background_state(directory, stem)
        elif execution == "protocol":
            if incarnation:
                state, at = _owner_state(session, name, incarnation)
        else:
            endpoint = record.get("herdr")
            route = _mapping(endpoint).get("name")
            saved_host = record.get("host")
            if _mapping(meta.get("host")).get("host") == "herdr-app" or (
                saved_host is not None and _mapping(saved_host).get("host") != "herdr-tui"
            ):
                native = _app_live(record)
            elif isinstance(route, str) or endpoint is None:
                if route not in live:
                    live[route] = _live(endpoint, query_timeout)
                native = live[route].get(str(record.get("agent")))
            else:
                native = None
            if native is not None:
                observed, at = _event_state(directory, stem, incarnation)
                state = observed or (native if native in ("idle", "working") else "unknown")
                if native == "working" and state != "working":
                    state, at = "working", None
        observation_key = (str(directory), stem)
        if state != "unknown":
            _LAST_OBSERVED[observation_key] = now
        observed_age = _age(_LAST_OBSERVED.get(observation_key), now)
        context, limit = usage.get("context"), usage.get("limit")
        row = CrewRow(
            str(record.get("name") or name),
            state,
            text,
            _age(at, now),
            str(usage.get("model") or record.get("model") or "") or None,
            _number(usage.get("cost")),
            context if type(context) is int and context >= 0 else None,
            limit if type(limit) is int and limit > 0 else None,
            observed_age,
            incarnation if isinstance(incarnation, str) else None,
            str(active[name]) if assignment else None,
            execution if execution in ("background", "protocol") else "native",
            _terminal_id(record),
        )
        (background if execution == "background" else crew).append(row)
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
    totals, unknown = {}, {}
    for field in ("cost", "tokens"):
        values = [_number(value.get(field)) for value in accounting.values()]
        unknown[field] = any(v is None for v in values)
        totals[field] = (
            sum(v for v in values if v is not None) if any(v is not None for v in values) else None
        )
    order = {
        state: rank
        for rank, state in enumerate(
            ("grant", "asked", "working", "running", "unknown", "idle", "done")
        )
    }
    order.update(dict.fromkeys(FAILED, order["done"]))
    crew.sort(key=lambda row: (order[row.state], row.name))
    background.sort(key=lambda row: (order[row.state], row.name))
    branch, added, removed, files, changes = _git(project, query_timeout, git_recheck)
    captain = _json(directory / "captain.json")
    captain_model = accounting.get("captain", {}).get("model") or captain.get("model")
    return Snapshot(
        project.name,
        branch,
        added,
        removed,
        files,
        _age(meta.get("created_at"), now),
        tuple(crew),
        tuple(background),
        totals["cost"],
        totals["tokens"],
        changes,
        _GIT_ERRORS.get(str(project)),
        unknown["cost"],
        unknown["tokens"],
        title=session_name(directory),
        captain_terminal_id=_terminal_id(captain),
        captain_model=captain_model if isinstance(captain_model, str) else None,
    )
