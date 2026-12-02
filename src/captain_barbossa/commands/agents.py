"""Crew recruitment and the crew commands: create, wait, tell, model, focus, status, dismiss."""

import json
import re
import shlex
import sys
from dataclasses import dataclass
from itertools import cycle
from pathlib import Path
from uuid import uuid4

from .. import lifetime
from ..checkout import execution, results, worktrees
from ..coordination import background, background_state, protocol, protocol_owner
from ..coordination.crew import Crew, CrewState
from ..foundation import config, processes, runtime
from ..foundation.runtime import HERDR_ERRORS, CaptainError, check_text, executable
from ..foundation.sessions import agent_name, crew_meta, is_durable, read_session, session
from ..foundation.store import (
    private_dir,
    read_json,
    socket_directory,
    state_root,
    temp_root,
    write_json,
)
from ..lifecycle import retirement
from ..memory import add_memory, truncate_label
from ..native import instructions, native_history
from ..native.models import (
    HOOKLESS,
    claude_label,
    codex_post_tool_hooks,
    model_names,
    resolve_model,
)
from ..native.pane import MODEL_TIMEOUT, PROMPT_TIMEOUT, shell_ready_for_input
from ..transport import pi_protocol, protocol_state
from ..transport.codex_protocol import MIN_VERSION as CODEX_PROTOCOL_MIN_VERSION
from ..workspace.dashboard import dashboard_pane, renest_dashboard
from ..workspace.placement import Placement, Recruitment, launch_choices
from . import profiles

# One word each: the roster name is the crew ID, the display name, and the agent suffix.
CREW_NAMES = (
    "jack",
    "will",
    "elizabeth",
    "gibbs",
    "anamaria",
    "pintel",
    "ragetti",
    "cotton",
    "marty",
    "tia",
    "davy",
    "sao",
    "james",
    "weatherby",
    "cutler",
    "henry",
    "carina",
    "angelica",
    "philip",
    "syrena",
    "scrum",
    "murtogg",
    "mullroy",
    "bill",
    "maccus",
    "koehler",
    "shansa",
    "ian",
    "theodore",
    "gillette",
    "giselle",
    "scarlett",
    "twigg",
    "crash",
    "edward",
    "ammand",
)


def bind_plugins(meta, record, provider, path, directory, managed=True):
    """Fix a crew's plugin denials and pinned context at recruit; '' without a binding."""
    if not meta.get("plugins"):
        return ""
    from . import plugins

    return plugins.bind(meta["plugins"], record, provider, path, directory, managed)


def validate_wait_target(args) -> None:
    fleet = getattr(args, "all", False)
    if fleet and (args.name or args.ack):
        raise CaptainError("wait --all takes no name or ack; acknowledge with wait NAME --ack ID.")
    if not fleet and not args.name:
        raise CaptainError("wait requires a crew name or --all.")


def wait_crew(args, pane, project):
    validate_wait_target(args)
    if getattr(args, "all", False):
        current = read_session(project, args.session, pane)
        timeout = (
            config.number("crew", "wait_timeout", kind=int)
            if args.timeout is None
            else config.in_range(args.timeout, "--timeout", least=0)
        )
        # Never unackable, so an orphan rides along a real wait rather than ending it at once.
        response = protocol.wait_all(current, timeout)
        # A recruiter can publish the roster and die before begin reserves anything; such a
        # failure has no assignment to acknowledge. Judged after the wait, so a recruit that
        # finished meanwhile is not reported, and only once no recruiter is live.
        orphans = []
        if not protocol.recruiting(current.directory):
            current = current._replace(meta=read_json(current.meta_path))
            orphans = [
                protocol.result(crew, None, "error", unreserved_summary(crew))
                for crew in Crew.members(current)
                if not crew.is_dismissed and unreserved(crew)
            ]
        if orphans:
            response["status"] = "ready"
            response["deliveries"].extend(orphans)
        if args.json:
            print(json.dumps(response))
        else:
            for delivery in response["deliveries"]:
                print(
                    f"{delivery['crew']} {delivery['status']}: {delivery['summary']} "
                    + (
                        f"(delivery {delivery['delivery_id']}; acknowledge with wait NAME --ack ID)"
                        if delivery["delivery_id"]
                        else "(nothing pending to acknowledge)"
                    )
                )
            if not response["deliveries"]:
                print("timeout: no pending deliveries")
        return
    _, crew = Crew.for_args(args, pane, project)
    protocol.require_current(crew)
    timeout = (
        config.number("crew", "wait_timeout", kind=int)
        if args.timeout is None
        else config.in_range(args.timeout, "--timeout", least=0)
    )
    response = protocol.wait(crew, timeout, getattr(args, "ack", None))
    print(
        json.dumps(response)
        if args.json
        else f"{response['crew']} {response['status']}: {response['summary']} "
        + (
            f"(delivery {response['delivery_id']}; acknowledge with wait --ack)"
            if response["delivery_id"]
            else "(done acknowledged; dismiss or hand off)"
            if response["status"] == "idle"
            else "(nothing pending to acknowledge)"
        )
    )


def focus_crew(args, pane, project):
    _, crew = Crew.for_args(args, pane, project)
    refuse_background(crew, "focus")
    if crew.is_protocol:
        # Its viewer is a plain pane, not a Herdr agent; its tab is what can be focused.
        tab_id = crew.record.get("tab")
        if not tab_id:
            raise CaptainError(f"{crew.display_name} has no viewer pane to focus.")
        if tab_id != pane["tab_id"]:
            runtime.herdr("tab", "focus", tab_id)
        print(f"Focused {crew.display_name}'s tab; its pane is {crew.record.get('pane')}.")
        return
    try:
        agent = runtime.herdr("agent", "get", crew.record["agent"]).get("agent", {})
        # The live agent wins over the recorded tab when its pane has moved.
        tab_id = agent.get("tab_id") or crew.record.get("tab")
        if tab_id and tab_id != pane["tab_id"]:
            runtime.herdr("tab", "focus", tab_id)
        runtime.herdr("agent", "focus", crew.record["agent"])
    except CaptainError as exc:
        raise CaptainError(f"Could not focus {crew.display_name}: {exc}") from exc
    print(f"Focused {crew.display_name}.")


