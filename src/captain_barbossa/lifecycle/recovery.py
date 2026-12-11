"""A read-only captain recovery digest from existing memory and protocol readers."""

from itertools import islice

from .. import lifetime, memory
from ..checkout import captain_worktrees, results, worktrees
from ..coordination import protocol
from ..coordination.crew import Crew
from ..foundation import checkout_identity, config
from ..foundation.runtime import CaptainError
from ..foundation.sessions import session_name
from ..foundation.store import read_json
from ..native import native_history

LIMIT = 25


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


def digest(current, project):
    """The preferences, then the session; any failed read leaves the preferences and why.

    Launch and `recover` share this guard, so unreadable state costs neither the launch
    nor a preference. First, so truncating the serialised digest never cuts one.
    """
    base = {"preferences": preferences(), "checkout": checkout_summary(current, project)}
    try:
        return {**base, **session_digest(current, project)}
    except (CaptainError, KeyError, OSError, TypeError) as exc:
        return {**base, "unavailable": str(exc)}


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


def session_digest(current, project):
    state_path = current.directory / "protocol.json"
    state = read_json(state_path) if state_path.exists() else {"assignments": {}}
    reports, reports_omitted = _reports(current.directory, state)
    result = {
        "session_id": current.meta["id"],
        "title": session_name(current.directory),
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
                rows = list(islice(memory.rows(path), LIMIT + 1))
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
            result["owned_paths"].extend({**identity, "path": path} for path in assignment["paths"])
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
