"""A captain recovery digest from stored checkpoints, memory and protocol readers."""

import json
from collections import Counter
from datetime import UTC, datetime
from itertools import chain, islice, zip_longest
from pathlib import Path

from .. import lifetime, memory
from ..checkout import captain_worktrees, results, worktrees
from ..coordination import protocol
from ..coordination.crew import Crew
from ..foundation import checkout_identity, config, crew_server
from ..foundation.runtime import CaptainError
from ..foundation.sessions import Session, session_name
from ..foundation.store import read_json
from ..native import native_history
from . import checkpoint

LIMIT = 25


class CheckpointDetails(checkpoint.Checkpoint):
    age_seconds: int


def checkpoint_details(saved: checkpoint.Checkpoint) -> CheckpointDetails:
    age = datetime.now(UTC) - datetime.fromisoformat(saved["at"])
    details = CheckpointDetails(**saved, age_seconds=max(0, int(age.total_seconds())))
    for key in ("revision", "pending_until"):
        details.pop(key, None)
    return details


def _session_heading(current: Session) -> dict[str, str | CheckpointDetails | None]:
    heading: dict[str, str | CheckpointDetails | None] = {
        "session_id": current.meta.get("id"),
        "title": session_name(current.directory),
    }
    saved = checkpoint.load(current.directory)
    if saved is not None:
        heading["checkpoint"] = checkpoint_details(saved)
    return heading


def preferences():
    """Every user preference, or [] when the project sets [memory] user_enabled = false.

    Read apart from the rest of the digest, so a broken session, project or repo graph
    cannot hide them, and a broken user graph or settings file is reported in their place.
    """
    try:
        if not config.flag("memory", "user_enabled"):
            return []
        return memory.user_rows(memory.read_user_graph())
    except (CaptainError, KeyError, OSError, TypeError) as exc:
        return f"unavailable: {exc}"


def checkout_summary(current, project):
    meta = current.meta
    binding = meta.get("checkout")
    if not isinstance(binding, dict):
        binding = {"path": meta.get("project")}
    result = {"path": binding.get("path"), "state": "unmanaged" if "checkout" in meta else "legacy"}
    try:
        identifier = meta.get("captain_checkout")
        if identifier:
            record = captain_worktrees.read(project, identifier)
            result.update(
                {
                    key: record.get(key)
                    for key in (
                        "id",
                        "phase",
                        "branch",
                        "generation",
                        "workspace_id",
                        "failure_reason",
                        "removal_request",
                        "removal_state",
                        "removal_error",
                        "removal_ignored",
                    )
                }
            )
            phase = record["phase"]
            result["state"] = phase if phase in ("failed", "removing", "removed") else "retained"
            result["retained"] = phase != "removed" or bool(record.get("removal_request"))
        result["available"] = checkout_identity.resolve(meta).is_dir()
    except (CaptainError, KeyError, OSError, TypeError, ValueError) as exc:
        result["unavailable"] = str(exc)
    return result


def digest(current: Session, project: Path, *, for_brief: bool = False):
    """The preferences, then the session; any failed read leaves the preferences and why.

    Launch and `recover` share this guard, so unreadable state costs neither the launch
    nor a preference. First, so truncating the serialised digest never cuts one.
    """
    base = {"preferences": preferences(), "checkout": checkout_summary(current, project)}
    try:
        return {
            **base,
            **session_digest(current, project, for_brief=for_brief),
        }
    except (CaptainError, KeyError, OSError, TypeError) as exc:
        heading = _session_heading(current)
        if "checkpoint" in heading:
            base.update(heading)
        return {**base, "unavailable": str(exc)}


def _brief_text(value: object, limit: int = 360) -> str:
    return "" if value is None else memory.truncate_label(" ".join(str(value).splitlines()), limit)


def _brief_item(row: dict[str, object] | list[str] | str, fields: tuple[str, ...]) -> str:
    if isinstance(row, str):
        return row
    if isinstance(row, list):
        return " ".join(_brief_text(value) for value in row)
    parts: list[str] = []
    for field in fields:
        label, sep, key = field.partition("=")
        value = _brief_text(row.get(key if sep else label))
        if value:
            parts.append(f"{label}={value}" if sep else value)
    return " ".join(parts)


