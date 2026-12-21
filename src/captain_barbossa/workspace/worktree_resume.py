"""Resume a captain checkout only after its prior launch and terminal are accounted for."""

import sys
from pathlib import Path
from uuid import uuid4

from ..checkout import captain_worktrees
from ..foundation import checkout_identity, runtime, sessions, store
from ..foundation.runtime import CaptainError
from . import worktree_launch


def restore(project, record):
    """A failed pre-entry launch has a reserved session id but no session metadata yet."""
    if Path.cwd().resolve() != captain_worktrees.validate(record, branch=False):
        raise CaptainError("Cannot restore a session outside its saved checkout.")
    local = checkout_identity.bind(sessions.local_checkout(project.resolve()))
    if not checkout_identity.bindings_match(local, record["binding"]):
        raise CaptainError("Creator session is bound to another checkout.")
    current = sessions.session(project, None, record["creator_session"], create=True)
    with sessions.crew_meta(current.directory) as meta:
        if not checkout_identity.bindings_match(meta.get("checkout"), record["binding"]):
            raise CaptainError("Creator session is bound to another checkout.")
        meta["captain_checkout"] = record["id"]
        meta["captain_checkout_generation"] = record["generation"]
    return sessions.read_session(project, record["creator_session"])


def _workspace(record):
    endpoint = record.get("endpoint") or {"socket_path": None}
    rows = runtime.herdr("workspace", "list", endpoint=endpoint).get("workspaces")
    if not isinstance(rows, list) or any(
        not isinstance(row, dict)
        or not isinstance(row.get("workspace_id"), str)
        or not row["workspace_id"]
        for row in rows
    ):
        raise CaptainError("Cannot prove whether the saved workspace is alive.")
    alive = any(row["workspace_id"] == record.get("workspace_id") for row in rows)
    agents = runtime.herdr("agent", "list", endpoint=endpoint).get("agents")
    if not isinstance(agents, list) or any(
        not isinstance(agent, dict)
        or not isinstance(agent.get("terminal_id"), str)
        or not agent["terminal_id"]
        for agent in agents
    ):
        raise CaptainError("Captain liveness is unknown; resume refused.")
    if any(agent["terminal_id"] == record.get("terminal_id") for agent in agents):
        raise CaptainError("The saved captain terminal still has a live agent.")
    if alive:
        pane = runtime.herdr("pane", "get", record["pane_id"], endpoint=endpoint).get("pane", {})
        if not record.get("workspace_verified") or not worktree_launch._same_pane(record, pane):
            raise CaptainError("The saved workspace root terminal was replaced; resume refused.")
    return alive, endpoint


def resume(args, current):
    if not sys.stdin.isatty():
        raise CaptainError("Resume a captain checkout from an interactive terminal.")
    checkout_identity.resolve(current.meta)
    project = Path(current.meta["project"])
    identifier = current.meta["captain_checkout"]
    with (
        store.lock(captain_worktrees.directory(project) / "registry.lock"),
        store.lock(current.directory / "session.lock"),
        captain_worktrees.directory_lease(current.directory),
        store.lock(current.directory / "crew.lock"),
    ):
        record = captain_worktrees.read(project, identifier)
        meta = store.read_json(current.meta_path)
        if record["phase"] == "reserved":
            raise CaptainError("Captain checkout creation is incomplete; resume refused.")
        if (
            record["creator_session"] != meta["id"]
            or not checkout_identity.bindings_match(meta.get("checkout"), record["binding"])
            or record["phase"] in ("removing", "removed")
        ):
            raise CaptainError("Captain checkout is removed, pending removal or bound elsewhere.")
        captain_worktrees.validate(record, branch=False)
        reuse, endpoint = _workspace(record)
        generation = uuid4().hex
        captain_path = current.directory / "captain.json"
        captain = store.read_json(captain_path) if captain_path.exists() else {}
        # With no lease owner, replacing even a pending generation fences its late re-entry.
        store.write_json(
            captain_path, {**captain, "generation": generation, "resume_pending": True}
        )
        meta["captain_checkout_generation"] = generation
        store.write_json(current.meta_path, meta)
        record.update(
            generation=generation,
            phase="created",
            entered=False,
            resume=True,
            failure_reason=None,
            removal_request=None,
            removal_state=None,
            removal_error=None,
            removal_ignored=[],
            removal_ignored_omitted=0,
        )
        captain_worktrees.publish(project, record)
    return worktree_launch.dispatch(args, project, record, reuse=reuse, endpoint=endpoint)
