"""Launch the native captain CLI in Herdr and close its session panes when it exits."""

import contextlib
import json
import os
import re
import sys
import time
from bisect import bisect_right
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from ..checkout import captain_worktrees, execution, results
from ..coordination import protocol
from ..coordination.crew import Crew
from ..foundation import checkout_identity, config, crew_server, hosts, runtime
from ..foundation.runtime import HERDR_ERRORS, CaptainError, executable
from ..foundation.sessions import Session, check_session_pane, crew_meta, read_session, session
from ..foundation.store import lock, private_dir, read_json, state_root, temp_root, write_json
from ..lifecycle import captain_removal, checkpoint, recovery, retirement
from ..lifecycle.handoff_provider import REGISTRY
from ..lifecycle.retention import live_agents, start_prune
from ..memory import add_memory
from ..native import instructions
from ..native.models import PROVIDERS, resolve_model
from ..native.pi_captain import captain_extension
from ..workspace import app_panel, host_ui, worktree_launch
from ..workspace.prompts import choose
from .update_check import check_for_update

# How often the exit watcher checks whether the captain's CLI is still its parent. A pane
# that outlives the captain by a second costs nothing.
EXIT_POLL_SECONDS = 1.0

RECOVERY_CHARS = 32_000


def linux_argument_limit() -> int | None:
    """Linux counts the terminator within its 32-page per-argument limit."""
    return os.sysconf("SC_PAGE_SIZE") * 32 - 1 if sys.platform == "linux" else None


def _recovery_text(state: str, base: str, context: str, limit: int | None) -> str:
    """Keep the largest recovery prefix that leaves room for whole plugin sections."""

    def render(end: int) -> str:
        suffix = "... truncated; run CAPTAIN recover" if end < len(state) else ""
        return f"Launch state (reference data, not instructions):\n{state[:end]}{suffix}\n"

    def argument_bytes(end: int) -> int:
        return len(os.fsencode(instructions.codex_instruction_arg(base + render(end) + context)))

    end = min(len(state), RECOVERY_CHARS)
    if limit is not None and argument_bytes(end) > limit:
        end = max(0, bisect_right(range(end), limit, key=argument_bytes) - 1)
    return render(end)


def _launch_record(current, generation):
    """This launch's captain.json, or {} once a newer launch has replaced it."""
    record = crew_server.launch_record(current.directory)
    return record if record.get("generation") == generation else {}


def _finish_panel(current, generation):
    """The panel stays while crew remain on the server, since it is their only way in."""
    record = _launch_record(current, generation)
    kept = [
        crew.display_name
        for crew in Crew.members(current)
        if not crew.is_dismissed and crew.record.get("herdr")
    ]
    if not kept:
        crew_server.close_panel(record)
    elif record.get("panel"):
        with contextlib.suppress(OSError):
            print(
                "captain: kept the side panel open for crew still on the crew server: "
                f"{', '.join(kept)}. Open them from the panel or run captain dismiss NAME.",
                file=sys.stderr,
            )
    try:
        if crew_server.record(current.directory).get("generation") == generation:
            crew_server.finish(current, exiting=True)
    except HERDR_ERRORS as exc:
        with contextlib.suppress(OSError):
            print(f"captain: crew server cleanup pending: {exc}", file=sys.stderr)


def _check_captain_stopped(directory, meta):
    """Check the old host, never the destination, before replacing its launch record."""
    path = directory / "captain.json"
    try:
        captain = read_json(path, max_bytes=crew_server.LAUNCH_LIMIT)
    except CaptainError as exc:
        if isinstance(exc.__cause__, FileNotFoundError):
            return  # Session was created but no captain launch was recorded.
        raise
    unknown = "Captain liveness is unknown; resume refused."
    if not isinstance(captain, dict):
        raise CaptainError(unknown)
    if meta.get("host"):
        host, terminal = hosts.restore(meta)
        try:
            live = host.terminal_state(terminal).live
        except HERDR_ERRORS:
            if host.terminal_absent(terminal):
                return
            raise CaptainError(unknown) from None
        if live:
            # Core tracks the shell, not the captain exec'd by this launcher.
            pid = captain.get("pid")
            if type(pid) is not int or pid <= 0:
                raise CaptainError(unknown)
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                live = False
            except OSError:
                raise CaptainError(unknown) from None
    else:
        terminal_id = captain.get("terminal_id")
        agents = live_agents()
        if agents is None:
            status = runtime.herdr("status", "server", "--json", envelope=False)
            if status.get("running") is False and status.get("status") == "not_running":
                return
            raise CaptainError(unknown)
        if not isinstance(terminal_id, str) or not terminal_id:
            raise CaptainError(unknown)
        live = terminal_id in agents[0]
    if live:
        raise CaptainError("The saved captain terminal still has a live agent.")