def interrupt_crew(args, pane, project):
    """Stop a crew's current turn, keeping its pane, conversation and assignment.

    The lifecycle channel beside mail: mail is read at a turn boundary, which is right
    for a message and wrong for "stop". Escape leaves the session alive, so nothing is
    torn down and no work is discarded.
    """
    current, crew = Crew.for_args(args, pane, project)
    if crew.is_dismissed:
        raise CaptainError(f"{crew.display_name} was already dismissed.")
    if crew.is_background:
        outcome = background.cancel(crew, args.reason)
        # Only the owner's confirmation proves this turn was actually interrupted.
        if outcome == "cancelled":
            add_memory(current.graph, crew.record["agent"], "interrupted", args.reason or "captain")
        print(f"{crew.display_name}: {outcome}.")
        return
    if crew.is_protocol:
        found = owner_command(crew, "interrupt", timeout=protocol_owner.INTERRUPT_WAIT + 5)
        if found and found["kind"] in ("accepted", "consumed"):
            add_memory(current.graph, crew.record["agent"], "interrupted", args.reason or "captain")
            print(f"Interrupted {crew.display_name}.")
        elif found and found["kind"] == "rejected":
            print(f"{crew.display_name}: interrupt not confirmed: {found['data'].get('reason')}.")
        else:
            print(f"{crew.display_name}: interrupt sent; its outcome is not known yet.")
        return
    try:
        runtime.herdr("agent", "send-keys", crew.record["agent"], "escape")
    except CaptainError as exc:
        raise CaptainError(f"Could not interrupt {crew.display_name}: {exc}") from exc
    add_memory(current.graph, crew.record["agent"], "interrupted", args.reason or "captain")
    # It is idle now, so ring whatever the busy turn held rather than making the captain
    # wait out the drain cooldown for the instruction they interrupted to give.
    waiting = protocol.unread(crew)
    if waiting:
        protocol.ring(crew, waiting[0]["id"])
    print(
        f"Interrupted {crew.display_name}."
        + (f" Rang {len(waiting)} waiting message(s)." if waiting else "")
    )


def status_entry(crew, state, current_state, model, held):
    """One crew's `status --json` record; the assignment is the one the live incarnation owns."""
    assignment = None
    if state and crew.record.get("incarnation_id"):
        key = state["active"].get(crew.crew_id)
        found = state["assignments"].get(key)
        if found and found.get("incarnation_id") == crew.record["incarnation_id"]:
            assignment = {
                "id": key,
                "state": found.get("state"),
                "owns": found.get("paths", []),
                "question_id": (found.get("question") or {}).get("id"),
            }
    return {
        "name": crew.display_name,
        "agent": crew.record.get("provider"),
        "model": model,
        "execution": crew.record.get("execution") or "pane",
        "pane": crew.record.get("pane"),
        "assignment": assignment,
        "state": current_state.state,
        "source": current_state.source,
        "detail": current_state.detail,
        "mail_held": held,
    }


def status_crew(args, pane, project):
    """Print a table of this session's crew, or its records with --json, refreshing status
    from Herdr best-effort. NAME narrows either output to one crew, dismissed or not."""
    current = read_session(project, args.session, pane)
    # Probed before the roster is reread, so a live recruit is never shown as failed.
    live = protocol.recruiting(current.directory)
    current = current._replace(meta=read_json(current.meta_path))
    rows = []
    entries = []
    path = current.directory / "protocol.json"
    state = read_json(path) if path.exists() else None
    members = [Crew.resolve(current, args.name)] if args.name else Crew.members(current)
    for crew in members:
        if crew.is_dismissed and not (args.all or args.name):
            continue
        task = (crew.record.get("task") or "").splitlines()
        held = None
        # A recruiter can die between the roster write and begin; one such record must
        # not cost the whole table. A reserved crew reads evidence.
        orphan = not live and not crew.is_dismissed and unreserved(crew)
        if crew.record.get("incarnation_id") and state and not crew.is_dismissed:
            try:
                task = protocol.active(state, crew)["original_task"].splitlines()
            except CaptainError:
                pass
            if crew.record.get("pane") and not crew.is_protocol and protocol.unread(crew):
                try:
                    held = crew.pane.nudge_block(crew)
                except HERDR_ERRORS:
                    pass
        current_state = (
            CrewState("cleanup_pending", "cleanup", "shutdown unconfirmed; retry dismiss")
            if crew.record.get("status") == "cleanup_pending"
            else CrewState("failed", "process", unreserved_summary(crew))
            if orphan
            else crew.current_state()
        )
        status = f"state:{current_state.state} source:{current_state.source} " + truncate_label(
            " ".join(current_state.detail.split()), 60
        )
        if held:
            status = f"{status}; mail held: {held}"
        model = crew.record.get("model")
        if crew.is_protocol and crew.record.get("provider") == "codex":
            try:
                launch = protocol_state.read_launch(crew.protocol_base)
                model = launch.get("model") if launch.get("state") == "ready" else None
            except CaptainError:
                model = None
        entries.append(status_entry(crew, state, current_state, model, held))
        rows.append(
            (
                crew.display_name,
                crew.record.get("provider", "-"),
                model or "-",
                crew.record.get("pane") or ("background" if crew.is_background else "-"),
                status,
                truncate_label(task[0], 60) if task else "-",
            )
        )
    if args.json:
        print(json.dumps({"crew": entries}))
        return
    if not rows:
        print("No crew.")
        return
    headers = ("NAME", "PROVIDER", "MODEL", "PANE", "STATUS", "TASK")
    widths = [max(len(str(row[i])) for row in (headers, *rows)) for i in range(len(headers) - 1)]
    for row in (headers, *rows):
        cells = [str(value).ljust(width) for value, width in zip(row, widths)]
        cells.append(str(row[-1]))
        print("  ".join(cells))


def report_crew(args, pane, project):
    """Print one bounded page of a finished background crew's stored report."""
    current = read_session(project, args.session, pane)
    offset = config.in_range(args.offset, "--offset", least=0)
    page = background_state.read_report(current.directory, args.assignment, offset)
    print(page.text)
    if page.next is not None:
        print(
            f"(bytes {page.start}-{page.next} of {page.total}; more: "
            f"captain report --assignment {args.assignment} --offset {page.next})"
        )


def tell_crew(args, pane, project):
    """Send a follow-up prompt to a running crew."""
    check_text(args.message, "message")
    current = read_session(project, args.session, pane)
    crew = Crew.resolve(current, args.name)
    if crew.is_dismissed:
        raise CaptainError("Crew was dismissed; recruit new crew instead.")
    protocol.require_current(crew)
    refuse_background(crew, "tell")
    if not args.assignment:
        raise CaptainError("Protocol follow-ups require --assignment ID.")
    message_id = protocol.deliver(crew, args.message, assignment_id=args.assignment)
    print(json.dumps({"crew": crew.display_name, "message_id": message_id}))


def protocol_command(args, pane, project):
    _, crew = Crew.for_args(args, pane, project)
    if crew.is_dismissed:
        raise CaptainError("Crew was dismissed; recruit new crew instead.")
    if args.command in ("assign", "answer"):
        refuse_background(crew, args.command)
    if args.command == "assign":
        assignment = protocol.begin(
            crew, project, args.task, args.owns, args.allow, args.handoff, verify=args.verify
        )
        message_id = protocol.deliver(crew, args.task, assignment_id=assignment["id"], initial=True)
        response = {"assignment_id": assignment["id"], "message_id": message_id}
    elif args.command == "answer":
        message_id = protocol.deliver(
            crew, args.message, assignment_id=args.assignment, question_id=args.question_id
        )
        response = {"assignment_id": args.assignment, "message_id": message_id}
    else:
        response = protocol.change(crew, args, project)
    print(json.dumps(response))


