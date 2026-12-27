"""Command-line arguments and dispatch for the captain command."""

import argparse
import json
import os
import sys
import time
from pathlib import Path

from . import __version__
from .checkout import captain_worktrees
from .checkout.execution import active_project
from .commands import do, inspection, profiles
from .commands.agents import (
    create_crew,
    dismiss_crew,
    focus_crew,
    interrupt_crew,
    protocol_command,
    relayout_crew,
    status_crew,
    switch_model,
    tell_crew,
    wait_crew,
)
from .commands.launch import LaunchPlanError, launch, launch_plan
from .commands.update_check import upgrade
from .coordination import events, protocol
from .coordination.crew import Crew
from .coordination.events import mail_context, receipt_for
from .foundation import checkout_identity, config, hosts
from .foundation.hosts import current_pane
from .foundation.runtime import HERDR_ERRORS, CaptainError
from .foundation.sessions import (
    checkout_session,
    find_session,
    project_sessions,
    read_session,
    rename_session,
    session_card,
)
from .foundation.store import project_root
from .lifecycle import captain_removal, checkpoint, recovery
from .lifecycle.retention import PRUNE_DAYS
from .lifecycle.retirement import artifact_command
from .memory import REPO_RELATIONS, RULEBOOK_FILES, memory
from .native.models import PROVIDERS, TIER_NAMES, models_for, tiers_for
from .workspace import dashboard, host_ui, worktree_launch, worktree_resume
from .workspace.layout import HERDR_DIRECTIONS
from .workspace.onboarding import bootstrap
from .workspace.prompts import PLACEMENTS, pick_session

VERIFY_HELP = "Makefile target captain runs at done; its receipt rides the report"


class PlanParser(argparse.ArgumentParser):
    def error(self, message):
        raise LaunchPlanError("invalid-arguments", message)


def add_label_argument(command):
    def task_label(text):
        words = text.split()
        if not 2 <= len(words) <= 4:
            raise argparse.ArgumentTypeError("expected 2–4 words")
        return " ".join(words)

    command.add_argument(
        "--label", metavar="TEXT", type=task_label, help="side panel task label (2–4 words)"
    )