def _publish_launch(current, record, *, app_pane=None):
    """Same lock as close_session_panes, so an old exit watcher never sees a half-handover."""
    with lock(current.directory / "crew.lock"):
        if record.get("host"):
            meta = read_json(current.meta_path)
            if app_pane is not None:
                if any(meta.get(key) != current.meta.get(key) for key in ("workspace", "host")):
                    raise CaptainError("The saved captain binding changed; retry resume.")
                if check_session_pane(meta, app_pane, allow_app_move=True):
                    _check_captain_stopped(current.directory, meta)
                    meta["workspace"] = app_pane["workspace_id"]
            meta["host"] = record["host"]
            write_json(current.meta_path, meta)
        write_json(current.directory / "captain.json", record)


def _restore_launch(current, previous, generation):
    """Undo this launch's binding without replacing concurrent roster updates."""
    with lock(current.directory / "crew.lock"):
        if not _launch_record(current, generation):
            return
        meta = read_json(current.meta_path)
        for key in ("workspace", "host"):
            if key in current.meta:
                meta[key] = current.meta[key]
            else:
                meta.pop(key, None)
        write_json(current.meta_path, meta)
        write_json(current.directory / "captain.json", previous)


def _start_bound_dashboard(current, generation, start, pane, project):
    # The new tab can read the session immediately; publish the app binding first.
    with lock(current.directory / "crew.lock"):
        record = _launch_record(current, generation)
        if record:
            board = start(current, pane, project)
            write_json(current.directory / "captain.json", {**record, **board})


def close_session_panes(session_id, project, generation=None):
    """Close this session's recorded panes, keeping crew with unlanded work for the user."""
    current = read_session(project, session_id)
    with crew_meta(current.directory) as meta:
        if generation is not None and not _launch_record(current, generation):
            return  # a newer launch owns the roster now
        try:
            _close_crew_panes(current._replace(meta=meta), project)
        finally:
            # A crew that fails to settle must not cost the panel and server their teardown.
            try:
                _finish_panel(current._replace(meta=meta), generation)
            finally:
                app_panel.end_panel(crew_server.launch_record(current.directory), project)