def switch_model(args, pane, project):
    """Switch a running crew to another model through the native CLI's own /model command."""
    current, crew = Crew.for_args(args, pane, project)
    refuse_background(crew, "a model switch")
    provider = crew.record["provider"]
    model = resolve_model(provider, args.model)
    if crew.is_protocol:
        found = owner_command(crew, "set_model", {"model": model}, MODEL_TIMEOUT)
        if not found or found["kind"] not in ("accepted", "consumed"):
            reason = found["data"].get("reason") if found else "no answer from its owner"
            raise CaptainError(f"{crew.display_name} did not switch to {model}: {reason}.")
        with crew_meta(current.directory) as meta:
            meta["crew"][crew.crew_id]["model"] = model
        add_memory(current.graph, crew.display_name, "model", model)
        print(f"{crew.display_name} switched to {model}.")
        return
    crew_agent = crew.record["agent"]
    names = [name.casefold() for name in model_names(provider, model)]
    if (
        crew.pane.agent_status() not in ("idle", "working", "done")
        or crew.pane.choice_modal()
        or crew.pane.draft_pending(provider)
    ):
        raise CaptainError(
            "Model switch needs a readable empty composer without an approval prompt."
        )
    baseline = 0
    if provider == "claude":
        # Named inline, /model also saves the model as the user's default for new sessions,
        # so a retier goes through the picker, whose own key switches this session alone.
        runtime.herdr("agent", "prompt", crew_agent, "/model")
        if not crew.pane.claude_picker_open(PROMPT_TIMEOUT):
            # Claude Code can leave a submitted line as an unsent draft in its input box.
            if (
                crew.pane.agent_status() == "blocked"
                or crew.pane.choice_modal()
                or crew.pane.composer(provider) != "/model"
            ):
                raise CaptainError(
                    "Model switch delivery is unknown; inspect the pane before retrying."
                )
            runtime.herdr("agent", "send-keys", crew_agent, "enter")
        baseline = crew.pane.claude_pick_model(claude_label(model), MODEL_TIMEOUT)
    elif provider in HOOKLESS:
        # An exact model ID selects straight away, with no picker and no draft state.
        runtime.herdr("agent", "prompt", crew_agent, f"/model {model}")
    else:
        runtime.herdr("agent", "prompt", crew_agent, "/model")
        crew.pane.codex_pick_model(model, MODEL_TIMEOUT)
    if not crew.pane.model_landed(names, MODEL_TIMEOUT, provider, after=baseline):
        raise CaptainError(
            f"{crew.display_name} did not confirm the switch to {model}. "
            f"Read its pane before retrying: herdr agent read {crew_agent}"
        )
    with crew_meta(current.directory) as meta:
        meta["crew"][crew.crew_id]["model"] = model
    add_memory(current.graph, crew.display_name, "model", model)
    print(f"{crew.display_name} switched to {model}.")


def never_read(crew, assignment):
    """Whether any message ever reached the crew. An enqueue is not a delivery."""
    # A body the ring typed reached the crew even if it never ran inbox.
    landed = protocol.landed_bodies(crew)
    landed |= protocol.durably_read(crew.session.directory, crew.crew_id, assignment).keys()
    return not any(
        message["delivery"] == "read" or message["id"] in landed
        for message in assignment["messages"]
    )


def unacked(assignment):
    count = len(assignment["notices"]) - assignment["ack_seq"]
    # A notification returned but never acked; a native one has no notice behind it to count.
    return max(count, 1) if assignment["pending"] else count


def unlanded_reasons(crew, assignment, project, confirmed):
    """Git's reasons the owned work has not landed; a slow read, so taken outside the lock."""
    if confirmed or crew.record.get("worktree_id"):
        return []
    reported = assignment["state"] == "done" and not unacked(assignment)
    return protocol.unlanded(project, assignment, ignore_uncommitted=reported)


def dismiss_blocker(crew, assignment, reasons, *, allow_unreported=False):
    """Name the one thing that actually holds the dismissal, not both at once."""
    if never_read(crew, assignment) and (not crew.is_protocol or allow_unreported):
        # A failed launch can have nothing to report; unread protocol mail alone
        # does not prove that a live owner is unable to report.
        return
    if assignment["state"] != "done" and not allow_unreported:
        raise CaptainError(
            f"{crew.display_name} has no done report; finish with a report before dismissal."
        )
    count = unacked(assignment)
    if count and not allow_unreported:
        raise CaptainError(
            f"{crew.display_name} has {count} unacknowledged notification(s); "
            "acknowledge them with wait --ack before dismissal."
        )
    if reasons:
        raise CaptainError(
            f"{crew.display_name}'s owned work has not landed: {'; '.join(reasons)}. "
            f"{protocol.UNSAVED_CAVEAT} Have it committed, or rerun dismiss with "
            "--confirm-unlanded once the user agrees to leave it unlanded."
        )


def dismiss_gone(crew):
    if crew.is_protocol:
        # Owner exit waives the report, not the managed shutdown proof needed to retire.
        return protocol.owner_gone(crew) in (*protocol_state.TERMINAL, "lost")
    if retirement.gone(crew):
        return True
    if crew.is_background or not crew.record.get("pane"):
        return False
    try:
        runtime.herdr("pane", "get", crew.record["pane"], timeout=5)
    except HERDR_ERRORS as exc:
        return bool(re.search(r"\bpane_not_found\b", str(exc)))
    return False


def close_viewer(crew):
    """Close a retired protocol crew's viewer; one already gone or stuck is cosmetic."""
    try:
        runtime.herdr("pane", "close", crew.record["pane"])
    except HERDR_ERRORS as exc:
        if not re.search(r"\bpane_not_found\b", str(exc)):
            print(f"captain: viewer pane {crew.record['pane']} not closed: {exc}", file=sys.stderr)


