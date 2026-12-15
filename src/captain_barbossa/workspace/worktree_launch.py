"""Launch a registered captain checkout in its own verified Herdr root pane."""

import os
import shlex
import sys
from pathlib import Path

from ..checkout import captain_worktrees
from ..foundation import checkout_identity, runtime, sessions, store
from ..foundation.runtime import CaptainError
from . import onboarding

MARKER = "CAPTAIN_CHECKOUT_LAUNCH"
GENERATION = "CAPTAIN_CHECKOUT_GENERATION"


def _same_pane(record, pane):
    return all(
        record.get(key) and record[key] == pane.get(key)
        for key in ("workspace_id", "tab_id", "pane_id", "terminal_id")
    )


def _failure(project, record, exc):
    captain_worktrees.update(
        project,
        record["id"],
        record["generation"],
        phase="failed",
        preserve_launched=True,
        failure_reason=str(exc) or type(exc).__name__,
    )


def _script(args, project, record):
    command = [
        sys.executable,
        "-I",
        "-m",
        "captain_barbossa",
        "--session",
        record["creator_session"],
    ]
    for flag, value in (("--agent", args.agent), ("--prompt", args.prompt)):
        if value is not None:
            command.extend((flag, value))
    for name in ("no_plugins", "no_dashboard"):
        if getattr(args, name, False):
            command.append("--" + name.replace("_", "-"))
    environment = {
        "CAPTAIN_PROJECT": str(project),
        "CAPTAIN_SESSION": record["creator_session"],
        "CAPTAIN_STATE_ROOT": str(store.state_root()),
        "CAPTAIN_TEMP_ROOT": str(store.temp_root()),
        "CAPTAIN_BOOTSTRAPPED": "1",
        MARKER: record["id"],
        GENERATION: record["generation"],
    }
    lines = [
        "#!/bin/sh",
        "unset CAPTAIN_ROLE CAPTAIN_CREW CAPTAIN_INCARNATION CAPTAIN_ASSIGNMENT CAPTAIN_WORKTREE_ID",
    ]
    lines.extend(f"export {name}={shlex.quote(value)}" for name, value in environment.items())
    lines.append(f"cd {shlex.quote(record['path'])} || exit")
    lines.append("exec " + shlex.join(command))
    return "\n".join(lines) + "\n"


def start(args, project):
    """Only an outer launcher creates Git state; inner launches never repeat add -b."""
    if not sys.stdin.isatty():
        raise CaptainError("Launch --worktree from an interactive terminal.")
    runtime.executable("herdr")  # Fail before creating Git state if Herdr is unavailable.
    record = captain_worktrees.create(project, args.worktree, args.base, args.worktree_path)
    return dispatch(args, project, record)


def dispatch(args, project, record, *, reuse=False, endpoint=None):
    inside = runtime.in_workspace()
    try:
        if endpoint is None:
            onboarding.start_server()
        artifact = captain_worktrees.directory(project) / f"launch-{record['generation']}.sh"
        if artifact.exists():
            raise CaptainError("Captain checkout launch artifact already exists.")
        store.write_text(artifact, _script(args, project, record))
        route = endpoint
        endpoint = endpoint or {"socket_path": os.environ.get("HERDR_SOCKET_PATH")}
        if reuse:
            runtime.herdr("workspace", "focus", record["workspace_id"], endpoint=route)
            created = {"workspace_id": record["workspace_id"], "root_pane": record}
        else:
            created = runtime.herdr(
                "workspace",
                "create",
                "--cwd",
                record["path"],
                "--label",
                f"{Path(project).name}:{record['branch']}",
                "--focus",
                "--env",
                f"CAPTAIN_CHECKOUT_LAUNCHER={artifact}",
                endpoint=route,
            )
        root = created.get("root_pane", {})
        workspace = created.get("workspace_id") or root.get("workspace_id")
        pane_id = root.get("pane_id")
        record = captain_worktrees.update(
            project,
            record["id"],
            record["generation"],
            endpoint=endpoint,
            workspace_id=workspace,
            pane_id=pane_id,
            workspace_verified=False,
        )
        if not workspace or not pane_id:
            raise CaptainError("Herdr did not identify the new workspace and root pane.")
        pane = runtime.herdr("pane", "get", pane_id, endpoint=route).get("pane", {})
        if (
            pane.get("workspace_id") != workspace
            or pane.get("pane_id") != pane_id
            or not pane.get("tab_id")
            or not pane.get("terminal_id")
            or (root.get("tab_id") and root["tab_id"] != pane["tab_id"])
            or (root.get("terminal_id") and root["terminal_id"] != pane["terminal_id"])
        ):
            raise CaptainError("Herdr root terminal identity mismatch.")
        record = captain_worktrees.update(
            project,
            record["id"],
            record["generation"],
            endpoint=endpoint,
            workspace_verified=True,
            **{key: pane[key] for key in ("workspace_id", "tab_id", "pane_id", "terminal_id")},
        )
        if not _same_pane(
            record, runtime.herdr("pane", "get", pane_id, endpoint=route).get("pane", {})
        ):
            raise CaptainError("Herdr root terminal changed before launch.")
        runtime.herdr(
            "pane",
            "run",
            pane_id,
            f"/bin/sh {shlex.quote(str(artifact))}",
            expect_output=False,
            endpoint=route,
        )
        if not inside:
            runtime.herdr(interactive=True, endpoint=route)
        return record
    except BaseException as exc:
        _failure(project, record, exc)
        raise


