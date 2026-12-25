"""Session retention: prune old session directories with no live agent or unresolved work."""

import shutil
import time
from contextlib import nullcontext
from pathlib import Path

from .. import lifetime
from ..checkout import captain_worktrees, results, worktrees
from ..foundation import crew_server, hosts
from ..foundation.runtime import HERDR_ERRORS, CaptainError, herdr
from ..foundation.sessions import Session, crew_prefix, newest_mtime, session_directories
from ..foundation.store import lock, read_json
from ..native import native_history
from . import retirement

PRUNE_DAYS = 7


def live_agents():
    """Terminal IDs and agent names Herdr reports, or None if liveness is unknown."""
    try:
        response = herdr("agent", "list", timeout=10)
    except HERDR_ERRORS:
        return None
    agents = response.get("agents") if isinstance(response, dict) else None
    if not isinstance(agents, list):
        return None
    terminal_ids, names = set(), set()
    for agent in agents:
        if not isinstance(agent, dict):
            return None
        terminal_id, name = agent.get("terminal_id"), agent.get("name")
        if terminal_id is None and name is None:
            return None
        for value, identities in ((terminal_id, terminal_ids), (name, names)):
            if value is not None:
                if not isinstance(value, str) or not value.strip():
                    return None
                identities.add(value)
    return terminal_ids, names


def session_terminal_id(directory):
    """The captain's recorded Herdr terminal ID, or None if never recorded.

    Pane IDs are position-in-layout and Herdr recycles them across terminals, so
    liveness cannot key on the pane; the terminal ID is stable for the process.
    """
    path = directory / "captain.json"
    if not path.is_file():
        return None
    try:
        data = read_json(path)
    except CaptainError:
        return None
    terminal_id = data.get("terminal_id") if isinstance(data, dict) else None
    return terminal_id if isinstance(terminal_id, str) else None


def unresolved(directory):
    """Whether a session holds work or an outcome nobody has received yet, kept at any age.

    A dismissed crew can receive nothing more, so only live roster entries count. State
    that cannot be read cannot prove there is nothing left, so it counts too.
    """
    try:
        path = directory / "session.json"
        meta = read_json(path) if path.exists() else {}
        records, unreadable = captain_worktrees.inventory(Path(meta["project"]))
        if unreadable or captain_worktrees.referenced(meta, records):
            return True
        roster = meta.get("crew", {})
        current = Session(directory, meta)
        if any(
            record.get("herdr")
            and record.get("status") != "dismissed"
            and crew_server.running(record["herdr"]) is not False
            for record in roster.values()
        ):
            return True
        lifetimes = directory / "lifetimes"
        if (
            (lifetimes.exists() or lifetimes.is_symlink()) and lifetime.pending(directory)
        ) or native_history.pending(directory):
            return True
        records = worktrees.inventory(current)
        if any(record["phase"] != "removed" for record in records):
            return True
        manifests = results.inventory(current)
        if any(
            item["worktree_id"] not in {record["id"] for record in records} for item in manifests
        ):
            return True
        path = directory / "protocol.json"
        state = read_json(path) if path.exists() else {}
        for crew_id, assignment_id in state.get("active", {}).items():
            record = roster.get(crew_id)
            assignment = state["assignments"].get(assignment_id)
            if not assignment:
                continue
            if record is None:
                # Reserved before its roster entry: a recruit that died part-way.
                if assignment["state"] != "done":
                    return True
                continue
            dismissed = record.get("status") == "dismissed"
            if dismissed or assignment["incarnation_id"] != record.get("incarnation_id"):
                continue
            if (
                assignment["state"] != "done"
                or assignment["pending"]
                or assignment["ack_seq"] < len(assignment["notices"])
            ):
                return True
    except (*HERDR_ERRORS, ValueError, AttributeError, KeyError, TypeError):
        return True
    return False


def _app_absent(directory, meta):
    """Saved Core absence, never missing app membership or an unreachable endpoint."""
    captain = read_json(directory / "captain.json")
    records = [captain, *meta.get("crew", {}).values()]
    for record in records:
        if record.get("status") == "dismissed":
            continue
        if not record.get("host"):
            return False
        host, terminal = hosts.restore(record)
        if host.name != "herdr-app" or not host.terminal_absent(terminal):
            return False
    return True


def prune_sessions(project, days=PRUNE_DAYS, current=None):
    registry = captain_worktrees.directory(project)
    guard = lock(registry / "registry.lock") if registry.exists() else nullcontext()
    with guard:
        return _prune_sessions(project, days, current)


def _prune_sessions(project, days, current):
    """Remove session directories older than `days` that hold no live Herdr agent and no
    unresolved work, in both the durable and the legacy temp root.

    Skip pruning if Herdr does not provide valid liveness data. Returns the directories removed.
    """
    directories = [path for path in session_directories(project) if path.name != current]
    if not directories:
        return []
    agents, queried = None, False
    cutoff = time.time() - days * 86400
    removed = []
    for directory in directories:
        if newest_mtime(directory) >= cutoff:
            continue
        with lock(directory / "session.lock"):
            activity = newest_mtime(directory)
            if activity >= cutoff:
                continue
            try:
                meta = read_json(directory / "session.json")
                retirement.retry_history(Session(directory, meta))
                if unresolved(directory):
                    continue
                if meta.get("host"):
                    if not _app_absent(directory, meta):
                        continue
                else:
                    if not queried:
                        agents, queried = live_agents(), True
                    if agents is None:
                        continue
                    terminal_ids, names = agents
                    prefix = crew_prefix(directory.name)
                    terminal_id = session_terminal_id(directory)
                    if (terminal_id and terminal_id in terminal_ids) or any(
                        name.startswith(prefix) for name in names
                    ):
                        continue
                if crew_server.record(directory):
                    # Crew left on it are only those unresolved() proved not_running.
                    with lock(directory / "crew.lock"):
                        crew_server.stop(directory)
                    crew_server.close_panel(crew_server.launch_record(directory))
            except (*HERDR_ERRORS, ValueError, AttributeError, KeyError, TypeError):
                continue
            shutil.rmtree(directory, ignore_errors=True)
            if not directory.exists():
                removed.append(directory)
    return removed