def dismiss_crew(args, pane, project):
    current = session(project, pane, args.session, allow_dead_workspace=True)
    dead_workspace = current.meta["workspace"] != pane["workspace_id"]
    bounced, undelivered = [], False
    unreported = None
    with crew_meta(current.directory) as meta:
        current = current._replace(meta=meta)
        crew = Crew.resolve(current, args.name)
        if crew.is_dismissed:
            raise CaptainError(f"{crew.display_name} was already dismissed.")
        retrying = crew.record.get("status") == "cleanup_pending"
        forced = getattr(args, "force", False)
        gone = False
        # Read while the crew still holds its slot; applied once Herdr has closed the pane.
        placement = Placement(pane, current, dashboard_pane(current))
        try:
            evening = [] if dead_workspace else placement.even_after_close(crew.record)
        except HERDR_ERRORS as exc:  # geometry is cosmetic; never lose the dismissal over it
            print(f"captain: tab not re-evened: {exc}", file=sys.stderr)
            evening = []
        # A background recruit that died before reserving holds nothing to settle.
        if crew.record.get("incarnation_id") and not unreserved(crew):
            if crew.is_protocol:
                protocol.relay(crew)  # receipt what the native consumed before judging reads
            confirmed = getattr(args, "confirm_unlanded", False) or forced
            judged = ("id", "state", "report", "paths", "notices", "ack_seq", "pending")
            while True:
                # Herdr and Git reads take seconds, so they run on a snapshot outside the lock
                # and count only if the assignment they judged is unchanged under it.
                seen = protocol.snapshot(crew)
                alive = seen["state"] == "done" or dead_workspace or not dismiss_gone(crew)
                reasons = unlanded_reasons(crew, seen, project, confirmed or not alive)
                with protocol.checkpoint(current.directory) as state:
                    assignment = protocol.active(state, crew)
                    if any(assignment[key] != seen[key] for key in judged):
                        continue
                    # Same question the blocker asks: an assignment nothing reached must not
                    # keep its paths reserved by lingering in "working" after the crew is gone.
                    undelivered = never_read(crew, assignment)
                    gone = not alive and (crew.is_protocol or not undelivered)
                    dismiss_blocker(
                        crew,
                        assignment,
                        reasons,
                        allow_unreported=dead_workspace or retrying or forced or gone,
                    )
                break
            untracked = [path for path in seen["paths"] if Path(path).is_absolute()]
            if untracked:
                print(f"Owned paths outside the checkout, not Git-tracked: {', '.join(untracked)}")
        if not crew.record.get("pane") and not crew.record.get("incarnation_id"):
            raise CaptainError(f"{crew.display_name} has no recorded pane to close.")
        try:
            if crew.record.get("lifetime_id"):
                crew.record["cleanup"] = retirement.retire(crew)
                if not crew.record["cleanup"]["lifetime"]["ok"]:
                    raise CaptainError("shutdown unconfirmed")
                if crew.is_protocol and crew.record.get("pane") and not dead_workspace:
                    close_viewer(crew)
            elif crew.is_background and dead_workspace:
                raise CaptainError("background writer has no managed lifetime")
            elif crew.record.get("pane") and not dead_workspace:
                runtime.herdr("pane", "close", crew.record["pane"])
        except HERDR_ERRORS as exc:
            if crew.record.get("lifetime_id") or not re.search(r"\bpane_not_found\b", str(exc)):
                if crew.record.get("lifetime_id"):
                    crew.record["status"] = "cleanup_pending"
                    # crew_meta does not save on exceptions; retain retry evidence first.
                    write_json(current.meta_path, meta)
                raise CaptainError(
                    f"Could not dismiss {crew.display_name}: {exc} [cleanup-pending]"
                ) from exc
            # The pane was already gone, so Herdr rebalanced the tab without this close.
            evening = []
        if crew.record.get("incarnation_id"):
            # protocol.bounce takes protocol.lock itself; call it outside the checkpoint
            # above, or a crew with mail still queued at dismissal would deadlock here.
            bounced = protocol.unread(crew)
            for message in bounced:
                protocol.bounce(crew, message["id"], "Crew dismissed before mail was read.")
        try:
            for source, towards, amount in evening:
                placement.resize(source, towards, amount)
        except HERDR_ERRORS as exc:  # geometry is cosmetic; never lose the dismissal over it
            print(f"captain: tab not re-evened: {exc}", file=sys.stderr)
        if undelivered or (
            (dead_workspace or retrying or forced or gone)
            and crew.record.get("incarnation_id")
            and not unreserved(crew)
        ):
            # Release only after confirmed shutdown, including a retried exit cleanup; a
            # real done report already released it and must survive.
            with protocol.checkpoint(current.directory) as state:
                assignment = protocol.active(state, crew)
                if assignment["state"] != "done":
                    unreported = (
                        "Dismissed without a report: protocol owner has exited."
                        if gone and crew.is_protocol
                        else "Dismissed without a report: crew pane or process is gone."
                        if gone
                        else "Dismissed after Herdr workspace disappeared."
                        if dead_workspace
                        else "Dismissed after shutdown retry."
                        if retrying
                        else "Dismissed without a report (--force)."
                        if forced
                        else "Dismissed before any message was read."
                    )
                    protocol.close_unreported(assignment, "lost", unreported)
        if (
            crew.record.get("worktree_id")
            and not crew.record.get("lifetime_id")
            and not unreserved(crew)
        ):
            assignment = protocol.active_assignment(crew)
            results.collect(
                current,
                crew.record["worktree_id"],
                assignment["paths"],
                assignment.get("report") or "",
            )
        (current.directory / f"crew-{crew.crew_id}.sh").unlink(missing_ok=True)
        crew.record["status"] = "dismissed"
        tab_id = crew.record.get("tab")
        label = (
            Crew.tab_label(current, tab_id)
            if not dead_workspace and tab_id and tab_id != pane["tab_id"]
            else None
        )
    # Rename after the roster write: a stale tab id must not cost the dismissal record.
    if label:
        runtime.herdr("tab", "rename", tab_id, label)
    if not dead_workspace:
        relayout_session(current)
    add_memory(current.graph, f"session:{meta['id']}", "dismissed", crew.record["agent"])
    for message in bounced:
        print(f"Bounced unread mail to {crew.display_name}: {message['id']}.")
    if unreported:
        print(f"{crew.display_name}: {unreported} Owned paths released.")
    print(f"Dismissed {crew.display_name}.")


def relayout_session(current):
    """Repack only after dismissal is durable; layout failures are cosmetic."""
    try:
        captain = read_json(current.directory / "captain.json")
        origin = (
            runtime.herdr("pane", "get", captain["pane"]).get("pane", {})
            if captain.get("pane")
            else {}
        )
        if not (
            origin.get("pane_id") == captain.get("pane")
            and origin.get("workspace_id") == current.meta["workspace"]
            and origin.get("tab_id")
            and (
                not captain.get("terminal_id")
                or origin.get("terminal_id") == captain["terminal_id"]
            )
        ):
            return
        with crew_meta(current.directory) as meta:
            current = current._replace(meta=meta)
            try:
                Placement(origin, current, dashboard_pane(current)).relayout(current)
            except HERDR_ERRORS as exc:
                print(f"captain: tabs not relaid out: {exc}", file=sys.stderr)
    except HERDR_ERRORS as exc:
        print(f"captain: tabs not relaid out: {exc}", file=sys.stderr)


def relayout_crew(args, pane, project):
    relayout_session(session(project, pane, args.session))


