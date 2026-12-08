"""A read-only captain recovery digest from existing memory and protocol readers."""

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


def session_digest(current, project):
    state = current.directory / "protocol.json"
    result = {
        "session_id": current.meta["id"],
        "title": session_name(current.directory),
        # Done work leaves every live section below; these reports are the crew's results.
        "reports": [
            {
                "crew": assignment["crew"],
                "assignment_id": assignment["id"],
                "task": assignment["original_task"],
                "outcome": assignment.get("outcome", "done"),
                "report": assignment["report"],
            }
            for assignment in reversed(
                (read_json(state)["assignments"] if state.exists() else {}).values()
            )
            if assignment["state"] == "done"
        ],
        "memory": {},
        "assignments": [],
        "owned_paths": [],
        "questions": [],
        "deliveries": [],
        "mail": [],
        "omitted": {},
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
        except (CaptainError, KeyError, TypeError) as exc:
            # One broken graph costs its own rows, never the preferences or the other scopes.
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
        "reports",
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