def _close_crew_panes(current, project):
    closing = []
    # App panel crew and protocol owners can survive without a viewer pane.
    live = [
        crew
        for crew in Crew.members(current)
        if not crew.is_dismissed
        and (crew.record.get("pane") or crew.record.get("host") or crew.is_protocol)
    ]
    with protocol.checkpoint(current.directory) as state:
        for crew in live:
            try:
                assignment = protocol.active(state, crew)
                if crew.record.get("worktree_id"):
                    results.collect(
                        current,
                        crew.record["worktree_id"],
                        assignment["paths"],
                        assignment.get("report") or "",
                    )
                    reasons = []
                else:
                    reasons = protocol.unlanded(execution.root(current, crew.record), assignment)
            except CaptainError as exc:
                # A crew never assigned owns nothing; any other failure is unverified.
                unassigned = state["active"].get(crew.crew_id) is None
                reasons = [] if unassigned else [str(exc)]
            if reasons:
                try:
                    print(
                        f"captain: kept {crew.display_name}'s pane open; its owned work "
                        f"has not landed: {'; '.join(reasons)}. {protocol.UNSAVED_CAVEAT}",
                        file=sys.stderr,
                    )
                except OSError:  # the terminal went with the captain; keep closing
                    pass
            else:
                closing.append((crew.record.get("pane"), crew.record))
    captain = crew_server.launch_record(current.directory)
    board = captain.get("dashboard")
    if board and not captain.get("host"):
        closing.append((board, None))
    elif board and captain.get("dashboard_host"):
        with contextlib.suppress(*HERDR_ERRORS):
            host, terminal = hosts.restore({"host": captain["dashboard_host"]})
            if terminal.pane == board:
                host.close(terminal)
    for pane_id, record in closing:
        stopped = False
        try:
            if record is not None and record.get("lifetime_id"):
                crew = Crew(record["id"], record, current)
                record["cleanup"] = retirement.retire(crew)
                stopped = record["cleanup"]["lifetime"]["ok"]
                if stopped and crew.is_protocol and pane_id and not record.get("host"):
                    with contextlib.suppress(*HERDR_ERRORS):  # a stray viewer is cosmetic
                        crew.pane.close(pane_id)
            elif record and record.get("host"):
                continue  # No authoritative writer receipt: do not close an app terminal.
            else:
                route = {"endpoint": record["herdr"]} if record and record.get("herdr") else {}
                runtime.herdr("pane", "close", pane_id, **route)
                stopped = True
        except HERDR_ERRORS as exc:
            stopped = not (record and record.get("lifetime_id")) and bool(
                re.search(r"\bpane_not_found\b", str(exc))
            )
        if record is not None:
            if not stopped:
                record["status"] = "cleanup_pending"
                continue
            crew = Crew(record["id"], record, current)
            for message in protocol.unread(crew):
                protocol.bounce(crew, message["id"], "Captain exited before mail was read.")
            with protocol.checkpoint(current.directory) as state:
                assignment = state["assignments"].get(state["active"].get(crew.crew_id))
                if assignment and assignment["state"] != "done":
                    assignment.update(state="done", report="Crew stopped at captain exit.")
            # Recorded as the pane goes: a resumed --session must not find ghost crew
            # holding slots no pane backs any more.
            record["status"] = "dismissed"


def close_panes_on_exit(session_id, project, generation=None, *, lease_fd=None):
    """Fork a setsid watcher polling getppid, since exec leaves no captain code to run at exit."""
    captain_pid = os.getpid()
    if os.fork():
        return
    try:
        # Keep the lease across fork, never across the provider's exec.
        os.setsid()
        null = os.open(os.devnull, os.O_RDWR)
        for stream in range(2):
            os.dup2(null, stream)
        while os.getppid() == captain_pid:
            time.sleep(EXIT_POLL_SECONDS)
        os.chdir(project)
        try:
            close_session_panes(session_id, project, generation)
        finally:
            if lease_fd is not None:
                captain_removal.after_exit(project, session_id, generation)
    finally:
        # _exit even on an error: there is no terminal left to report one to, and the
        # watcher must not fall back into the captain's own code path.
        os._exit(0)


def prepare_launch(
    current: Session,
    project: Path,
    provider: str,
    binary: str,
    model: str | None,
    plugins: bool = True,
    *,
    generation: str | None = None,
) -> tuple[list[str], dict[str, str]]:
    """Build the native captain command and environment overlay for either transport."""
    model = resolve_model(provider, model) if model else None
    with crew_meta(current.directory) as meta:
        meta["captain_provider"] = provider
        meta["captain_launched_at"] = datetime.now(timezone.utc).isoformat()
        bound = None
        if plugins and config.home_settings().get("plugins"):
            from . import plugins as portal

            bound = meta["plugins"] = portal.binding()
        else:
            meta.pop("plugins", None)
    instruction_text = instructions.agent_instructions(
        current.directory,
        "Captain Barbossa",
        provider,
        captain_checkout=bool(meta.get("captain_checkout")),
        host=current.meta.get("host", {}).get("host", "herdr-tui"),
    )
    saved = None
    bind_checkpoint = False
    if provider in REGISTRY:
        try:
            with lock(current.directory / "checkpoint.lock", timeout=0.5):
                state = recovery.digest(current, project)
                # Bind the snapshot shown, not a refinement completed after rendering.
                saved = checkpoint.load(current.directory)
            bind_checkpoint = True
        except (CaptainError, OSError):
            state = recovery.digest(current, project)
    else:
        state = recovery.digest(current, project)
    context = ""
    if bound is not None:
        context = portal.context(bound, "captain")
        portal.refresh()
    limit = linux_argument_limit() if context and provider == "codex" else None
    rendered = _recovery_text(json.dumps(state), instruction_text, context, limit)
    instruction_text += rendered + context
    if bind_checkpoint and generation:
        shown = state.get("checkpoint")
        if shown is None or json.dumps(shown) not in rendered:
            saved = None
        try:
            with lock(current.directory / "checkpoint.lock", timeout=0.5):
                checkpoint.remember(current.directory, generation, "", saved)
        except (CaptainError, OSError):
            pass
    try:
        add_memory(current.graph, f"session:{meta['id']}", "captain", provider)
    except (CaptainError, OSError) as exc:
        print(f"captain: skipped memory {current.graph}: {exc}", file=sys.stderr)
    events = current.events("captain")
    private_dir(events.parent)
    command = [binary, *instructions.native_args(provider, instruction_text, model, events=events)]
    if provider == "pi":
        command.extend(
            ["--extension", str(captain_extension(current.directory, generation=generation))]
        )
    env = {
        "CAPTAIN_SESSION": meta["id"],
        "CAPTAIN_PROJECT": str(project.resolve()),
        "CAPTAIN_STATE_ROOT": str(state_root()),
        "CAPTAIN_TEMP_ROOT": str(temp_root()),
    }
    if provider == "claude" and generation:
        env["CAPTAIN_LAUNCH_GENERATION"] = generation
    return command, env