def begin_recruitment(crew, project, args):
    if crew.record["checkout"] == "worktree" and not config.flag("crew", "isolation_enabled"):
        raise CaptainError(
            "[worktree-disabled] Crew isolation is disabled; use --checkout shared or "
            "set [crew] isolation_enabled = true."
        )
    try:
        if crew.record["checkout"] == "worktree":
            if args.handoff:
                raise CaptainError(
                    "[worktree-handoff] Recruit a fresh isolated crew for a new assignment."
                )
            assignment_id = uuid4().hex
            registered = worktrees.reserve(
                crew.session, crew.crew_id, crew.record["incarnation_id"], assignment_id
            )
            crew.record.update(worktree_id=registered["id"], assignment_id=assignment_id)
            crew.session.meta["crew"][crew.crew_id] = crew.record
            write_json(crew.session.meta_path, crew.session.meta)
            registered = worktrees.create(crew.session, registered["id"])
            crew.record["execution_root"] = registered["execution_root"]
            write_json(crew.session.meta_path, crew.session.meta)
        else:
            assignment_id = None
            crew.record["execution_root"] = str(Path(project).resolve())
        return protocol.begin(
            crew,
            project,
            args.task,
            args.owns,
            args.allow,
            args.handoff,
            assignment_id=assignment_id,
            verify=getattr(args, "verify", None),
        )
    except (CaptainError, OSError) as exc:
        if crew.record.get("worktree_id"):
            crew.record.update(status="dismissed", startup_error=str(exc))
            crew.session.meta["crew"][crew.crew_id] = crew.record
            write_json(crew.session.meta_path, crew.session.meta)
        raise


def launch_background(crew, current, project, provider, binary, model, args, context=""):
    """Start a paneless crew. The roster entry is written before the assignment is
    reserved, so a recruiter that dies at any later point leaves a crew status shows
    (failed, if nothing ran), wait reconciles, and dismiss can retire."""
    task = args.task
    record = {
        **crew.record,
        "provider": provider,
        "execution": "background",
        "model": model,
        "task": task,
        "status": "starting",
    }
    crew.record = record
    current.meta["crew"][crew.crew_id] = record
    write_json(current.meta_path, current.meta)
    try:
        # Held before begin publishes the assignment, so a wait in between sees a live
        # recruiter rather than a lost run.
        with background_state.launching(crew):
            assignment = begin_recruitment(crew, project, args)
            record["assignment_id"] = assignment["id"]
            write_json(current.meta_path, current.meta)
            files = background.prepare(
                crew, project, provider, binary, model, task, assignment["id"], context=context
            )
            background.start(files)
    except (CaptainError, OSError) as exc:
        try:
            with protocol.checkpoint(current.directory, timeout=background.LOCK_WAIT) as state:
                assignment = protocol.active(state, crew)
                if assignment["state"] != "done":
                    protocol.close_unreported(assignment, "failed", f"[background-start] {exc}")
        except CaptainError:
            pass  # nothing reserved, or the lock stayed held: the next wait reconciles it
        record.update(status="dismissed", startup_error=str(exc))
        write_json(current.meta_path, current.meta)
        raise
    record["status"] = "started"
    write_json(current.meta_path, current.meta)
    add_memory(current.graph, f"session:{current.meta['id']}", "crew", record["agent"])
    add_memory(current.graph, record["agent"], "name", record["name"])
    add_memory(current.graph, record["agent"], "assigned", task)
    print(json.dumps({key: value for key, value in record.items() if key != "task"}))


def unreserved(crew):
    """Whether a recruit died before `protocol.begin` reserved its assignment."""
    if not crew.is_background and crew.record.get("status") != "starting":
        return False
    if not crew.record.get("incarnation_id"):
        return False
    assignment = protocol.active_assignment(crew)
    return not assignment or assignment["incarnation_id"] != crew.record.get("incarnation_id")


def unreserved_summary(crew):
    if crew.is_background:
        return background_state.UNRESERVED
    return "[recruit-start] recruitment stopped before it was reserved"


def refuse_background(crew, action):
    if crew.is_background:
        raise CaptainError(
            f"[background-unsupported] {crew.display_name} runs in the background with no pane "
            f"and no conversation to continue; {action} is not supported for it."
        )


def choose_checkout(args, project, directory, profile_source=None):
    """The crew checkout and why: explicit choices win, auto isolates only contention."""
    explicit = getattr(args, "checkout", None)
    checkout = explicit or config.text("crew", "checkout")
    if checkout not in ("auto", "shared", "worktree"):
        raise CaptainError("[crew] checkout must be auto, shared or worktree.")
    git = Path(project) / ".git"
    if explicit:
        source = profile_source or "--checkout"
    else:
        where = config.source("crew", "checkout")
        source = f"[crew] checkout from {where}" if where else "[crew] checkout"
    owns = protocol.owned_paths(project, args.owns or ())
    if any(Path(path).is_absolute() for path in owns):
        if checkout == "worktree":
            raise CaptainError(
                "[worktree-outside] A worktree cannot isolate owned paths outside the checkout; "
                "use --checkout shared."
            )
        return "shared", f"{source}: owns paths outside the checkout"
    if not config.flag("crew", "isolation_enabled"):
        if checkout == "worktree":
            raise CaptainError(
                "[worktree-disabled] Crew isolation is disabled; use --checkout shared or "
                "set [crew] isolation_enabled = true."
            )
        return "shared", f"{source}: isolation disabled"
    if not git.exists():
        if checkout == "worktree":
            raise CaptainError("[worktree-required] Isolated crew requires a Git checkout.")
        return "shared", f"{source}: not a Git checkout"
    if checkout == "auto":
        writes = set(args.allow) & set(protocol.WRITE_ACTIONS)
        if args.handoff:
            checkout, reason = "shared", "handoff keeps shared (worktrees cannot hand off)"
        elif not writes:
            checkout, reason = "shared", "read-only crew"
        elif not args.owns:
            checkout, reason = "worktree", "write grant without owned paths"
        elif other := protocol.occupant(project, directory, args.owns):
            checkout = "worktree"
            reason = f"owns overlap active assignment {other['id']} ({other['crew']})"
        else:
            checkout, reason = "shared", "owns disjoint from active crew"
        source = f"{source} auto: {reason}"
    if checkout == "worktree" and (git.is_symlink() or not git.is_dir()):
        raise CaptainError(
            "[unsupported-checkout] Isolated crew currently requires an ordinary Git checkout; "
            "linked captain checkouts are unsupported. Use --checkout shared explicitly."
        )
    return checkout, source


def protocol_transport(provider, managed):
    """Whether this recruit runs as a protocol crew; [crew] transport = "pane" opts out."""
    transport = config.text("crew", "transport")
    if transport not in ("protocol", "pane"):
        raise CaptainError('[crew] transport must be "protocol" or "pane".')
    if transport == "pane" or provider == "claude" or provider not in protocol_owner.ADAPTERS:
        return False
    if not managed:
        print(
            "captain: legacy temporary session; this crew runs in its pane. Start a new "
            "captain session for protocol crew.",
            file=sys.stderr,
        )
        return False
    return True


def native_version(binary):
    try:
        found = processes.capture(None, [binary, "--version"], timeout=30)
    except (OSError, CaptainError) as exc:
        raise CaptainError(f"[protocol-version] {binary} --version failed: {exc}") from exc
    return found.stdout.strip()