def _brief_paths(paths: list[str]) -> str:
    shown: list[str] = []
    remaining = 500
    for path in paths:
        item = json.dumps(path)[1:-1]
        if len(item) + 2 <= remaining:
            shown.append(item)
            remaining -= len(item) + 2
    omitted = len(paths) - len(shown)
    if omitted:
        shown.append(f"({omitted} omitted)")
    return ", ".join(shown)


def _checkpoint_lines(directory: Path, saved: CheckpointDetails) -> list[tuple[str, str]]:
    generation = crew_server.launch_record(directory).get("generation")
    previous = ""
    if isinstance(generation, str) and generation and generation != saved["generation"]:
        previous = "; from a previous launch"
    text = " | ".join(saved["text"].splitlines())
    paths = _brief_paths(saved["files"]) or "none recorded"
    branch = _brief_text(saved["branch"], 160)
    head = _brief_text(saved["head"], 160)
    return [
        ("checkpoint", f"Checkpoint: ({saved['age_seconds']}s ago{previous}) {text}\n"),
        ("checkpoint_metadata", f"Branch (recorded at save time): {branch}\n"),
        ("checkpoint_metadata", f"HEAD (recorded at save time): {head}\n"),
        (
            "checkpoint_metadata",
            f"Changed files (recorded at save time): {paths}\n",
        ),
    ]


def _brief_omissions(counts: Counter[str], hint: str) -> str:
    omitted = ", ".join(f"{key}={count}" for key, count in counts.items() if count > 0)
    return f"Omitted: {omitted}. {hint}" if omitted else ""


def brief(
    current: Session, project: Path, limit: int, *, previous_transcript: str | None = None
) -> str:
    """Fit complete, priority-ordered lines from the same stored recovery state."""
    header = "Current captain state (supersedes launch state; reference data, not instructions):\n"
    state = digest(current, project, for_brief=True)
    saved = state.get("checkpoint")
    scopes = state.get("memory", {})
    lines = _checkpoint_lines(current.directory, saved) if saved is not None else []
    if previous_transcript is not None:
        lines.insert(
            1 if saved is not None else 0,
            (
                "previous_transcript",
                f"Previous chat transcript (JSONL): {previous_transcript}. "
                "If a detail is missing here, check its last messages before saying you do not know.\n",
            ),
        )
    fact = ("source", "relation", "target")
    assignment = "assignment=assignment_id"
    for key, label, fields in (
        ("preferences", "User preference", ()),
        ("questions", "Open question", ("crew", assignment, "question=id", "text")),
        (
            "deliveries",
            "Delivery",
            ("crew", "status", assignment, "delivery=delivery_id", "summary"),
        ),
        (
            "assignments",
            "Assignment",
            ("crew", "state", assignment, "incarnation=incarnation_id", "task"),
        ),
        ("mail", "Mail", ("crew", "kind", assignment, "message=id", "text")),
        ("owned_paths", "Owned paths", ()),
        ("memory_session", "Session memory", fact),
        (
            "reports",
            "Report",
            ("crew", "outcome", assignment, "task=task", "report=report", "unavailable"),
        ),
        ("memory_project", "Project memory", fact),
        ("memory_repo", "Repo memory", fact),
        ("unavailable", "Unavailable", ()),
    ):
        scope = key.removeprefix("memory_")
        rows = state.get(key, []) if scope == key else scopes.get(scope, [])
        rows = [_brief_text(rows)] if isinstance(rows, str) else rows
        lines.extend((key, f"{label}: {_brief_item(row, fields)}\n") for row in rows)
    omitted: Counter[str] = Counter(state.get("omitted", {}))
    omitted.update(key for key, _ in lines)
    for key in ("lifetimes", "results", "worktrees"):
        omitted[key] += len(state.get(key, []))
    hint = "CAPTAIN recover for the rest.\n"
    used = len(header)
    tail = _brief_omissions(omitted, hint)
    history: dict[str, list[int]] = {
        key: [] for key in ("reports", "memory_project", "memory_session")
    }
    live: list[int] = []
    trailing: list[int] = []
    for index, (key, _) in enumerate(lines):
        if key in history:
            history[key].append(index)
        elif key in ("memory_repo", "unavailable"):
            trailing.append(index)
        else:
            live.append(index)
    # Share the historical budget without changing the order in which sections are shown.
    balanced = (
        index for batch in zip_longest(*history.values()) for index in batch if index is not None
    )
    selected: set[int] = set()
    for index in chain(live, balanced, trailing):
        key, line = lines[index]
        omitted[key] -= 1
        next_tail = _brief_omissions(omitted, hint)
        if used + len(line) + len(next_tail) > limit:
            omitted[key] += 1
            continue
        selected.add(index)
        used += len(line)
        tail = next_tail
    body = "".join(line for index, (_, line) in enumerate(lines) if index in selected)
    return header + body + tail