def parser(*, plan=False):
    root = (PlanParser if plan else argparse.ArgumentParser)(
        prog="captain", description="Native captain and crew for Herdr workspaces."
    )
    root.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    root.add_argument("--agent", choices=PROVIDERS, help="captain CLI (asks when omitted)")
    root.add_argument(
        "--session",
        default=None if plan else os.environ.get("CAPTAIN_SESSION"),
        help="reuse graph memory for this session",
    )
    root.add_argument("--prompt", help="initial captain prompt")
    root.add_argument(
        "--worktree", metavar="NAME", help="new captain checkout and branch in a new workspace"
    )
    root.add_argument("--base", metavar="REF", help="local base for --worktree (default: main)")
    root.add_argument(
        "--worktree-path", metavar="PATH", help="explicit new checkout folder outside the repo"
    )
    sessions = root.add_mutually_exclusive_group()
    sessions.add_argument(
        "--resume",
        nargs="?",
        const="",
        metavar="TARGET",
        help="list sessions, or resume one by name or id",
    )
    sessions.add_argument("--rename", metavar="NAME", help="name the current session")
    root.add_argument(
        "--if-unnamed", action="store_true", help="with --rename, keep an existing name"
    )
    root.add_argument(
        "--no-plugins",
        action="store_true",
        help="launch with no plugin context and no plugin crew denials this session",
    )
    root.add_argument(
        "--no-dashboard",
        action="store_true",
        help="skip the crew token-usage pane even when [dashboard] enabled is set",
    )
    commands = root.add_subparsers(dest="command")
    plan_command = commands.add_parser("launch-plan", help="prepare a pane-free pi RPC captain")
    plan_command.add_argument("--agent", default=argparse.SUPPRESS)
    plan_command.add_argument("--model")
    plan_command.add_argument("--effort")
    plan_command.add_argument("--session", default=argparse.SUPPRESS)
    inspection.add_arguments(commands)
    do.add_arguments(commands)
    profiles.add_arguments(commands)
    result = commands.add_parser("result", help="review or transfer isolated crew work")
    result_actions = result.add_subparsers(dest="result_command", required=True)
    collect = result_actions.add_parser("collect")
    collect.add_argument("worktree_id")
    for action in ("show", "apply", "discard"):
        command = result_actions.add_parser(action)
        command.add_argument("result_id")
        if action == "discard":
            command.add_argument("--reason", required=True)
    plugin = commands.add_parser("plugin", help="register, sync and inspect captain plugins")
    plugin_actions = plugin.add_subparsers(dest="plugin_command", required=True)
    add = plugin_actions.add_parser("add", help="register an executable in home settings")
    add.add_argument("name")
    add.add_argument("executable")
    add.add_argument(
        "--required", action="store_true", help="block captain launch on a version mismatch"
    )
    plugin_actions.add_parser("remove", help="unregister a plugin").add_argument("name")
    for action, text in (
        ("list", "registered plugins and what they negotiated"),
        ("sync", "refresh plugin mirrors now"),
        ("status", "mirror freshness, expiry and last failure as JSON"),
    ):
        plugin_actions.add_parser(action, help=text).add_argument("name", nargs="?")
    worktree = commands.add_parser(
        "worktree", help="captain checkout list and isolated crew cleanup"
    )
    worktree_actions = worktree.add_subparsers(dest="worktree_command", required=True)
    worktree_actions.add_parser("list")
    remove = worktree_actions.add_parser("remove", help="remove a registered captain checkout")
    remove.add_argument("name", help="captain checkout branch name or registry id")
    remove.add_argument(
        "--confirm-ignored", action="store_true", help="allow listed ignored content deletion"
    )
    cleanup = worktree_actions.add_parser("cleanup")
    cleanup.add_argument("worktree_id")
    crew = commands.add_parser("crew", help="create a native crew after agent and pane/tab choices")
    crew.add_argument(
        "name", nargs="?", help="Pirates character name (automatically assigned when omitted)"
    )
    crew.add_argument(
        "--agent",
        dest="crew_agent",
        choices=PROVIDERS,
        help="crew CLI (asks when omitted)",
    )
    crew.add_argument("--task", required=True)
    add_label_argument(crew)
    crew.add_argument("--profile", help="skill profile (captain profile list)")
    crew.add_argument(
        "--checkout", choices=("auto", "shared", "worktree"), help="crew checkout isolation"
    )
    crew.add_argument("--owns", action="append", default=[], metavar="PATH")
    crew.add_argument("--allow", action="append", default=[], choices=protocol.ACTIONS)
    crew.add_argument("--handoff", metavar="ASSIGNMENT_ID", help="explicitly reuse a retired name")
    crew.add_argument("--verify", metavar="TARGET", help=VERIFY_HELP)
    execution = crew.add_mutually_exclusive_group()
    execution.add_argument(
        "--background",
        action="store_true",
        help="one read-only headless turn with no pane; its report arrives through wait",
    )
    execution.add_argument("--foreground", action="store_true", help=argparse.SUPPRESS)
    crew.add_argument(
        "--placement",
        "--p",
        choices=(*PLACEMENTS, "auto"),
        help="the placement explicitly chosen by the user",
    )
    crew.add_argument(
        "--direction",
        choices=(*HERDR_DIRECTIONS, "auto"),
        help="pane split direction chosen by the user, or auto (asks when omitted); "
        "refused when crew run on the side panel server",
    )
    crew.add_argument(
        "--split-pane",
        help="pane ID anywhere in the workspace to split, or auto to pick pane and direction "
        "from the current tab's layout (asks when omitted); refused when crew run on the "
        "side panel server",
    )
    crew.add_argument(
        "--model",
        help=f"tier ({'|'.join(TIER_NAMES)}) resolved for the crew CLI, or a model name/alias "
        "([crew] model when omitted, so routine work never silently lands on an expensive "
        "default)",
    )
    wait = commands.add_parser("wait", help="wait for a crew notification")
    wait.add_argument("name", nargs="?", help="crew name or ID (case-insensitive)")
    wait.add_argument(
        "--all", action="store_true", help="return pending deliveries across the fleet"
    )
    wait.add_argument("--json", action="store_true", help="acknowledged protocol notification")
    wait.add_argument("--ack", metavar="DELIVERY_ID")
    wait.add_argument(
        "--timeout",
        type=float,
        metavar="SECONDS",
        help="seconds to wait before giving up ([crew] wait_timeout when omitted)",
    )
    tell = commands.add_parser("tell", help="send a follow-up prompt to an existing crew")
    tell.add_argument("name", help="crew name or ID (case-insensitive)")
    tell.add_argument("message")
    tell.add_argument("--assignment", help="the crew's live assignment ID (required)")
    inbox = commands.add_parser(
        "inbox", help="print a crew's queued mail oldest first and write the read receipt"
    )
    inbox.add_argument("name", help="crew name or ID (case-insensitive)")
    for verb in ("assign", "ask", "answer", "done", "check"):
        command = commands.add_parser(verb, help=f"{verb} an explicit crew assignment")
        command.add_argument("name")
        if verb == "assign":
            command.add_argument("--task", required=True)
            add_label_argument(command)
            command.add_argument("--owns", action="append", default=[], metavar="PATH")
            command.add_argument("--allow", action="append", default=[], choices=protocol.ACTIONS)
            command.add_argument("--handoff", required=True, metavar="ASSIGNMENT_ID")
            command.add_argument("--verify", metavar="TARGET", help=VERIFY_HELP)
        else:
            command.add_argument("--assignment", required=verb not in ("ask", "done", "check"))
            command.add_argument("--incarnation", default=os.environ.get("CAPTAIN_INCARNATION"))
        if verb == "ask":
            command.add_argument("question")
        elif verb == "answer":
            command.add_argument("question_id")
            command.add_argument("message")
        elif verb == "done":
            command.add_argument("--report", required=True)
        elif verb == "check":
            command.add_argument("action", choices=protocol.ACTIONS)
            command.add_argument("path", nargs="*")
    grant = commands.add_parser(
        "grant", help="let a crew assignment run one exact flagged command once"
    )
    grant.add_argument("name", help="crew name or ID (case-insensitive)")
    grant.add_argument(
        "--command",
        dest="command_text",
        required=True,
        help="the exact command text, matched once",
    )
    grant.add_argument("--assignment", required=True, help="the crew's live assignment ID")
    model = commands.add_parser("model", help="switch a running crew to another model")
    model.add_argument("name", help="crew name or ID (case-insensitive)")
    model.add_argument("model", help=f"tier ({'|'.join(TIER_NAMES)}), model name, or alias")
    models_cmd = commands.add_parser(
        "models", help="list valid model IDs, aliases, and tier resolutions per agent CLI"
    )
    models_cmd.add_argument(
        "--agent", choices=PROVIDERS, help="show only this provider (shows all when omitted)"
    )
    focus = commands.add_parser(
        "focus",
        help="focus a foreground crew's tab or pane, or with the side panel on, ask the "
        "panel to open that crew or its background report",
    )
    focus.add_argument("name", help="crew name or ID (case-insensitive)")
    stop = commands.add_parser(
        "interrupt", help="stop a crew's current turn, keeping its pane and assignment"
    )
    stop.add_argument("name", help="crew name or ID (case-insensitive)")
    stop.add_argument("--reason", help="why, recorded in session memory")
    commands.add_parser("session", help="print the current session id")
    commands.add_parser("recover", help="JSON digest of memory, assignments and pending deliveries")
    checkpoint_cmd = commands.add_parser(
        "checkpoint", help="replace the captain's session checkpoint"
    )
    checkpoint_cmd.add_argument("--state", required=True, help="current working state")
    checkpoint_cmd.add_argument("--next", required=True, help="next action")
    checkpoint_cmd.add_argument("--open", default="", help="open questions or blockers")
    checkpoint_cmd.add_argument("--keep", default="", help="constraints to preserve")
    commands.add_parser("update", help="upgrade the installed captain-barbossa tool")
    start = commands.add_parser(
        "init", help="create .captain/settings.toml without changing an existing file"
    )
    start.add_argument(
        "--global",
        dest="home",
        action="store_true",
        help="write ~/.captain/settings.toml instead of the project's",
    )
    status = commands.add_parser("status", help="print a table of this session's crew")
    status.add_argument("--all", action="store_true", help="include dismissed crew")
    board = commands.add_parser(
        "dashboard", help="refresh a crew token-usage table in this pane until interrupted"
    )
    board.add_argument(
        "--refresh-prices",
        action="store_true",
        help="explicitly refresh the price cache in the background",
    )
    board.add_argument(
        "--interval",
        type=float,
        metavar="SECONDS",
        help="seconds between refreshes ([dashboard] interval when omitted)",
    )
    board.add_argument(
        "--once",
        action="store_true",
        help="print one frame and exit, for a token and cost reading with no pane",
    )
    data = commands.add_parser("panel-data", help="read versioned panel JSON")
    data_commands = data.add_subparsers(dest="panel_data_command", required=True)
    data_commands.add_parser("snapshot", help="read crew, accounting and changed files")
    data_commands.add_parser("captain", help="verify the existing live captain app terminal")
    data_commands.add_parser("changes", help="read changed files; session optional")
    data_commands.add_parser("note", help="consume a cached plain-text note; refill asynchronously")
    for name in ("report", "terminal"):
        selection = data_commands.add_parser(name, help=f"read a crew's {name}")
        selection.add_argument("--crew", required=True, help="exact crew name")
        selection.add_argument("--incarnation", required=True, help="selected crew incarnation")
    diff = data_commands.add_parser("diff", help="read pre-laid-out changed-file diff rows")
    diff.add_argument("--path", required=True, help="relative changed-file path")
    diff.add_argument("--width", type=int, required=True, help="viewport width in cells (20..500)")
    panel = commands.add_parser("panel", help="open the captain side panel in this pane")
    panel_commands = panel.add_subparsers(dest="panel_command")
    panel_return = panel_commands.add_parser(
        "return", help="return an active panel view to its list"
    )
    panel_return.add_argument("pane", help="Herdr panel pane ID")
    commands.add_parser("relayout", help="repack auto-placed crew into the declared tab shapes")
    dismiss = commands.add_parser("dismiss", help="close an existing crew's pane and retire it")
    dismiss.add_argument("name", help="crew name or ID (case-insensitive)")
    dismiss.add_argument(
        "--confirm-unlanded",
        action="store_true",
        help="the user agreed to dismiss although Git shows the crew's owned work unlanded",
    )
    dismiss.add_argument(
        "--force",
        action="store_true",
        help="the user said to dismiss without a report; skips report, ack and unlanded checks",
    )
    mem = commands.add_parser(
        "memory", help="session, project, committed repo, and user preference graph memory"
    )
    actions = mem.add_subparsers(dest="memory_command", required=True)
    add = actions.add_parser("add", help="remember a subject → relation → object")
    add.add_argument("subject")
    add.add_argument("relation")
    add.add_argument("target")
    add.add_argument(
        "--scope",
        choices=("session", "project", "repo", "user"),
        default="session",
        help="repo writes the committed .captain/graph.json: curated team facts only; "
        "user holds preferences every captain launch loads, in any project",
    )
    add.add_argument(
        "--because",
        metavar="RATIONALE",
        help=f"why the fact holds; required with --scope repo, whose relation must be "
        f"one of {'|'.join(REPO_RELATIONS)}",
    )
    add.add_argument(
        "--supersede",
        action="store_true",
        help="replace the repo or user fact already recorded for this subject and relation",
    )
    forget = actions.add_parser("forget", help="drop the user preference for a subject → relation")
    forget.add_argument("subject")
    forget.add_argument("relation")
    forget.add_argument("--scope", choices=("user",), required=True)
    query = actions.add_parser(
        "query", help="literal search of session, project, repo, and user memory"
    )
    query.add_argument("question")
    show = actions.add_parser(
        "show", help="show session, project, repo, and user memory relationships"
    )
    show.add_argument(
        "--scope",
        choices=("session", "project", "repo", "user"),
        help="show one scope instead of all",
    )
    show.add_argument("--json", action="store_true", help="show the full raw graph instead")
    show.add_argument(
        "--all", action="store_true", help="show every link instead of the most recent 25"
    )
    seed = actions.add_parser(
        "init", help="seed repo memory from the project rulebook; a preview without --apply"
    )
    seed.add_argument(
        "--from",
        dest="source",
        metavar="PATH",
        help=f"rulebook to read (default: {' then '.join(RULEBOOK_FILES)} at the project root)",
    )
    seed.add_argument(
        "--apply", action="store_true", help="write the proposed facts instead of previewing them"
    )
    path = actions.add_parser("path", help="print a memory scope's directory without creating it")
    path.add_argument("--scope", choices=("session", "project", "repo", "user"), default="session")
    prune = actions.add_parser("prune", help="remove finished sessions' memory directories")
    prune.add_argument(
        "--older-than",
        type=float,
        default=PRUNE_DAYS,
        metavar="DAYS",
        help=f"age in days a session must exceed to be removed (default {PRUNE_DAYS})",
    )
    return root


