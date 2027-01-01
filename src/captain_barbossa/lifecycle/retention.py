"""Session retention: prune old session directories with no live agent or unresolved work."""

import os
import shutil
import subprocess
import sys
import time
from collections import Counter
from contextlib import ExitStack
from pathlib import Path

from .. import lifetime
from ..checkout import captain_worktrees, results, worktrees
from ..foundation import crew_server, hosts, store
from ..foundation.runtime import HERDR_ERRORS, CaptainError, herdr
from ..foundation.sessions import (
    SESSION_ID,
    Session,
    crew_prefix,
    newest_mtime,
    session_bases,
    session_directories,
)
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


def log(project, event, **details):
    """Best-effort bounded housekeeping journal, outside removable sessions."""
    try:
        path = store.state_storage(project) / "prune.json"
        with lock(path.with_suffix(".log.lock"), timeout=0):
            try:
                rows = read_json(path, max_bytes=65536)
                if not isinstance(rows, list):
                    rows = []
            except CaptainError:
                rows = []
            row = {"time": time.time(), "event": event, "detail": str(details)[:1500]}
            store.write_json(path, [*rows[-31:], row])
    except (CaptainError, OSError):
        pass


def start_prune(project, current):
    """Launch one detached pass; never wait or pass a launch lease to the child."""
    try:
        subprocess.Popen(
            [sys.executable, "-P", "-m", __name__, str(project), current],
            cwd=project,
            env={
                **os.environ,
                "CAPTAIN_STATE_ROOT": str(store.state_root()),
                "CAPTAIN_TEMP_ROOT": str(store.temp_root()),
            },
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            start_new_session=True,
        )
    except Exception as exc:
        log(project, "spawn-failed", error=str(exc))


def prune_sessions(project, days=PRUNE_DAYS, current=None):
    with ExitStack() as locks:
        try:
            locks.enter_context(lock(store.state_storage(project) / "prune.lock", timeout=0))
        except CaptainError as exc:
            if isinstance(exc.__cause__, BlockingIOError):
                log(project, "already-running")
                raise CaptainError("Session cleanup already in progress; try again later.") from exc
            raise
        log(project, "started")
        try:
            removed = _prune_sessions(project, days, current)
        except Exception as exc:
            log(project, "failed", error=str(exc))
            raise
        log(project, "completed", removed=len(removed))
        return removed


def _registry_stamp(project):
    # Registry records are atomically replaced; the directory also detects new records.
    directory = captain_worktrees.directory(project)
    if not directory.exists():
        return None
    info = directory.stat()
    return info.st_ino, info.st_mtime_ns, info.st_ctime_ns


def _opened(directory):
    try:
        return (directory / "active.json").stat().st_mtime_ns
    except FileNotFoundError:
        return None


def _delete_retired(project, directory):
    try:
        if crew_server.record(directory):
            crew_server.stop(directory)
            crew_server.close_panel(crew_server.launch_record(directory))
        shutil.rmtree(directory)
        return True
    except (*HERDR_ERRORS, ValueError, AttributeError, KeyError, TypeError) as exc:
        log(project, "delete-pending", session=directory.name, error=str(exc))
        return False


def _prune_sessions(project, days, current):
    """Remove session directories older than `days` that hold no live Herdr agent and no
    unresolved work, in both the durable and the legacy temp root.

    Skip pruning if Herdr does not provide valid liveness data. Returns the directories removed.
    """
    for base in session_bases(project):
        for retired in (base / "sessions").glob(".pruned-*"):
            if (
                SESSION_ID.fullmatch(retired.name.removeprefix(".pruned-"))
                and retired.is_dir()
                and not retired.is_symlink()
            ):
                _delete_retired(project, retired)
    directories = list(session_directories(project))
    if not directories:
        return []
    agents, queried = None, False
    cutoff = time.time() - days * 86400
    removed = []
    for directory in directories:
        opened = _opened(directory)
        last_activity = newest_mtime(directory)
        old = last_activity < cutoff
        try:
            meta = read_json(directory / "session.json")
            outcomes = retirement.retry_history(Session(directory, meta), automatic=True)
            if outcomes:
                guardians = [
                    row["guardian_coverage"] for row in outcomes if row.get("guardian_coverage")
                ]
                log(
                    project,
                    "history-retry",
                    session=directory.name,
                    total=len(outcomes),
                    states=dict(Counter(row.get("state") for row in outcomes)),
                    reasons=dict(Counter(row.get("reason") for row in outcomes)),
                    guardians=dict(
                        Counter((row.get("state"), row.get("reason")) for row in guardians)
                    ),
                )
            if directory.name == current or not old or newest_mtime(directory) != last_activity:
                continue
            # Include bookkeeping here so any concurrent writer invalidates the evidence.
            activity = newest_mtime(directory, include_cleanup=True)
            registry = _registry_stamp(project)
            if _opened(directory) != opened:
                continue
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
            retired = directory.with_name(f".pruned-{directory.name}")
            with ExitStack() as locks:
                registry_dir = captain_worktrees.directory(project)
                if registry_dir.exists():
                    locks.enter_context(lock(registry_dir / "registry.lock", timeout=0))
                locks.enter_context(lock(directory / "session.lock", timeout=0))
                if (
                    newest_mtime(directory, include_cleanup=True) != activity
                    or _registry_stamp(project) != registry
                    or _opened(directory) != opened
                ):
                    continue
                directory.rename(retired)
            if _delete_retired(project, retired):
                removed.append(directory)
        except (*HERDR_ERRORS, ValueError, AttributeError, KeyError, TypeError) as exc:
            log(project, "retained", session=directory.name, error=str(exc))
    return removed


if __name__ == "__main__":
    try:
        prune_sessions(Path(sys.argv[1]), current=sys.argv[2])
    except Exception as error:
        log(Path(sys.argv[1]), "worker-failed", error=str(error))
        sys.exit(1)
