"""Conservative, journaled removal of registered captain checkouts; branches survive."""

import time
from contextlib import ExitStack
from pathlib import Path
from uuid import uuid4

from .. import lifetime
from ..checkout import captain_worktrees
from ..coordination import background_state
from ..coordination.crew import Crew
from ..foundation import crew_server, processes, runtime, safe_read, sessions, store
from ..foundation.runtime import HERDR_ERRORS, CaptainError


def find(project, name):
    try:
        path = captain_worktrees.record_path(project, name)
    except CaptainError:
        path = None
    if path is not None and (path.exists() or path.is_symlink()):
        return captain_worktrees.read(project, name)
    records, unreadable = captain_worktrees.inventory(project)
    if unreadable:
        raise CaptainError(
            "Cannot identify checkout branch with unreadable records: "
            f"{captain_worktrees.format_unreadable(unreadable)}"
        )
    matches = [row for row in records if row["branch"] == name]
    retained = [row for row in matches if row["phase"] != "removed"]
    matches = retained or matches
    if len(matches) != 1:
        raise CaptainError("Name must identify exactly one registered captain checkout.")
    return matches[0]


def _close_workspace(project, record):
    """Release an idle owned shell before Git removal, never other panes or jobs."""
    if not record.get("workspace_id"):
        return
    try:
        endpoint = record.get("endpoint") or {"socket_path": None}
        rows = runtime.herdr("workspace", "list", endpoint=endpoint).get("workspaces")
        if not isinstance(rows, list) or any(
            not isinstance(row, dict) or not row.get("workspace_id") for row in rows
        ):
            raise CaptainError("workspace liveness is unknown")
        if not any(row["workspace_id"] == record["workspace_id"] for row in rows):
            record["workspace_cleanup"] = "absent"
            return
        if not record.get("workspace_verified"):
            raise CaptainError("workspace ownership is unverified")
        panes = runtime.herdr(
            "pane", "list", "--workspace", record["workspace_id"], endpoint=endpoint
        ).get("panes")
        keys = ("workspace_id", "tab_id", "pane_id", "terminal_id")
        if not isinstance(panes, list) or len(panes) != 1 or not isinstance(panes[0], dict):
            raise CaptainError("workspace contains other or unknown terminals")
        if any(not record.get(key) or panes[0].get(key) != record[key] for key in keys):
            raise CaptainError("workspace root terminal changed")
        agents = runtime.herdr("agent", "list", endpoint=endpoint).get("agents")
        if not isinstance(agents, list) or any(
            not isinstance(agent, dict)
            or not agent.get("terminal_id")
            or agent["terminal_id"] == record["terminal_id"]
            for agent in agents
        ):
            raise CaptainError("workspace root agent is live or unknown")
        info = runtime.herdr(
            "pane", "process-info", "--pane", record["pane_id"], endpoint=endpoint
        ).get("process_info", {})
        if not isinstance(info, dict):
            raise CaptainError("root terminal process information is unknown")
        shell = info.get("shell_pid")
        foreground = info.get("foreground_processes")
        if (
            type(shell) is not int
            or shell <= 0
            or info.get("pane_id") != record["pane_id"]
            or info.get("foreground_process_group_id") != shell
            or not isinstance(foreground, list)
            or len(foreground) != 1
            or not isinstance(foreground[0], dict)
            or foreground[0].get("pid") != shell
        ):
            raise CaptainError("owned root terminal is not an idle shell")
        children = processes.capture(
            project, [runtime.executable("ps"), "-axo", "ppid="], timeout=3
        )
        parents = [int(pid) for pid in children.stdout.split()]
        if children.returncode or not parents or shell in parents:
            raise CaptainError("owned root shell has children or unknown process state")
        if set(lifetime.cwd_holders(Path(record["path"]))) - {shell}:
            raise CaptainError("other processes still use the checkout; workspace retained")
        pane = runtime.herdr("pane", "get", record["pane_id"], endpoint=endpoint).get("pane")
        if not isinstance(pane, dict) or any(pane.get(key) != record[key] for key in keys):
            raise CaptainError("workspace root changed before close")
        runtime.herdr("workspace", "close", record["workspace_id"], endpoint=endpoint)
        record["workspace_cleanup"] = "closed"
        captain_worktrees.publish(project, record)
        deadline = time.monotonic() + 3
        while lifetime.cwd_holders(Path(record["path"])):
            if time.monotonic() >= deadline:
                raise CaptainError("checkout cwd holders remain after workspace close")
            time.sleep(0.05)
    except (*HERDR_ERRORS, KeyError, TypeError, ValueError) as exc:
        record["removal_state"] = f"blocked; workspace cleanup: {exc}"
        captain_worktrees.publish(project, record)
        raise CaptainError(str(exc)) from exc