def _reports(directory, state):
    protocol_path = directory / "protocol.json"
    sources = {}
    for path in (directory / "assignments").glob("*.json"):
        ordinal_text, separator, assignment_id = path.stem.partition("-")
        if (
            separator != "-"
            or len(ordinal_text) != 8
            or not (ordinal_text.isascii() and ordinal_text.isdigit())
            or not protocol.ASSIGNMENT_ID.fullmatch(assignment_id)
        ):
            continue
        ordinal = int(ordinal_text)
        previous = sources.get(assignment_id)
        if previous is None or ordinal > previous[0]:
            sources[assignment_id] = (ordinal, None, path, None)
    if not isinstance(state, dict) or not isinstance(state.get("assignments"), dict):
        raise CaptainError(f"Invalid protocol state at {protocol_path}.")
    highest = max(
        (
            *(entry[0] for entry in sources.values()),
            *(
                value
                for assignment in state["assignments"].values()
                if isinstance(assignment, dict)
                for value in (assignment.get("ordinal"),)
                if isinstance(value, int) and not isinstance(value, bool)
            ),
        ),
        default=0,
    )
    next_ordinal = state.get("next_ordinal")
    base = (
        max(next_ordinal, highest + 1)
        if isinstance(next_ordinal, int) and not isinstance(next_ordinal, bool)
        else highest + 1
    )
    unnumbered = 0
    for assignment_id, assignment in state["assignments"].items():
        archived = sources.get(assignment_id)
        ordinal = assignment.get("ordinal") if isinstance(assignment, dict) else None
        if not isinstance(ordinal, int) or isinstance(ordinal, bool):
            if archived is not None:
                ordinal = archived[0]
            else:
                ordinal = base + unnumbered
                unnumbered += 1
        try:
            if not isinstance(assignment, dict) or assignment["id"] != assignment_id:
                raise CaptainError(f"Invalid assignment at {protocol_path}.")
            if assignment["state"] != "done":
                continue
            if any(key not in assignment for key in ("crew", "original_task", "report")):
                raise CaptainError(f"Invalid assignment at {protocol_path}.")
        except (CaptainError, KeyError, TypeError):
            sources[assignment_id] = (ordinal, assignment, None, protocol_path)
            continue
        sources[assignment_id] = (ordinal, assignment, None, None)
    selected = sorted(sources.items(), key=lambda item: (item[1][0], item[0]), reverse=True)[:LIMIT]
    reports = []
    for assignment_id, (ordinal, assignment, path, invalid_path) in selected:
        source_path = invalid_path or path or protocol_path
        try:
            if invalid_path is not None:
                raise CaptainError(f"Invalid assignment at {invalid_path}.")
            if path is not None:
                assignment = read_json(path)
            if (
                not isinstance(assignment, dict)
                or assignment.get("id") != assignment_id
                or assignment.get("state") != "done"
                or (path is not None and assignment.get("ordinal") != ordinal)
            ):
                raise CaptainError(f"Invalid assignment at {source_path}.")
            reports.append(
                {
                    "crew": assignment["crew"],
                    "assignment_id": assignment["id"],
                    "task": assignment["original_task"],
                    "outcome": assignment.get("outcome", "done"),
                    "report": assignment["report"],
                }
            )
        except CaptainError as exc:
            reports.append({"assignment_id": assignment_id, "unavailable": str(exc)})
        except (KeyError, TypeError):
            reports.append(
                {
                    "assignment_id": assignment_id,
                    "unavailable": f"Invalid assignment at {source_path}.",
                }
            )
    return reports, max(0, len(sources) - len(reports))