def launch_protocol(crew, binary, model, version, text, history, env, cwd):
    """Start the protocol owner; recruitment and its optional view share the pane path."""
    current, record = crew.session, crew.record
    provider = record["provider"]
    extra, native_id = history["argv"], None
    if provider == "claude":
        native_id, extra = extra[extra.index("--session-id") + 1], []
    launch = {
        "provider": provider,
        "binary": binary,
        "version": version,
        "model": model,
        "native_id": native_id,
        "options": instructions.protocol_options(
            provider, text, crew.events, record["outside_dirs"], extra, version=version
        ),
        "cwd": cwd,
    }
    base = protocol_owner.prepare(current, record, launch, env)
    record["lifetime_id"] = protocol_state.read_launch(base)["lifetime_id"]
    write_json(current.meta_path, current.meta)
    protocol_owner.start(base)
    return base


def owner_command(crew, kind, data=None, timeout=0.0, settled=None):
    """Publish one command to a protocol crew's owner and return its journal outcome."""
    base = crew.protocol_base
    assignment = protocol.active_assignment(crew)
    command = protocol_state.publish(
        base,
        kind,
        epoch=protocol_state.read_launch(base)["epoch"],
        assignment=assignment["id"] if assignment else None,
        data=data,
    )
    return protocol_state.outcome(
        base, command, timeout, settled or ("accepted", "consumed", "rejected")
    )


def open_pane(pane, current, board, rec, cwd, label, environment):
    """Create the crew's Herdr pane or tab in its resolved spot: (response, pane, tab)."""
    spot, tab_id = rec.spot, rec.spot.tab
    if rec.placement == "tab":
        created = runtime.herdr(
            "tab",
            "create",
            "--workspace",
            pane["workspace_id"],
            "--cwd",
            str(cwd),
            "--label",
            label,
            "--no-focus",
            *environment,
        )
        new_pane = created.get("root_pane", {}).get("pane_id")
        tab_id = created.get("tab_id") or created.get("root_pane", {}).get("tab_id")
    else:
        try:
            created = runtime.herdr(
                "pane",
                "split",
                "--pane",
                spot.pane,
                "--direction",
                "right" if spot.direction == "vertical" else "down",
                "--cwd",
                str(cwd),
                "--no-focus",
                *environment,
            )
        except CaptainError as exc:
            raise CaptainError(
                f"Could not split pane {spot.pane}; it may have closed: {exc}. "
                "Ask the user which pane to split again."
            ) from exc
        new_pane = created.get("pane", {}).get("pane_id")
        tab_id = created.get("pane", {}).get("tab_id") or tab_id
        if board and tab_id == pane["tab_id"]:
            try:
                renest_dashboard(board, pane)
            except HERDR_ERRORS as exc:  # geometry is cosmetic; never lose the crew over it
                print(f"captain: dashboard not re-nested: {exc}", file=sys.stderr)
        if new_pane:
            try:
                Placement(pane, current, board).even_new_pane(spot, new_pane)
            except HERDR_ERRORS as exc:
                print(f"captain: tab not evened: {exc}", file=sys.stderr)
    if not new_pane:
        raise CaptainError(
            "Herdr created a layout but returned no pane ID. Inspect the workspace before retrying."
        )
    return created, new_pane, tab_id


def checked_recruit(args):
    """Validate the recruit's name and flags and apply its profile: (args, profile_sources, paneless)."""
    given = args.name
    if given is not None:
        args.name = given.lower()
    if args.name is not None and (
        len(args.name) > 16
        or not re.fullmatch(rf"({'|'.join(CREW_NAMES)})(-[1-9][0-9]*)?", args.name)
    ):
        raise CaptainError(
            f"'{given}' is not on the crew roster. Use a Pirates of the Caribbean "
            "character name (e.g. jack or gibbs), "
            "or omit NAME to assign one automatically. Names must be at most 16 characters."
        )
    check_text(args.task, "task")
    if args.json and not args.dry_run:
        raise CaptainError("--json applies to --dry-run.")
    args, profile_sources = profiles.apply(args)
    paneless = getattr(args, "background", False)
    if paneless:
        background.refuse_flags(args)
        if getattr(args, "verify", None):
            raise CaptainError("[background-flags] --background takes no --verify.")
    return args, profile_sources, paneless


@dataclass(frozen=True)
class RecruitChoices:
    """What a recruit decided before touching state; sources says where each choice came from.

    rec and board are None for a background recruit, which has no pane to place.
    """

    provider: str
    model: str
    checkout: str
    managed: bool
    effective: dict
    shown: dict
    sources: dict
    recruitment: dict
    rec: Recruitment | None
    board: str | None


def resolve_recruitment(args, pane, project, current, profile_sources, paneless):
    """Resolve agent, model, checkout and placement; reads the roster and Herdr, writes nothing.

    create_crew calls this under the crew lock and a dry run without it, so a dry run's
    answer is advisory: slots and ownership can change before the real recruit.
    """
    managed = is_durable(current.directory, project)
    if paneless and not managed:
        raise CaptainError(
            "[legacy-session] This session lives in temporary storage from an older captain, "
            "so a background run could not be recovered. Start a new captain session."
        )
    checkout, checkout_source = choose_checkout(
        args, project, current.directory, profile_sources.get("checkout")
    )
    if "checkout" in profile_sources:
        profile_sources["checkout"] = checkout_source
    rec = board = None
    if paneless:
        provider, model, sources = launch_choices(args, current.directory)
        background.check_provider(provider)
        sources["execution"] = "--background"
    else:
        board = dashboard_pane(current)
        rec = Placement(pane, current, board).resolve(args, current.directory)
        provider, model, sources = rec.agent, rec.model, rec.sources
    sources["checkout"] = checkout_source
    effective = {
        "agent": provider,
        "model": model,
        "execution": "background" if paneless else "foreground",
        "checkout": checkout,
    }
    defaults = {"execution": "--foreground" if args.foreground else "existing foreground default"}
    if not paneless:
        spot = rec.spot
        effective.update(placement=rec.placement, direction=spot.direction, split_pane=spot.pane)
        defaults["direction"] = "--direction" if args.direction else "automatic placement"
        defaults["split_pane"] = "--split-pane" if args.split_pane else "automatic placement"
    shown = {**defaults, **sources, **profile_sources}
    recruitment = {}
    if getattr(args, "profile", None) is not None:
        sources = shown
        recruitment = {"profile": args.profile, "effective": effective, "sources": shown}
    return RecruitChoices(
        provider, model, checkout, managed, effective, shown, sources, recruitment, rec, board
    )


def print_dry_run(args, choices):
    """Print the resolved recruit as text or JSON; nothing was reserved, written or opened."""
    if args.json:
        print(
            json.dumps(
                {"dry_run": True, "effective": choices.effective, "sources": choices.shown},
                sort_keys=True,
            )
        )
        return
    print("Dry run: nothing reserved, written or opened. A real recruit resolves again.")
    rows = [(key, str(value)) for key, value in choices.effective.items()]
    key_width, value_width = (max(len(row[i]) for row in rows) for i in (0, 1))
    for key, value in rows:
        print(f"  {key.ljust(key_width)}  {value.ljust(value_width)}  ({choices.shown[key]})")