def _contents(record, confirm_ignored):
    root = captain_worktrees.validate(record, branch=False)
    if root == Path(record["project"]):
        raise CaptainError("The main checkout cannot be removed.")
    if (Path(record["binding"]["gitdir"]) / "locked").exists():
        raise CaptainError("Git has locked this worktree.")
    safe_read.validate_git_config(Path(record["project"]))
    safe_read.validate_git_config(root)
    if not captain_worktrees.git(
        root, "for-each-ref", "--contains=HEAD", "--format=%(refname)", "refs/heads", "refs/tags"
    ).strip():
        raise CaptainError("Checkout HEAD has unprotected commits; create a branch before removal.")
    entries = captain_worktrees.git(root, "ls-files", "-v", "-z").split(b"\0")
    if any(entry and (entry[:1].islower() or entry[:1] == b"S") for entry in entries):
        raise CaptainError("Index has assume-unchanged or skip-worktree entries; clear them first.")
    if captain_worktrees.git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all"):
        raise CaptainError("Checkout has staged, unstaged or untracked changes.")
    ignored = (
        captain_worktrees.git(
            root, "ls-files", "--others", "--ignored", "--exclude-standard", "--directory", "-z"
        )
        .decode(errors="replace")
        .split("\0")
    )
    ignored = [name for name in ignored if name]
    record.update(removal_ignored=ignored, removal_ignored_omitted=0)
    if ignored and not confirm_ignored:
        sample = [
            name[: captain_worktrees.IGNORED_PATH_LIMIT]
            for name in ignored[: captain_worktrees.IGNORED_LIMIT]
        ]
        omitted = len(ignored) - len(sample)
        suffix = f" and {omitted} more" if omitted else ""
        raise CaptainError(
            f"Ignored content would be deleted ({len(ignored)} entries); "
            f"repeat with --confirm-ignored: {sample!r}{suffix}"
        )
    return root


def _users(project, record, stack, watcher_session, leased_session=None):
    for directory in sessions.session_directories(project):
        if (
            directory.name == record["creator_session"]
            and not record.get("entered")
            and not (directory / "session.json").exists()
        ):
            if directory.name != leased_session:
                stack.enter_context(captain_worktrees.directory_lease(directory))
            if {path.name for path in directory.iterdir()} <= {"captain-launch.lock"}:
                continue  # Only the leased, never-entered reservation can lack metadata.
        meta = store.read_json(directory / "session.json")
        if (meta.get("checkout") or {}).get("path", meta.get("project")) != record["path"]:
            continue
        current = sessions.Session(directory, meta)
        if current.meta["id"] not in (watcher_session, leased_session):
            stack.enter_context(captain_worktrees.directory_lease(directory))
        stack.enter_context(store.lock(directory / "crew.lock"))
        current = sessions.Session(directory, store.read_json(directory / "session.json"))
        refs = {path.stem for path in (directory / "lifetimes").glob("*.json")}
        for crew in Crew.members(current):
            if crew.is_background and background_state.alive(crew):
                raise CaptainError("A background crew owner still uses the checkout.")
            if not crew.is_dismissed:
                raise CaptainError("Crew may still use the checkout; dismiss them first.")
            if not crew.record.get("lifetime_id"):
                raise CaptainError("Crew shutdown evidence is missing; retaining checkout.")
            refs.add(crew.record["lifetime_id"])
        for ref in sorted(refs):
            managed = lifetime.read(current, ref)
            verdict = lifetime.check(
                current,
                ref,
                crew_id=managed["crew_id"],
                incarnation_id=managed["incarnation_id"],
                root=managed["root"],
                worktree=managed["worktree_id"],
                scope="worktree",
            )
            if not verdict.ok:
                raise CaptainError(f"Managed writer shutdown is unproven: {verdict.reason}")
        server = crew_server.record(directory)
        if server and not server.get("deleted"):
            raise CaptainError("The panel crew server is retained; retaining checkout.")
        captain_path = directory / "captain.json"
        captain = store.read_json(captain_path) if captain_path.exists() else {}
        terminal = captain.get("terminal_id")
        if captain.get("provider") and not terminal:
            raise CaptainError("Captain terminal identity is missing; retaining checkout.")
        if terminal and current.meta["id"] != watcher_session:
            agents = runtime.herdr(
                "agent", "list", endpoint=record.get("endpoint") or {"socket_path": None}
            ).get("agents")
            if not isinstance(agents, list) or any(
                not isinstance(agent, dict) or not agent.get("terminal_id") for agent in agents
            ):
                raise CaptainError("Captain terminal liveness is unknown.")
            if any(agent["terminal_id"] == terminal for agent in agents):
                raise CaptainError("A live captain still uses the checkout.")