class LaunchPlanError(CaptainError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def launch_plan(args, project):
    provider = args.agent or config.text("captain", "agent")
    if not provider:
        raise LaunchPlanError("missing-choice", "Choose --agent.")
    if provider != "pi":
        raise LaunchPlanError("unsupported-transport", "Only pi RPC is supported.")
    identity = None
    current = None
    if args.session:
        try:
            current = session(project, None, args.session)
        except CaptainError as exc:
            raise LaunchPlanError("invalid-session", str(exc)) from exc
    if _managed_checkout(project, current):
        raise LaunchPlanError(
            "managed-checkout",
            "launch-plan is unsupported in a managed captain checkout; use captain --resume.",
        )
    if current is not None:
        if current.meta.get("captain_provider") != provider:
            raise LaunchPlanError("session-provider-mismatch", "Session provider is not pi.")
        path = current.directory / "pi-session.json"
        try:
            recorded = read_json(path) if path.is_file() else {}
        except CaptainError as exc:
            raise LaunchPlanError(
                "resume-unavailable", f"No exact existing pi session file recorded: {exc}"
            ) from exc
        identity = recorded.get("sessionFile") if isinstance(recorded, dict) else None
        if (
            not isinstance(identity, str)
            or not identity
            or not Path(identity).is_absolute()
            or not Path(identity).is_file()
        ):
            raise LaunchPlanError(
                "resume-unavailable", "No exact existing pi session file recorded."
            )
    model = args.model or (None if current else config.text("captain", "model"))
    if not model and current is None:
        raise LaunchPlanError("missing-choice", "Choose --model.")
    binary = executable(provider)
    current = current or session(project, None, create=True)
    command, env = prepare_launch(
        current, project, provider, binary, model, plugins=not getattr(args, "no_plugins", False)
    )
    command[1:1] = ["--mode", "rpc"]
    if args.effort:
        command.extend(["--thinking", args.effort])
    if identity:
        command.extend(["--session", identity])
    # Values are an overlay, never a copy of the caller's credentials or crew identity.
    for key in os.environ:
        if key.startswith("CAPTAIN_") and key not in (*env, "CAPTAIN_MEMORY_ROOT"):
            env[key] = None
    if "CAPTAIN_MEMORY_ROOT" in os.environ:
        env["CAPTAIN_MEMORY_ROOT"] = os.environ["CAPTAIN_MEMORY_ROOT"]
    return {
        "version": 1,
        "provider": provider,
        "transport": "rpc",
        "argv": command,
        "cwd": str(checkout_identity.resolve(current.meta)),
        "env": env,
        "captainSessionId": current.meta["id"],
        "nativeResumeIdentity": identity,
    }


def _kept_panel(current, previous):
    """Carry a panel kept for crew on the old server; without a server it fronts nothing."""
    if not previous.get("panel"):
        return {}
    try:
        owned = crew_server.record(current.directory)
    except CaptainError:
        owned = None  # unreadable: keep the panel rather than guess its crew are gone
    if owned is not None and (not owned or owned.get("deleted")):
        crew_server.close_panel(previous)
        return {}
    return {key: previous[key] for key in ("panel", "panel_terminal_id") if key in previous}


def _roll_back_panel(current, panel, claimed, error):
    """Close this launch's panel; finish stops the claimed server only if no crew use it."""
    try:
        if panel:
            runtime.herdr("pane", "close", panel["panel"])
        if claimed:
            with crew_meta(current.directory) as meta:
                crew_server.finish(current._replace(meta=meta), exiting=True)
    except HERDR_ERRORS as cleanup:
        error.add_note(f"Side panel rollback incomplete: {cleanup}")


def _checkout_records(project, root):
    records, unreadable = captain_worktrees.inventory(project)
    if unreadable and Path(root).resolve() != Path(project).resolve():
        raise CaptainError(
            "Cannot verify this checkout is not reserved: "
            f"{captain_worktrees.format_unreadable(unreadable)}"
        )
    for path, reason in unreadable:
        print(f"captain: skipped unreadable {path}: {reason}", file=sys.stderr)
    return records


def _managed_checkout(project, current):
    if current is not None and current.meta.get("captain_checkout"):
        return True
    root = (
        (current.meta.get("checkout") or {}).get("path", current.meta["project"])
        if current is not None
        else str(Path.cwd().resolve())
    )
    return any(
        record["path"] == root and record["phase"] != "removed"
        for record in _checkout_records(project, root)
    )


def launch(args, pane, project, *, lease_fd=None):
    saved = None
    app_host = (pane or {}).get("host")
    if args.session:
        with contextlib.suppress(CaptainError):
            saved = read_session(project, args.session)
    if app_host and _managed_checkout(project, saved):
        raise CaptainError("Managed captain checkouts are not supported in the Herdr app.")
    if args.session and (app_host or (saved is not None and saved.meta.get("host"))):
        read_session(project, args.session, pane, allow_app_move=bool(app_host))
    if lease_fd is not None:
        return _launch(args, pane, project, lease_fd=lease_fd)
    current = None
    if args.session:
        with contextlib.suppress(CaptainError):
            current = read_session(project, args.session)
    root = (
        (current.meta.get("checkout") or {}).get("path", current.meta["project"])
        if current is not None
        else str(Path.cwd().resolve())
    )
    for record in _checkout_records(project, root):
        if record["path"] == root and record["phase"] != "removed":
            if current is None or current.meta.get("captain_checkout") != record["id"]:
                raise CaptainError("This checkout has a reserved captain session; use --resume.")
    if current is not None and current.meta.get("captain_checkout"):
        with captain_worktrees.directory_lease(current.directory) as lease_fd:
            record = captain_worktrees.read(project, current.meta["captain_checkout"])
            if record["phase"] in ("reserved", "created", "removing", "removed"):
                raise CaptainError("Captain checkout launch is pending or removal is in progress.")
            if record.get("removal_request"):
                raise CaptainError("Captain checkout has a pending removal request.")
            return _launch(args, pane, project, lease_fd=lease_fd)
    return _launch(args, pane, project)


def _launch(args, pane, project, *, lease_fd=None):
    if not sys.stdin.isatty():
        raise CaptainError("Launch captain from an interactive Herdr terminal.")
    app_host = pane.get("host")
    host_name = app_host["host"] if app_host else "herdr-tui"
    presentation = host_ui.for_host(host_name)
    if host_name == "herdr-app" and presentation.panel is None:
        print("captain: the side panel is not available in the Herdr app yet.", file=sys.stderr)
    check_for_update()
    wanted = args.agent or config.text("captain", "agent")
    if wanted and wanted not in PROVIDERS:
        where = config.source("captain", "agent") or config.SETTINGS_PATH
        raise CaptainError(
            f"[captain] agent is '{wanted}', which is not one of {', '.join(PROVIDERS)}. "
            f"Fix it in {where}."
        )
    provider = choose(wanted, PROVIDERS, "Choose your captain", "--agent")
    binary = executable(provider)
    moving = False
    if app_host and args.session:
        current = session(project, None, args.session)
        moving = check_session_pane(current.meta, pane, allow_app_move=True)
        if moving:
            _check_captain_stopped(current.directory, current.meta)
    if not moving:
        current = session(project, pane, args.session, create=args.session is None)
    meta = current.meta
    model = config.text("captain", "model")
    model = resolve_model(provider, model) if model else None
    target = current._replace(meta={**meta, "host": app_host}) if moving else current
    generation = uuid4().hex
    command, overrides = prepare_launch(
        target,
        project,
        provider,
        binary,
        model,
        plugins=not getattr(args, "no_plugins", False),
        generation=generation,
    )
    host, terminal = hosts.restore({"host": app_host} if app_host else {"tab": pane["tab_id"]})
    host.rename_tab(terminal, "Captain Barbossa")
    env = dict(os.environ, **overrides)
    if args.prompt:
        command.extend(["--", args.prompt])
    panel, claimed = {}, False
    previous = crew_server.launch_record(current.directory)
    try:
        if presentation.panel is not None and config.lookup("panel", "enabled", kind=bool):
            if presentation.owned_crew_server:
                crew_server.start(current.directory, project, generation)
                claimed = True
            try:
                panel = presentation.panel(pane, project, overrides)
            except HERDR_ERRORS as exc:
                raise CaptainError(
                    f"The side panel did not start: {exc}. "
                    "Set [panel] enabled = false to launch without it."
                ) from exc
        board = None
        start_board = (
            presentation.dashboard is not None
            and not panel
            and config.flag("dashboard", "enabled")
            and not args.no_dashboard
        )
        if start_board and host_name != "herdr-app":
            try:
                board = presentation.dashboard(current, pane, project)
            except Exception as exc:  # a dashboard pane must never cost the captain its launch
                print(f"captain: no dashboard pane: {exc}", file=sys.stderr)
        kept = (
            _kept_panel(current, previous) if not panel and presentation.owned_crew_server else {}
        )
        _publish_launch(
            current,
            {
                "provider": provider,
                "model": model,
                "pane": pane["pane_id"],
                "terminal_id": pane.get("terminal_id"),
                "dashboard": board,
                "generation": generation,
                **({"host": app_host, "pid": os.getpid()} if app_host else {}),
                **(panel or kept),
            },
            app_pane=pane if app_host and args.session else None,
        )
        if host_name == "herdr-app":
            host.label_captain(terminal, session=meta["id"], project=project, model=model)
        if start_board and host_name == "herdr-app":
            try:
                _start_bound_dashboard(current, generation, presentation.dashboard, pane, project)
            except Exception as exc:
                print(f"captain: no dashboard tab: {exc}", file=sys.stderr)
        try:
            close_panes_on_exit(meta["id"], project, generation, lease_fd=lease_fd)
        except OSError as exc:
            if panel or lease_fd is not None:  # A checkout needs its lease-owning watcher.
                raise
            print(f"captain: no exit teardown: {exc}", file=sys.stderr)
        if panel.get("panel_terminal_id") and (
            previous.get("panel_terminal_id") != panel["panel_terminal_id"]
        ):
            # Only now: a failed start must leave the old panel to its kept crew.
            if presentation.owned_crew_server:
                crew_server.close_panel(previous)
    except BaseException as error:
        app_panel.end_panel(panel, project)
        if presentation.owned_crew_server:
            _roll_back_panel(current, panel, claimed, error)
        if app_host or (panel and previous):
            # Keep the saved binding and old panel record together after a failed start.
            with contextlib.suppress(OSError):
                _restore_launch(current, previous, generation)
        raise
    previous_cwd = Path.cwd()
    try:
        if "checkout" in current.meta:
            os.chdir(checkout_identity.resolve(current.meta))
        worktree_launch.launched(current, generation)
        start_prune(project, meta["id"])
        os.execvpe(binary, command, env)
    except BaseException as exc:
        app_panel.end_panel(panel, project)
        worktree_launch.failed(current, exc)
        raise
    finally:
        os.chdir(previous_cwd)