CREW_VERBS = ("ask", "done", "check", "inbox")


def guard_crew(args):
    """Refuse captain-only commands and hide other scopes when running as crew."""
    if os.environ.get("CAPTAIN_ROLE") != "crew":
        return
    if args.command in CREW_VERBS:
        if args.name.casefold() != os.environ.get("CAPTAIN_CREW", "").casefold():
            raise CaptainError("Crew may act only on its own assignment.")
        return
    if args.command == "inspect":
        return  # inspection.run validates paths and limits crew state to repo scope.
    if args.command != "memory":
        raise CaptainError(
            f"'{args.command or 'captain'}' is captain-only and crew may not run it, "
            "whatever the user says. Report back to the captain instead."
        )
    if args.memory_command == "show":
        # Session/project memory holds other assignments; --json ignores --scope.
        args.scope, args.json = "repo", False
    elif args.memory_command == "add" and args.scope == "session":
        return
    else:
        raise CaptainError("Crew may only add session memory or show repo memory.")


def print_session(args):
    if not args.session:
        raise CaptainError("Start captain first, or pass --session <id>.")
    print(args.session)


def resume_target(args):
    """Choose a session and validate its saved checkout before changing cwd."""
    current = active_project()
    detected = hosts.detect()
    app = detected is not None and detected.name == "herdr-app"
    if args.resume:
        try:
            row = find_session(current, args.resume)
        except CaptainError as exc:
            records, unreadable = captain_worktrees.inventory(current)
            for path, reason in unreadable:
                print(f"captain: skipped unreadable {path}: {reason}", file=sys.stderr)
            pending = next(
                (record for record in records if record["creator_session"] == args.resume),
                None,
            )
            if pending is None:
                if unreadable:
                    raise CaptainError(
                        f"{exc} Unreadable checkout records: "
                        f"{captain_worktrees.format_unreadable(unreadable)}"
                    ) from exc
                raise
            if app:
                raise CaptainError("Managed captain checkouts are not supported in the Herdr app.")
            if pending["phase"] in ("removing", "removed") or pending.get("removal_request"):
                raise CaptainError("Captain checkout is removed or pending removal.")
            checkout = captain_worktrees.validate(pending, branch=False)
            os.chdir(str(checkout))
            args.session = pending["creator_session"]
            args.pending_checkout = pending
            return current
    else:
        rows = project_sessions(current)
        if not rows:
            raise CaptainError("No sessions to resume.")
        when = lambda row: time.strftime("%Y-%m-%d %H:%M", time.localtime(row[3]))  # noqa: E731
        labels = {row[2]: f"{row[1] or '-'}  {row[2]}  {when(row)}" for row in rows}
        if not sys.stdin.isatty():
            print(*(labels[row[2]] for row in rows), sep="\n")
            return None
        cards = [(row[2], *session_card(row)) for row in rows]
        chosen = pick_session(current.name, cards)
        if chosen is None:
            raise CaptainError("Resume cancelled.")
        row = next(row for row in rows if row[2] == chosen)
    if not os.path.isdir(row[0]):
        raise CaptainError(f"Project {row[0]} of session {row[2]} is not a directory here.")
    saved = read_session(Path(row[0]), row[2])
    if app or saved.meta.get("host"):
        if app and saved.meta.get("captain_checkout"):
            raise CaptainError("Managed captain checkouts are not supported in the Herdr app.")
        read_session(Path(row[0]), row[2], current_pane(), allow_app_move=app)
    os.chdir(str(checkout_identity.resolve(saved.meta)))
    args.session = row[2]
    return Path(row[0])