def create_crew(args, pane, project):
    args, profile_sources, paneless = checked_recruit(args)
    if args.dry_run:
        current = read_session(project, args.session, pane)
        print_dry_run(
            args, resolve_recruitment(args, pane, project, current, profile_sources, paneless)
        )
        return
    current = session(project, pane, args.session)
    with crew_meta(current.directory) as meta:
        current = current._replace(meta=meta)
        # Under the crew lock, so a same-session recruit cannot slip into the gap.
        choices = resolve_recruitment(args, pane, project, current, profile_sources, paneless)
        provider, model, checkout, managed = (
            choices.provider,
            choices.model,
            choices.checkout,
            choices.managed,
        )
        sources, recruitment = choices.sources, choices.recruitment
        if not managed and checkout == "shared":
            print(
                "captain: legacy shared crew uses an unmanaged launch; native-history cleanup is "
                "unavailable. Start a new captain session for managed cleanup.",
                file=sys.stderr,
            )
        if not paneless:
            rec, board = choices.rec, choices.board
            placement, spot = rec.placement, rec.spot
            direction, split_pane, tab_id, auto = spot.direction, spot.pane, spot.tab, spot.reason
        if recruitment:
            print(
                f"Recruitment profile: {json.dumps(recruitment, sort_keys=True)}", file=sys.stderr
            )
        print(f"Recruitment sources: {json.dumps(sources, sort_keys=True)}", file=sys.stderr)
        binary = executable(provider)
        name = args.name
        if name is None:
            for index, character in enumerate(cycle(CREW_NAMES)):
                round_number = index // len(CREW_NAMES) + 1
                name = f"{character}-{round_number - 1}" if round_number > 1 else character
                if not Crew.name_reserved(current, name):
                    break
        display_name = name.capitalize()
        if Crew.name_reserved(current, name):
            raise CaptainError(f"Crew '{display_name}' already exists in this session.")
        crew_agent = agent_name(meta["id"], name)
        incarnation = uuid4().hex
        crew = Crew(
            name,
            {
                "id": name,
                "name": display_name,
                "agent": crew_agent,
                "incarnation_id": incarnation,
                "checkout": checkout,
                "provider": provider,
                **recruitment,
            },
            current,
        )
        plugin_context = bind_plugins(
            meta,
            crew.record,
            provider,
            "background" if paneless else "foreground",
            current.directory,
            managed=managed,
        )
        if paneless:
            launch_background(crew, current, project, provider, binary, model, args, plugin_context)
            return
        use_protocol = protocol_transport(provider, managed)
        version = native_version(binary) if use_protocol and provider != "pi" else None
        if use_protocol and provider == "codex":
            found = re.search(r"\d+\.\d+\.\d+", version)
            if found and tuple(map(int, found.group().split("."))) < CODEX_PROTOCOL_MIN_VERSION:
                floor = ".".join(map(str, CODEX_PROTOCOL_MIN_VERSION))
                print(
                    f"captain: {version} is below the protocol minimum ({floor}); "
                    f"{display_name} falls back to pane crew.",
                    file=sys.stderr,
                )
                use_protocol = False
        # Published before begin reserves anything, as for background: a recruiter that dies
        # later leaves a record status reports, wait reconciles and dismiss retires.
        crew.record.update(provider=provider, task=args.task, status="starting")
        if (provider == "codex" and codex_post_tool_hooks(version)) or (
            provider == "pi" and managed
        ):
            crew.record["post_tool_hooks"] = True
        if use_protocol:
            crew.record["execution"] = "protocol"
        meta["crew"][name] = crew.record
        write_json(current.meta_path, meta)
        try:
            assignment = begin_recruitment(crew, project, args)
        except (CaptainError, OSError) as exc:
            crew.record.update(status="dismissed", startup_error=str(exc))
            write_json(current.meta_path, meta)
            raise
        owner_native = crew.is_protocol and provider != "pi"
        owner_started = False
        try:
            # Reserved before launch; failures before native startup release it below.
            crew.record.update(
                assignment_id=assignment["id"],
                status="needs_attention",
                outside_dirs=protocol.outside_dirs(
                    assignment["execution_root"], assignment["paths"]
                ),
            )
            write_json(current.meta_path, meta)
            launcher = current.directory / f"crew-{name}.sh"
            environment = [
                "--env",
                "CAPTAIN_ROLE=crew",
                "--env",
                f"CAPTAIN_CREW={name}",
                "--env",
                f"CAPTAIN_INCARNATION={incarnation}",
                "--env",
                f"CAPTAIN_ASSIGNMENT={assignment['id']}",
                "--env",
                f"CAPTAIN_SESSION={meta['id']}",
                "--env",
                f"CAPTAIN_PROJECT={project.resolve()}",
                "--env",
                f"CAPTAIN_STATE_ROOT={state_root()}",
                "--env",
                f"CAPTAIN_TEMP_ROOT={temp_root()}",
                "--env",
                f"CAPTAIN_CREW_LAUNCHER={launcher}",
            ]
            execution_root = execution.root(current, crew.record)
            if crew.record.get("worktree_id"):
                environment.extend(["--env", f"CAPTAIN_WORKTREE_ID={crew.record['worktree_id']}"])
            else:
                environment.extend(["--env", "CAPTAIN_WORKTREE_ID="])
            history = (
                native_history.prepare(crew, incarnation=incarnation, project=project)
                if managed
                else {"argv": [], "env": {}}
            )
            for key, value in history["env"].items():
                environment.extend(["--env", f"{key}={value}"])
            instruction_text = instructions.agent_instructions(
                current.directory,
                f"crew member {display_name}",
                provider,
                **({"protocol": True} if crew.is_protocol else {}),
            )
            instruction_text += plugin_context
            events = crew.events
            private_dir(events.parent)
            events.write_text("", encoding="utf-8")
            events.chmod(0o600)
            overrides = dict(value.split("=", 1) for value in environment[1::2])
            overrides.pop("CAPTAIN_CREW_LAUNCHER", None)
            if owner_native:
                base = launch_protocol(
                    crew,
                    binary,
                    model,
                    version,
                    instruction_text,
                    history,
                    overrides,
                    execution_root,
                )
                owner_started = True
                native_argv = [
                    instructions.python_command(),
                    "-m",
                    "captain_barbossa.protocol_view",
                    str(base),
                ]
            else:
                native_argv = [
                    binary,
                    *instructions.native_args(
                        provider,
                        instruction_text,
                        model,
                        events,
                        add_dirs=crew.record["outside_dirs"],
                        version=version,
                    ),
                    *history["argv"],
                ]
            bridge = None
            if crew.is_protocol and provider == "pi":
                socket_dir = socket_directory()
                bridge = {"socket": str(socket_dir / "pi.sock"), "token": uuid4().hex}
                extension_path = socket_dir / "bridge.ts"
                extension_path.write_text(
                    pi_protocol.extension(bridge["socket"], bridge["token"]), encoding="utf-8"
                )
                extension_path.chmod(0o600)
                native_argv.extend(["--extension", str(extension_path)])
            command = shlex.join(native_argv)
            if managed and not owner_native:
                ref = lifetime.prepare(current, crew.record, native_argv, overrides, execution_root)
                crew.record["lifetime_id"] = ref
                write_json(current.meta_path, meta)
                if bridge is not None:
                    base = protocol_owner.prepare(
                        current,
                        crew.record,
                        {
                            "provider": "pi",
                            "binary": binary,
                            "model": model,
                            "cwd": execution_root,
                            "pane_native": True,
                            **bridge,
                        },
                        overrides,
                    )
                    protocol_owner.start(base)
                command = shlex.join(
                    [
                        sys.executable,
                        "-c",
                        "import sys; from pathlib import Path; from captain_barbossa.lifetime import run; "
                        "sys.exit(run(Path(sys.argv[1]), sys.argv[2]))",
                        str(current.directory),
                        ref,
                    ]
                )
            launcher.write_text(
                f"#!/bin/sh\nunset CAPTAIN_CREW_LAUNCHER\nexec {command}\n",
                encoding="utf-8",
            )
            launcher.chmod(0o600)
        except (*HERDR_ERRORS, ValueError) as exc:
            if owner_started:
                crew.record.update(status="needs_attention", startup_error=str(exc))
                write_json(current.meta_path, meta)
                raise
            # No native task was delivered, so release ownership but retain the failure record.
            with protocol.checkpoint(current.directory) as state:
                protocol.close_unreported(
                    protocol.active(state, crew),
                    "failed",
                    f"[recruit-failed] Recruitment failed before launch: {exc}",
                )
            crew.record.update(status="dismissed", startup_error=str(exc))
            write_json(current.meta_path, meta)
            raise
        record = {
            **crew.record,
            **recruitment,
            "id": name,
            "incarnation_id": incarnation,
            "assignment_id": assignment["id"],
            "name": display_name,
            "agent": crew_agent,
            "provider": provider,
            "workspace": pane["workspace_id"],
            "placement": placement,
            "direction": direction,
            "split_pane": split_pane,
            "auto": auto,
            # The slot this crew holds in its tab's declared shape. Absent for a crew
            # placed by hand, which the grid then counts nowhere and never splits.
            "column": spot.column,
            "row": spot.row,
            "model": model,
            "task": args.task,
            "status": "starting",
        }
        crew.record = record
        meta["crew"][name] = record
        write_json(current.meta_path, meta)
        if owner_native:
            # Delivery does not depend on the optional viewer opening successfully.
            protocol.deliver(crew, args.task, assignment_id=assignment["id"], initial=True)
        add_memory(current.graph, f"session:{meta['id']}", "crew", crew_agent)
        add_memory(current.graph, crew_agent, "name", display_name)
        add_memory(current.graph, crew_agent, "assigned", args.task)
        if model:
            add_memory(current.graph, crew_agent, "model", model)
        try:
            created, new_pane, tab_id = open_pane(
                pane, current, board, rec, execution_root, display_name, environment
            )
            record.update(
                pane=new_pane,
                tab=tab_id,
                terminal_id=created.get("root_pane" if placement == "tab" else "pane", {}).get(
                    "terminal_id"
                ),
            )
            write_json(current.meta_path, meta)
            if managed and not owner_native:
                if not record["terminal_id"]:
                    actual = runtime.herdr("pane", "get", new_pane).get("pane", {})
                    if (
                        actual.get("pane_id") != new_pane
                        or actual.get("workspace_id") != pane["workspace_id"]
                        or actual.get("tab_id") != tab_id
                    ):
                        raise CaptainError(
                            "Herdr returned an unexpected response for herdr pane get; cannot verify crew terminal identity."
                        )
                    record["terminal_id"] = actual.get("terminal_id")
                    write_json(current.meta_path, meta)
                lifetime.bind(current, ref, record)
            if auto:
                add_memory(current.graph, crew_agent, "placement", f"auto: {auto}")
            runtime.herdr("pane", "rename", new_pane, display_name)
            if not shell_ready_for_input(new_pane):
                raise CaptainError(
                    f"Shell in pane {new_pane} is not ready for input; answer any interactive "
                    "question before retrying."
                )
            if not owner_native:
                message_id = protocol.deliver(
                    crew, args.task, assignment_id=assignment["id"], initial=True, queue_only=True
                )
            runtime.herdr(
                "pane", "run", new_pane, '/bin/sh "$CAPTAIN_CREW_LAUNCHER"', expect_output=False
            )
            if not crew.is_protocol and crew.pane.wait_for_crew(new_pane, provider) == "blocked":
                # Running but held at a screen: the pane stays, and the captain's wait gets
                # the one needs_attention it would raise itself; the held ring adds none.
                protocol.attend_startup(crew)
            if not owner_native:
                protocol.ring(crew, message_id)
            record["status"] = "started"
            if tab_id != pane["tab_id"]:
                label = Crew.tab_label(current, tab_id)
                if label:
                    runtime.herdr("tab", "rename", tab_id, label)
        except HERDR_ERRORS as exc:
            if owner_native:
                record["status"] = "started"
                write_json(current.meta_path, meta)
                print(
                    f"captain: {display_name} runs without its viewer pane: {exc}. The crew is "
                    f"unaffected; its transcript is in {protocol_state.paths(base)['display']}.",
                    file=sys.stderr,
                )
                print(json.dumps({key: value for key, value in record.items() if key != "task"}))
                return
            record["status"] = "needs_attention"
            write_json(current.meta_path, meta)
            if not record.get("pane"):
                with protocol.checkpoint(current.directory) as state:
                    protocol.close_unreported(
                        protocol.active(state, crew),
                        "failed",
                        f"[recruit-failed] Recruitment failed before launch: {exc}",
                    )
                record.update(status="dismissed", startup_error=str(exc))
                write_json(current.meta_path, meta)
                raise
            try:
                screen = crew.pane.startup_screen()
            except Exception:  # a diagnostic read must never mask the startup failure
                screen = None
            if screen:
                # The native CLI is running, held at its own screen: relaunching would duplicate it.
                raise CaptainError(
                    f"Crew pane {new_pane} is at a startup screen: {screen}. Startup needs "
                    f"attention, not approval: the user must answer it in pane {new_pane}. "
                    f"Do not rerun the launcher or type into the pane. The task for assignment "
                    f"{assignment['id']} is queued and was not delivered."
                ) from exc
            raise CaptainError(
                f"Crew pane {new_pane} was created but startup needs attention: {exc}. "
                f"Inspect pane {new_pane} in Herdr. The pane was preserved, and launcher "
                f"{launcher} was preserved. If the pane is at a shell prompt, retry there with: "
                f"/bin/sh {shlex.quote(str(launcher))}. Once Herdr detects {provider} in that pane, "
                f"register it from the captain pane with: herdr agent rename {new_pane} {crew_agent}. "
                f"Verify with: herdr agent get {crew_agent}. Inspect assignment {assignment['id']} "
                "before using tell to deliver any unsent task; "
                "the task was not automatically retried."
            ) from exc
    print(json.dumps({key: value for key, value in record.items() if key != "task"}))