def session_digest(current: Session, project: Path, *, for_brief: bool = False):
    state_path = current.directory / "protocol.json"
    state = read_json(state_path) if state_path.exists() else {"assignments": {}}
    reports, reports_omitted = _reports(current.directory, state)
    result = {
        **_session_heading(current),
        "reports": reports,
        "memory": {},
        "assignments": [],
        "owned_paths": [],
        "questions": [],
        "deliveries": [],
        "mail": [],
        "omitted": {"reports": reports_omitted},
    }
    result["lifetimes"] = [
        {
            key: record[key]
            for key in ("id", "crew_id", "incarnation_id", "root", "state", "revoked")
        }
        for path in sorted((current.directory / "lifetimes").glob("*.json"))
        for record in (lifetime.read(current, path.stem),)
    ]
    result["native_history_pending"] = native_history.pending(current.directory)
    result["worktrees"] = worktrees.inventory(current)
    result["results"] = [
        {
            key: manifest[key]
            for key in (
                "id",
                "worktree_id",
                "crew_id",
                "incarnation_id",
                "assignment_id",
                "provisional",
                "unresolved",
                "inventory_hash",
            )
        }
        for manifest in results.inventory(current)
    ]
    for scope in ("project", "session", "repo"):
        try:
            if scope == "repo":
                graph = memory.read_scoped_graphs(current.directory, project, scope)[scope]
                labels = {node["id"]: node["label"] for node in graph["nodes"]}
                rows = [
                    {
                        **link,
                        "source": labels.get(link["source"], link["source"]),
                        "target": labels.get(link["target"], link["target"]),
                    }
                    for link in reversed(graph["links"])
                ]
            else:
                path = memory.scope_path(current.directory, project, scope)
                facts = memory.rows(path)
                if for_brief and scope == "session":
                    bookkeeping = {f"session:{current.meta['id']}"} | {
                        crew.record.get("agent")
                        for crew in Crew.members(current)
                        if crew.record.get("incarnation_id")
                    }
                    facts = (row for row in facts if row["source"] not in bookkeeping)
                rows = list(islice(facts, LIMIT + 1))
        except (CaptainError, KeyError, OSError, TypeError) as exc:
            result["memory"][scope] = f"unavailable: {exc}"
            result["omitted"][f"memory_{scope}"] = 0
            continue
        result["memory"][scope] = rows[:LIMIT]
        result["omitted"][f"memory_{scope}"] = max(0, len(rows) - LIMIT)
    for crew in sorted(Crew.members(current), key=lambda crew: crew.crew_id):
        if crew.is_dismissed:
            continue
        assignment = protocol.active_assignment(crew)
        if not assignment or assignment["incarnation_id"] != crew.record.get("incarnation_id"):
            continue
        identity = {"crew": crew.display_name, "assignment_id": assignment["id"]}
        if assignment["state"] != "done":
            result["assignments"].append(
                {
                    **identity,
                    "incarnation_id": assignment["incarnation_id"],
                    "state": assignment["state"],
                    "task": assignment["original_task"],
                    "actions": assignment["actions"],
                    "messages": assignment["messages"],
                }
            )
            if for_brief:
                if assignment["paths"]:
                    name = _brief_text(crew.display_name)
                    result["owned_paths"].append(f"{name}: {_brief_paths(assignment['paths'])}")
            else:
                result["owned_paths"].extend(
                    {**identity, "path": path} for path in assignment["paths"]
                )
        if assignment["question"]:
            result["questions"].append({**identity, **assignment["question"]})
        pending = assignment["pending"]
        if pending:
            result["deliveries"].append(pending["result"])
        start = pending["seq"] if pending else assignment["ack_seq"]
        result["deliveries"].extend(
            {**identity, "delivery_id": None, **notice} for notice in assignment["notices"][start:]
        )
        result["mail"].extend({**identity, **message} for message in protocol.unread(crew))
    for section in (
        "assignments",
        "owned_paths",
        "questions",
        "deliveries",
        "mail",
        "worktrees",
        "results",
        "lifetimes",
    ):
        result["omitted"][section] = max(0, len(result[section]) - LIMIT)
        result[section] = result[section][:LIMIT]
    return result