def print_inbox(args, pane, project):
    """Mail for a crew with no delivery hook, and a manual re-read for one that has.

    Same renderer as the hook, so the two never show the crew different things.
    """
    _, crew = Crew.for_args(args, pane, project)
    body, message_ids = mail_context(crew.events)
    if body is None:
        print("No mail.")
        receipt_for(crew.events, [])  # still repairs a receipt whose mirror was lost
        return
    print(body)
    sys.stdout.flush()
    receipt_for(crew.events, message_ids)


def print_models(args):
    """Valid model IDs, aliases, and tier resolutions, per agent CLI (`pi` is per-install)."""
    for provider in (args.agent,) if args.agent else PROVIDERS:
        print(f"{provider}:")
        try:
            entries = models_for(provider)
            tiers = tiers_for(provider)
        except CaptainError as exc:
            print(f"  {exc}")
            continue
        listed = ", ".join(
            f"{model} ({', '.join(aliases)})" if aliases else model for model, aliases in entries
        )
        print(f"  models: {listed}")
        print(f"  tiers: {' '.join(f'{name}={tiers[name]}' for name in TIER_NAMES)}")


def pump_mail(args, pane, project):
    """Retry held doorbells for every live crew, so captain activity drains mail outside a wait.

    Never fails the captain's command, and crew never ring each other.
    """
    if os.environ.get("CAPTAIN_ROLE") == "crew":
        return
    try:
        crews = Crew.members(read_session(project, args.session, pane))
    except Exception:
        return
    for crew in crews:
        if crew.is_dismissed:
            continue
        try:
            protocol.drain(crew)
        except Exception:
            pass