def enter(args, pane, project, *, launch=None):
    """Hold the lease from before entry mutations through the native exec."""
    identifier = os.environ.get(MARKER)
    if not identifier:
        return
    record = captain_worktrees.read(project, identifier)
    directory = sessions.session_directory(project, record["creator_session"], create=True)
    with captain_worktrees.directory_lease(directory) as lease_fd:
        _enter(args, pane, project)
        if launch is not None:
            for key in (MARKER, GENERATION, "CAPTAIN_CHECKOUT_LAUNCHER"):
                os.environ.pop(key, None)
            return launch(args, pane, project, lease_fd=lease_fd)


def _enter(args, pane, project):
    """Consume a launch generation once, only in its recorded root terminal and checkout."""
    identifier = os.environ.get(MARKER)
    if not identifier:
        return
    record = captain_worktrees.read(project, identifier)
    try:
        if record["generation"] != os.environ.get(GENERATION):
            raise CaptainError("Stale captain checkout launch generation.")
        with store.lock(
            captain_worktrees.directory(project) / f"launch-{record['generation']}.lock"
        ):
            record = captain_worktrees.read(project, identifier)
            if record["phase"] != "created" or record.get("entered"):
                raise CaptainError("Captain checkout launch was already consumed or failed.")
            if not record.get("workspace_verified") or not _same_pane(record, pane):
                raise CaptainError("Captain checkout re-entry is not in its owned root terminal.")
            socket = (record.get("endpoint") or {}).get("socket_path")
            if socket and socket != os.environ.get("HERDR_SOCKET_PATH"):
                raise CaptainError("Captain checkout Herdr endpoint changed.")
            checkout = captain_worktrees.validate(record, branch=not record.get("resume"))
            if args.session != record["creator_session"] or Path.cwd().resolve() != checkout:
                raise CaptainError("Captain checkout re-entry session or cwd changed.")
            local = checkout_identity.bind(sessions.local_checkout(project.resolve()))
            if not checkout_identity.bindings_match(local, record["binding"]):
                raise CaptainError("Creator session is bound to another checkout.")
            captain_worktrees.update(
                project,
                identifier,
                record["generation"],
                entered=True,
                endpoint={"socket_path": os.environ.get("HERDR_SOCKET_PATH")},
            )
            if record.get("resume"):
                current = sessions.read_session(project, args.session)
                with (
                    store.lock(current.directory / "session.lock"),
                    sessions.crew_meta(current.directory) as meta,
                ):
                    generation = meta.get("captain_checkout_generation")
                    binding = meta.get("checkout")
                    if generation != record["generation"] or not checkout_identity.bindings_match(
                        binding, record["binding"]
                    ):
                        raise CaptainError("Stale or replaced session checkout during resume.")
                    meta["workspace"] = pane["workspace_id"]
            current = sessions.session(project, pane, args.session, create=True)
            with sessions.crew_meta(current.directory) as meta:
                if not checkout_identity.bindings_match(meta.get("checkout"), record["binding"]):
                    raise CaptainError("Creator session is bound to another checkout.")
                meta["captain_checkout"] = identifier
                meta["captain_checkout_generation"] = record["generation"]
    except BaseException as exc:
        _fail_if_current(project, record, exc)
        raise


def _fail_if_current(project, record, exc):
    # A stale generation must never change the live generation's journal.
    if record["generation"] == os.environ.get(GENERATION) and not record.get("entered"):
        _failure(project, record, exc)


def entry_failed(project, exc):
    record = captain_worktrees.read(project, os.environ.get(MARKER))
    directory = sessions.locate(project, record["creator_session"]) or (
        store.read_storage(store.state_root(), project) / "sessions" / record["creator_session"]
    )
    if directory.exists():
        try:
            with captain_worktrees.directory_lease(directory):
                record = captain_worktrees.read(project, record["id"])
                _fail_if_current(project, record, exc)
        except CaptainError:
            return  # A live entry owns its journal; a rejected contender cannot change it.
    else:
        _fail_if_current(project, record, exc)


def launched(current, generation):
    identifier = current.meta.get("captain_checkout")
    if not identifier:
        return
    project = Path(current.meta["project"])
    record = captain_worktrees.read(project, identifier)
    captain_worktrees.validate(record, branch=not record.get("resume"))
    captain_worktrees.update(
        project,
        identifier,
        current.meta["captain_checkout_generation"],
        phase="launched",
        captain_generation=generation,
    )


def failed(current, exc):
    identifier = current.meta.get("captain_checkout")
    if identifier:
        project = Path(current.meta["project"])
        captain_worktrees.update(
            project,
            identifier,
            current.meta["captain_checkout_generation"],
            phase="failed",
            failure_reason=str(exc),
        )