def remove(project, name, *, confirm_ignored=False, current=None, watcher=None):
    """Queue a self request, otherwise remove only after every owner is accounted for."""
    project = Path(project).resolve()
    with store.lock(captain_worktrees.directory(project) / "registry.lock"), ExitStack() as leases:
        record = find(project, name)
        leased_session = None
        if watcher is not None:
            request = record.get("removal_request") or {}
            if (
                request.get("generation") != record["generation"]
                or request.get("captain_generation") != watcher[1]
                or request.get("session") != watcher[0]
            ):
                return record
            confirm_ignored = request.get("confirm_ignored", False)
        if record["phase"] == "removed":
            return record
        if record["phase"] == "reserved":
            raise CaptainError("Captain checkout creation is incomplete; removal refused.")
        if record["phase"] == "created":
            directory = sessions.session_directory(project, record["creator_session"], create=True)
            leases.enter_context(captain_worktrees.directory_lease(directory))
            leased_session = record["creator_session"]
            record.update(
                generation=uuid4().hex,
                phase="failed",
                entered=False,
                failure_reason="Abandoned pending launch invalidated for removal.",
            )
            captain_worktrees.publish(project, record)
        if (
            record["phase"] == "removing"
            and not captain_worktrees.plain_path(record["path"]).exists()
            and not captain_worktrees.plain_path(record["binding"]["gitdir"]).exists()
        ):
            record.update(
                phase="removed",
                removal_request=None,
                removal_error=None,
                removal_state="removed; branch kept; workspace retained",
            )
            captain_worktrees.publish(project, record)
            return record
        request = {
            "generation": record["generation"],
            "captain_generation": record.get("captain_generation"),
            "session": record["creator_session"],
            "confirm_ignored": confirm_ignored,
        }
        record.update(removal_request=request, removal_error=None)
        captain_worktrees.publish(project, record)
        try:
            root = _contents(record, confirm_ignored)
            if (
                current is not None
                and current.meta.get("captain_checkout") == record["id"]
                and Path.cwd().resolve() == root
            ):
                captain = store.read_json(current.directory / "captain.json")
                if (
                    current.meta.get("captain_checkout_generation") != record["generation"]
                    or captain.get("generation") != record.get("captain_generation")
                    or not record.get("captain_generation")
                ):
                    raise CaptainError("Cannot queue removal for a stale captain generation.")
                record["removal_state"] = "queued; exit the captain to attempt removal"
                captain_worktrees.publish(project, record)
                return record
            with ExitStack() as stack:
                _users(project, record, stack, watcher[0] if watcher else None, leased_session)
                _close_workspace(project, record)
                holders = lifetime.cwd_holders(root)
                if holders:
                    raise CaptainError(f"Processes still have cwd in the checkout: {holders}")
                with store.lock(store.state_storage(project) / "git.lock"):
                    root = _contents(record, confirm_ignored)
                    record.update(phase="removing", removal_state="removing")
                    captain_worktrees.publish(project, record)
                    captain_worktrees.git(project, "worktree", "remove", root)
                    if root.exists() or Path(record["binding"]["gitdir"]).exists():
                        raise CaptainError("Git removal is incomplete; retaining journal.")
                    record.update(
                        phase="removed",
                        removal_request=None,
                        removal_state="removed; branch kept; workspace "
                        + record.get("workspace_cleanup", "retained"),
                    )
                    captain_worktrees.publish(project, record)
            return record
        except (*HERDR_ERRORS, KeyError, TypeError, ValueError) as exc:
            record.update(removal_error=str(exc), removal_state="blocked")
            captain_worktrees.publish(project, record)
            raise


def after_exit(project, session_id, generation):
    """Called by the lease-owning watcher, outside the checkout, never on ordinary exit."""
    current = sessions.read_session(project, session_id)
    identifier = current.meta.get("captain_checkout")
    if not identifier:
        return
    record = captain_worktrees.read(project, identifier)
    if not record.get("removal_request"):
        return
    try:
        remove(project, identifier, watcher=(session_id, generation))
    except HERDR_ERRORS:
        pass  # The durable blocker is shown by recover and a later remove retries it.