def paneless_target(args):
    """Whether this wait or interrupt reaches only background or protocol crew of an
    explicit session.

    Those need the session alone, so no Herdr pane is resolved, even from a stale Herdr
    environment. Anything involving a visual crew still needs Herdr: its wait rings
    doorbells, and ringing without Herdr would bounce its mail. Anything unresolvable
    falls through to the usual pane lookup and its error.
    """
    if args.command not in ("wait", "interrupt") or not args.session:
        return False
    try:
        current = read_session(active_project(), args.session)
        if args.name:
            crews = [Crew.resolve(current, args.name)]
        else:
            crews = [crew for crew in Crew.members(current) if not crew.is_dismissed]
    except CaptainError:
        return False
    return bool(crews) and all(crew.is_background or crew.is_protocol for crew in crews)


def is_launch_plan(argv):
    """Inspect only the subcommand, skipping root options and their values."""
    index = 0
    while index < len(argv) and argv[index].startswith("-"):
        option = argv[index]
        index += 1
        if "=" in option:
            continue
        if any(
            name.startswith(option)
            for name in (
                "--agent",
                "--session",
                "--prompt",
                "--rename",
                "--worktree",
                "--base",
                "--worktree-path",
            )
        ):
            index += 1
        # Like argparse, --resume takes the next word as its target unless it is an option.
        elif (
            "--resume".startswith(option) and index < len(argv) and not argv[index].startswith("-")
        ):
            index += 1
    return argv[index : index + 1] == ["launch-plan"]


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["hook"]:
        # Native hooks fire per event: skip the parser, update check and Herdr pane lookup.
        if len(argv) > 1 and Path(argv[1]).name == "captain.jsonl":
            from .lifecycle.captain_hook import run

            run(argv[1:])
        else:
            events.append_event(argv[1:])
        return 0
    is_plan = is_launch_plan(argv)
    try:
        args = parser(plan=is_plan).parse_args(argv)
    except LaunchPlanError as exc:
        print(json.dumps({"version": 1, "error": {"code": exc.code, "message": str(exc)}}))
        return 1
    checkout_context = checkout_session.set(args.session)
    try:
        guard_crew(args)
        if (args.base is not None or args.worktree_path is not None) and args.worktree is None:
            raise LaunchPlanError(
                "invalid-arguments", "--base and --worktree-path require --worktree."
            )
        if args.worktree is not None:
            detected = hosts.detect()
            if detected is not None and detected.name != "herdr-tui":
                raise CaptainError(
                    "Managed captain checkouts are not supported in the Herdr app yet."
                )
            if (
                args.command
                or args.session
                or args.resume is not None
                or args.rename is not None
                or args.if_unnamed
                or os.environ.get("CAPTAIN_ROLE")
                or os.environ.get(worktree_launch.MARKER)
            ):
                raise LaunchPlanError(
                    "invalid-arguments",
                    "--worktree starts a new captain; no subcommand, session or live captain.",
                )
            worktree_launch.start(args, active_project())
            return 0
        if os.environ.get(worktree_launch.MARKER):
            if args.command or args.resume is not None or args.rename is not None:
                raise CaptainError("A checkout launch marker is only valid for native launch.")
            project = project_root()
            try:
                pane = current_pane()
                worktree_launch.enter(args, pane, project, launch=launch)
            except BaseException as exc:
                if os.environ.get(worktree_launch.MARKER):
                    worktree_launch.entry_failed(project, exc)
                else:
                    worktree_launch.failed(read_session(project, args.session), exc)
                raise
            return 0
        # LaunchPlanError so launch-plan reports these as its JSON error too.
        if args.if_unnamed and args.rename is None:
            raise LaunchPlanError("invalid-arguments", "--if-unnamed needs --rename.")
        if args.command and (args.rename is not None or args.resume is not None):
            # guard_crew passes crew subcommands, so a flag riding one must not run.
            raise LaunchPlanError("invalid-arguments", "--rename and --resume take no subcommand.")
        if args.command == "profile":
            profiles.run(args)
            return 0
        if args.command == "launch-plan":
            print(json.dumps(launch_plan(args, active_project())))
            return 0
        if args.rename is not None:
            directory = read_session(active_project(), args.session).directory
            rename_session(directory, args.rename, if_unnamed=args.if_unnamed)
            return 0
        if args.resume is not None:
            project = resume_target(args)
            if project is None:
                return 0
            saved = (
                worktree_resume.restore(project, args.pending_checkout)
                if getattr(args, "pending_checkout", None)
                else read_session(project, args.session)
            )
            checkout_session.set(args.session)
            previous_project = os.environ.get("CAPTAIN_PROJECT")
            os.environ["CAPTAIN_PROJECT"] = str(project)
            try:
                if saved.meta.get("captain_checkout"):
                    worktree_resume.resume(args, saved)
                else:
                    launch(args, current_pane(), project)
            finally:
                if previous_project is None:
                    os.environ.pop("CAPTAIN_PROJECT", None)
                else:
                    os.environ["CAPTAIN_PROJECT"] = previous_project
            return 0
        if args.command is None:
            bootstrap(args)
        if args.command == "init":
            config.init_settings(args)
            return 0
        if args.command == "session":
            print_session(args)
            return 0
        if args.command == "worktree" and args.worktree_command == "list":
            project = project_root()
            crew = (
                artifact_command(args, read_session(project, args.session)) if args.session else []
            )
            records, unreadable = captain_worktrees.inventory(project)
            print(
                json.dumps(
                    {
                        "captain": records,
                        "crew": crew,
                        "unreadable": [
                            {"path": str(path), "reason": reason} for path, reason in unreadable
                        ],
                    }
                )
            )
            return 0
        if args.command == "worktree" and args.worktree_command == "remove":
            project = project_root()
            current = read_session(project, args.session) if args.session else None
            print(
                json.dumps(
                    captain_removal.remove(
                        project,
                        args.name,
                        confirm_ignored=args.confirm_ignored,
                        current=current,
                    )
                )
            )
            return 0
        if args.command in ("result", "worktree"):
            print(json.dumps(artifact_command(args, read_session(active_project(), args.session))))
            return 0
        if args.command == "checkpoint":
            current = read_session(active_project(), args.session)
            checkpoint.save(current, args.state, args.next, args.open, args.keep)
            print("Checkpoint saved.")
            return 0
        if args.command == "recover":
            project = project_root()
            current = read_session(project, args.session)
            digest = recovery.digest(current, project)
            if current.meta.get("plugins"):
                from .commands.plugins import context

                digest["plugins"] = context(current.meta["plugins"], "captain")
            print(json.dumps(digest))
            return 0
        if args.command == "plugin":
            from .commands.plugins import command

            return command(args)
        if args.command == "update":
            return upgrade()
        if args.command == "inspect":
            inspection.run(args, active_project())
            return 0
        if args.command == "status":
            status_crew(args, None, active_project())
            return 0
        if args.command == "panel-data":
            from .workspace import panel_data

            resolver = (
                checkout_identity.enclosing
                if not args.session and args.panel_data_command in ("changes", "diff")
                else active_project
            )
            return panel_data.run(args, resolve_project=resolver)
        if args.command == "panel":
            detected = hosts.detect()
            if detected is not None and detected.name != "herdr-tui":
                raise CaptainError("The side panel is not available in the Herdr app yet.")
            if args.panel_command == "return":
                from .workspace.panel_binding import return_to_list

                return_to_list(args.pane)
                return 0
            from .workspace import panel

            return panel.main(read_session(active_project(), args.session, current_pane()))
        if args.command == "memory" and args.memory_command in ("show", "path"):
            memory(args, None, active_project())
            return 0
        if args.command == "models":
            print_models(args)
            return 0
        if args.command == "memory" and args.memory_command == "prune":
            config.in_range(args.older_than, "--older-than", below=float("inf"))
        # Crew protocol verbs resolve identity from CAPTAIN_* env, so any cwd works, and need
        # no pane: a sandboxed crew cannot reach the Herdr socket at all.
        as_crew = os.environ.get("CAPTAIN_ROLE") == "crew"
        paneless = as_crew and args.command in (*CREW_VERBS, "memory")
        pane = None if paneless or paneless_target(args) else current_pane()
        project = project_root() if as_crew and args.command in CREW_VERBS else active_project()
        if pane is not None:
            if args.command == "relayout" and not hosts.restore(pane)[0].capabilities.relayout:
                raise CaptainError(f"{args.command} is not available for this terminal host.")
            pump_mail(args, pane, project)
        if args.command == "crew":
            create_crew(args, pane, project)
        elif args.command == "wait":
            wait_crew(args, pane, project)
        elif args.command == "tell":
            tell_crew(args, pane, project)
        elif args.command == "inbox":
            print_inbox(args, pane, project)
        elif args.command in ("assign", "ask", "answer", "done", "check"):
            protocol_command(args, pane, project)
        elif args.command == "grant":
            _, member = Crew.for_args(args, pane, project)
            print(json.dumps(protocol.grant(member, args.assignment, args.command_text)))
        elif args.command == "model":
            switch_model(args, pane, project)
        elif args.command == "focus":
            focus_crew(args, pane, project)
        elif args.command == "interrupt":
            interrupt_crew(args, pane, project)
        elif args.command in ("do", "quiet"):
            current = read_session(project, args.session, pane)
            do.run(args, current.directory, project, current.meta)
        elif args.command == "dashboard":
            presentation = host_ui.for_host(hosts.restore(pane)[0].name)
            if args.once:
                print(dashboard.render(read_session(project, args.session, pane)))
            elif presentation.dashboard_runner is None:
                raise CaptainError("dashboard is not available for this terminal host.")
            else:
                presentation.dashboard_runner(args, pane, project)
        elif args.command == "dismiss":
            dismiss_crew(args, pane, project)
        elif args.command == "relayout":
            relayout_crew(args, pane, project)
        elif args.command == "memory":
            memory(args, pane, project)
        else:
            launch(args, pane, project)
    except (*HERDR_ERRORS, EOFError) as exc:
        if args.command == "launch-plan":
            print(
                json.dumps(
                    {
                        "version": 1,
                        "error": {
                            "code": getattr(exc, "code", "launch-failed"),
                            "message": str(exc),
                        },
                    }
                )
            )
            return 1
        if args.command == "wait" and args.json:
            if args.all:
                print(json.dumps({"status": "error", "deliveries": [], "summary": str(exc)}))
                return 1
            print(
                json.dumps(
                    {
                        "status": "error",
                        "delivery_id": None,
                        "crew": args.name,
                        "assignment_id": None,
                        "summary": str(exc)[:1600],
                    }
                )
            )
            return 1
        print(f"captain: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    finally:
        checkout_session.reset(checkout_context)
    return 0
