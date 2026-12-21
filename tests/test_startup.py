"""Crew startup: settling the native CLI, then the first ring and its durable mail."""

import contextlib
import io
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from itertools import count, repeat
from pathlib import Path
from unittest.mock import Mock, PropertyMock, patch

from captain_barbossa import cli
from captain_barbossa.commands import agents
from captain_barbossa.coordination import events, protocol
from captain_barbossa.coordination.crew import Crew
from captain_barbossa.foundation import runtime, sessions, store
from captain_barbossa.foundation.host import TerminalIdentity, TerminalState
from captain_barbossa.native import pane as panes
from captain_barbossa.native.pane import Pane

# Imported for its side effect: HOME and the captain memory roots are temp directories
# for every test in this process. tests/test_isolation.py guards it.
from tests.home_isolation import HERDR, SessionCase, pane_transport

# create_crew's shell_ready_for_input polls a raw `pane read`, which needs text; a
# fixture built to return a dict for every herdr call would otherwise blow up on it.
SETTLED_SHELL_TEXT = "~/project $ "


# Real implementations, captured before StartupTests.setUp patches the class default,
# so a test can restore actual gate/ring behavior against its own herdr fake.
REAL_NUDGE_BLOCK = Pane.nudge_block
REAL_NUDGE = Pane.nudge


def pane_stub(base):
    """Wrap a herdr stub so a `pane read` returns settled shell text instead of
    whatever `base` answers everything else with (a dict, `base` being callable or not)."""

    def api(*call, **kwargs):
        if call[:2] == ("pane", "read"):
            return SETTLED_SHELL_TEXT
        return base(*call, **kwargs) if callable(base) else base

    return api


class StartupTests(SessionCase):
    def setUp(self):
        super().setUp()
        pane_transport(self)
        self.enterContext(patch.dict(os.environ, HERDR))
        self.enterContext(patch.object(panes, "READY_POLLS", 1))
        # nudge_block/nudge read a realistic agent status these ad hoc herdr fakes don't model;
        # a mail doorbell is not what these tests exercise, so give delivery a clean ring by
        # default. test_submit.py covers nudge_block/nudge themselves against real fakes.
        self.enterContext(patch.object(Pane, "nudge_block", return_value=None))
        self.enterContext(patch.object(Pane, "nudge"))
        self.directory, self.meta = sessions.session(self.project, self.pane, create=True)
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def args(self, *args):
        return cli.parser().parse_args(["--session", self.meta["id"], *args])

    EMPTY_COMPOSER = "› Ask Codex to do anything"

    def test_initial_task_is_available_to_session_start_before_readiness(self):
        args = self.args(
            "crew",
            "jack",
            "--agent",
            "claude",
            "--task",
            "build",
            "--placement",
            "pane",
            "--direction",
            "vertical",
            "--split-pane",
            "w1:p1",
        )
        delivered = []

        def api(*call, **kwargs):
            if call[:2] == ("pane", "run"):
                meta = store.read_json(self.directory / "session.json")
                crew = Crew("jack", meta["crew"]["jack"], sessions.Session(self.directory, meta))
                self.assertEqual(len(protocol.unread(crew)), 1)
                body, ids = events.mail_context(crew.events)
                self.assertIn("build", body)
                events.receipt_for(crew.events, ids)
                delivered.extend(ids)
            return {"pane": {"pane_id": "w1:p2", "terminal_id": "crew-terminal"}}

        with (
            patch.object(runtime, "herdr", side_effect=pane_stub(api)),
            patch.object(agents, "executable", return_value="/bin/claude"),
            patch.object(Pane, "wait_for_crew") as ready,
            patch.object(protocol, "ring", wraps=protocol.ring) as ring,
        ):
            agents.create_crew(args, self.pane, self.project)
        ready.assert_called_once()
        self.assertEqual(len(delivered), 1)
        self.assertEqual(ring.call_args.args[1], delivered[0])
        self.assertEqual(protocol.queued(self.directory, "jack"), [])

    def test_startup_failure_preserves_pane_and_prevents_duplicate_retry(self):
        args = self.args(
            "crew",
            "jack",
            "--agent",
            "codex",
            "--task",
            "build",
            "--placement",
            "pane",
            "--direction",
            "vertical",
            "--split-pane",
            "w1:p1",
        )

        def api(*args, **kwargs):
            if args[:2] == ("pane", "run"):
                raise runtime.CaptainError("agent_not_ready")
            if args[:2] == ("pane", "read"):
                return SETTLED_SHELL_TEXT
            return {"pane": {"pane_id": "w1:p2", "terminal_id": "crew-terminal"}}

        with (
            patch.object(runtime, "herdr", side_effect=api) as calls,
            patch.object(agents, "executable", return_value="/bin/codex"),
        ):
            with self.assertRaisesRegex(runtime.CaptainError, "pane was preserved"):
                agents.create_crew(args, self.pane, self.project)
            self.assertFalse(
                any(call.args[:2] == ("pane", "close") for call in calls.call_args_list)
            )
            self.assertFalse(
                any(call.args[:2] == ("agent", "prompt") for call in calls.call_args_list)
            )
            with self.assertRaisesRegex(runtime.CaptainError, "already exists"):
                agents.create_crew(args, self.pane, self.project)
        saved = store.read_json(self.directory / "session.json")
        self.assertEqual(saved["crew"]["jack"]["status"], "needs_attention")
        # A launcher that deleted itself made a failed startup unrecoverable; it now
        # survives, and dismiss_crew is what eventually unlinks crew-<id>.sh.
        self.assertTrue((self.directory / "crew-jack.sh").exists())

    def test_recovery_commands_target_recorded_server(self):
        endpoint = {"name": "crew server's name"}
        server = {"endpoint": endpoint, "workspace": "hidden"}
        args = self.args(
            "crew", "jack", "--agent", "codex", "--task", "build", "--placement", "tab"
        )

        def api(*call, **kwargs):
            self.assertEqual(kwargs.get("endpoint"), endpoint)
            if call[:2] == ("pane", "run"):
                raise runtime.CaptainError("agent_not_ready")
            return {
                "root_pane": {"pane_id": "w1:p2", "tab_id": "w1:t1", "terminal_id": "crew-terminal"}
            }

        with (
            patch.object(agents.crew_server, "panel_launch", return_value=True),
            patch.object(agents.crew_server, "recruitable", side_effect=[server, {}]) as route,
            patch.object(runtime, "herdr", side_effect=api),
            patch.object(agents, "executable", return_value="/bin/codex"),
            patch.object(agents, "shell_ready_for_input", return_value=True),
            patch.object(Pane, "startup_screen", return_value=None),
            self.assertRaises(runtime.CaptainError) as raised,
        ):
            agents.create_crew(args, self.pane, self.project)
        route.assert_called_once_with(self.directory)
        saved = store.read_json(self.directory / "session.json")["crew"]["jack"]
        self.assertEqual(saved["herdr"], endpoint)
        self.assertEqual(saved["workspace"], "hidden")
        prefix = f"herdr --session {shlex.quote(endpoint['name'])}"
        message = str(raised.exception)
        self.assertIn(f"{prefix} pane get w1:p2", message)
        self.assertIn(f"{prefix} agent rename w1:p2 {saved['agent']}", message)
        self.assertIn(f"{prefix} agent get {saved['agent']}", message)

    def test_app_startup_requires_expected_provider_and_settled_idle(self):
        terminal = TerminalIdentity("herdr-app", "/tmp/core.sock", "t2", "s", "tab", "p")
        host = Mock()
        host.terminal_state.side_effect = [
            TerminalState(True, "idle"),
            TerminalState(True, "idle", "claude"),
            TerminalState(False, "idle", "codex"),
            TerminalState(True, "idle", "codex"),
            TerminalState(True, "working", "codex"),
            TerminalState(True, "idle", "codex"),
            TerminalState(True, "idle", "codex"),
        ]
        with (
            patch.object(panes.hosts, "restore", return_value=(host, terminal)),
            patch.object(panes, "READY_POLLS", 2),
            patch.object(panes.time, "sleep"),
            patch.object(Pane, "draft_pending", return_value=False),
            patch.object(runtime, "herdr") as tui,
        ):
            result = Pane("jack", record={"host": True}).wait_for_crew("p", "codex")
        self.assertEqual(result, "idle")
        self.assertEqual(host.terminal_state.call_count, 7)
        tui.assert_not_called()

    def test_app_startup_accepts_registered_done_and_blocked(self):
        for status in ("done", "blocked"):
            host = Mock()
            host.terminal_state.side_effect = [
                TerminalState(True, status, "claude"),
                TerminalState(False, status, "codex"),
                TerminalState(True, status, "codex"),
            ]
            with (
                self.subTest(status=status),
                patch.object(panes.hosts, "restore", return_value=(host, Mock())),
                patch.object(panes.time, "sleep"),
                patch.object(runtime, "herdr") as tui,
            ):
                result = Pane("jack", record={"host": True}).wait_for_crew("p", "codex")
            self.assertEqual(result, status)
            self.assertEqual(host.terminal_state.call_count, 3)
            tui.assert_not_called()

    def test_app_startup_failure_reports_core_recovery_not_tui_registration(self):
        terminal = TerminalIdentity("herdr-app", "/tmp/core.sock", "t2", "s", "tab", "p")
        pane = Mock()
        pane.wait_for_crew.side_effect = runtime.CaptainError("not ready")
        pane.startup_screen.return_value = None
        pane.read_command = "HC_SOCKET=/tmp/core.sock hc read t2"
        with (
            patch.object(agents, "executable", return_value="/bin/codex"),
            patch.object(agents, "open_pane", return_value=(terminal, {"kind": "herdr-app"})),
            patch.object(Crew, "pane", new_callable=PropertyMock, return_value=pane),
            self.assertRaises(runtime.CaptainError) as raised,
        ):
            agents.create_crew(self.codex_args(), self.pane, self.project)
        message = str(raised.exception)
        self.assertIn(pane.read_command, message)
        self.assertIn(f"captain --session {self.meta['id']} focus jack", message)
        self.assertIn(f"captain --session {self.meta['id']} status", message)
        self.assertIn("pane was preserved", message)
        self.assertNotIn("herdr agent", message)
        self.assertNotIn("herdr pane", message)

    def test_startup_waits_for_the_expected_native_agent(self):
        states = [
            {},
            {"agent": "claude", "agent_status": "idle"},
            {"agent": "codex", "agent_status": "working"},
            {"agent": "codex", "agent_status": "done"},
        ]

        def api(*args, **kwargs):
            return (
                {"pane": states.pop(0)}
                if args[:2] == ("pane", "get")
                else {"agent": {"name": "builder"}}
            )

        with (
            patch.object(runtime, "herdr", side_effect=api) as calls,
            patch.object(panes.time, "sleep"),
        ):
            Pane("builder").wait_for_crew("w1:p2", "codex")
        self.assertEqual(states, [])
        self.assertEqual(calls.call_args_list[-2].args, ("agent", "rename", "w1:p2", "builder"))
        self.assertEqual(calls.call_args_list[-1].args, ("agent", "get", "w1:p2"))

    def test_startup_waits_for_a_settled_idle_cli_before_prompting(self):
        states = [
            {"agent": "claude", "agent_status": "idle"},
            {"agent": "claude", "agent_status": "working"},
            {"agent": "claude", "agent_status": "idle"},
            {"agent": "claude", "agent_status": "idle"},
        ]

        def api(*call, **kwargs):
            if call[:2] == ("pane", "get"):
                return {"pane": states.pop(0)}
            return {"agent": {"name": "builder"}}

        with (
            patch.object(panes, "READY_POLLS", 2),
            patch.object(runtime, "herdr", side_effect=api) as calls,
            patch.object(panes.time, "sleep") as sleep,
        ):
            Pane("builder").wait_for_crew("w1:p2", "claude")
        self.assertEqual(states, [])
        self.assertEqual(calls.call_args_list[-2].args, ("agent", "rename", "w1:p2", "builder"))
        self.assertEqual(sleep.call_count, 3)

    def test_startup_rejects_unverified_agent_name(self):
        for response in ({"agent": {"name": "other"}}, {"agent": {}}, {}):
            with (
                self.subTest(response=response),
                patch.object(
                    runtime,
                    "herdr",
                    side_effect=[
                        {"pane": {"agent": "codex", "agent_status": "idle"}},
                        {},
                        response,
                    ],
                ) as api,
                patch.object(panes.time, "sleep") as sleep,
            ):
                with self.assertRaisesRegex(runtime.CaptainError, "rename failed for pane w1:p2"):
                    Pane("builder").wait_for_crew("w1:p2", "codex")
                self.assertEqual(
                    [call.args for call in api.call_args_list[-2:]],
                    [("agent", "rename", "w1:p2", "builder"), ("agent", "get", "w1:p2")],
                )
                sleep.assert_not_called()

    def codex_pane(self, status, name="jack"):
        """What Herdr answers for the new codex pane and its registered agent."""
        return {
            "pane": {
                "pane_id": "w1:p2",
                "terminal_id": "crew-terminal",
                "agent": "codex",
                "agent_status": status,
            },
            "agent": {"name": f"c-{self.meta['id'][:8]}-{name}"},
        }

    def codex_args(self, name="jack"):
        return self.args(
            "crew",
            name,
            "--agent",
            "codex",
            "--task",
            "build",
            "--placement",
            "pane",
            "--direction",
            "vertical",
            "--split-pane",
            "w1:p1",
        )

    def test_timed_out_startup_never_submits_the_task(self):
        elapsed = [0]

        def advance(_seconds):
            elapsed[0] += 31

        with (
            patch.object(
                runtime, "herdr", side_effect=pane_stub(self.codex_pane("unknown"))
            ) as calls,
            patch.object(agents, "executable", return_value="/bin/codex"),
            patch.object(agents, "shell_ready_for_input", return_value=True),
            patch.object(panes.time, "monotonic", side_effect=lambda: elapsed[0]),
            patch.object(panes.time, "sleep", side_effect=advance),
        ):
            with self.assertRaisesRegex(runtime.CaptainError, "did not become ready"):
                agents.create_crew(self.codex_args(), self.pane, self.project)
        self.assertFalse(any(call.args[:2] == ("agent", "prompt") for call in calls.call_args_list))
        self.assertFalse(any(call.args[:2] == ("pane", "close") for call in calls.call_args_list))
        saved = store.read_json(self.directory / "session.json")["crew"]["jack"]
        self.assertEqual(saved["status"], "needs_attention")

    def test_a_blocked_startup_keeps_the_pane_and_queues_one_needs_attention(self):
        """Recruitment, the held ring and wait share one episode for a startup block."""
        created = self.codex_pane("blocked")
        with (
            patch.object(runtime, "herdr", side_effect=pane_stub(created)) as calls,
            patch.object(agents, "executable", return_value="/bin/codex"),
            patch.object(agents, "shell_ready_for_input", return_value=True),
            patch.object(panes.time, "sleep"),
            patch.object(Pane, "nudge_block", return_value="approval prompt"),
            patch.object(Pane, "startup_screen", return_value="Codex hook trust prompt"),
        ):
            agents.create_crew(self.codex_args(), self.pane, self.project)
        self.assertFalse(any(call.args[:2] == ("agent", "prompt") for call in calls.call_args_list))
        self.assertFalse(any(call.args[:2] == ("pane", "close") for call in calls.call_args_list))
        meta = store.read_json(self.directory / "session.json")
        self.assertEqual(meta["crew"]["jack"]["status"], "started")
        crew = Crew("jack", meta["crew"]["jack"], sessions.Session(self.directory, meta))
        notices = protocol.active_assignment(crew)["notices"]
        self.assertEqual([notice["status"] for notice in notices], ["needs_attention"])
        self.assertIn("Herdr: blocked", notices[0]["summary"])
        with (
            patch.object(Pane, "pane_record", return_value=created["pane"]),
            patch.object(Pane, "screen", return_value=[]),
        ):
            first = protocol.poll(crew)
            self.assertEqual(first["status"], "needs_attention")
            self.assertIsNone(protocol.poll(crew, first["delivery_id"])["delivery_id"])

    def crew_status_api(self, statuses):
        agent_name = f"c-{self.meta['id'][:8]}-jack"

        def api(*call, **kwargs):
            if call[:2] == ("agent", "get") and call[2] == agent_name:
                return {"agent": {"name": agent_name, "agent_status": next(statuses)}}
            if call[:2] == ("agent", "read"):
                return self.EMPTY_COMPOSER
            return {
                "pane": {
                    "pane_id": "w1:p2",
                    "terminal_id": "crew-terminal",
                    "agent": "claude",
                    "agent_status": "idle",
                },
                "agent": {"name": agent_name},
            }

        return agent_name, pane_stub(api)

    def test_slow_status_transitions_never_delay_the_durable_initial_mail(self):
        """The initial task is mailed and rung once; it no longer polls for landing."""
        args = self.args(
            "crew",
            "jack",
            "--agent",
            "claude",
            "--task",
            "build",
            "--placement",
            "pane",
            "--direction",
            "vertical",
            "--split-pane",
            "w1:p1",
        )
        agent_name, api = self.crew_status_api(iter(["idle", "idle", "working"]))
        with (
            patch.object(runtime, "herdr", side_effect=api) as calls,
            patch.object(agents, "executable", return_value="/bin/claude"),
            patch.object(panes.time, "sleep"),
            patch.object(panes.time, "monotonic", side_effect=count(0, 2)),
            patch.object(Pane, "nudge_block", REAL_NUDGE_BLOCK),
            patch.object(Pane, "nudge", REAL_NUDGE),
        ):
            agents.create_crew(args, self.pane, self.project)
        sent = [call.args[:2] for call in calls.call_args_list]
        self.assertEqual(sent.count(("agent", "prompt")), 1)
        self.assertNotIn(("agent", "send-keys"), sent)
        saved = store.read_json(self.directory / "session.json")["crew"]["jack"]
        self.assertEqual(saved["status"], "started")

    def test_a_settled_idle_composer_delivers_durable_mail_once(self):
        """A clean idle composer at delivery time still rings exactly once."""
        args = self.args(
            "crew",
            "jack",
            "--agent",
            "claude",
            "--task",
            "build",
            "--placement",
            "pane",
            "--direction",
            "vertical",
            "--split-pane",
            "w1:p1",
        )
        agent_name, api = self.crew_status_api(repeat("idle"))
        with (
            patch.object(runtime, "herdr", side_effect=api) as calls,
            patch.object(agents, "executable", return_value="/bin/claude"),
            patch.object(panes.time, "sleep"),
            patch.object(panes.time, "monotonic", side_effect=count(0, 2)),
            patch.object(Pane, "nudge_block", REAL_NUDGE_BLOCK),
            patch.object(Pane, "nudge", REAL_NUDGE),
        ):
            agents.create_crew(args, self.pane, self.project)
        sent = [call.args[:2] for call in calls.call_args_list]
        self.assertEqual(sent.count(("agent", "prompt")), 1)
        self.assertNotIn(("agent", "send-keys"), sent)
        saved = store.read_json(self.directory / "session.json")["crew"]["jack"]
        self.assertEqual(saved["status"], "started")

    def test_a_blocked_agent_at_delivery_time_holds_the_ring_without_typing(self):
        """A pending approval prompt holds the doorbell; the mail is still delivered."""
        args = self.args(
            "crew",
            "jack",
            "--agent",
            "claude",
            "--task",
            "build",
            "--placement",
            "pane",
            "--direction",
            "vertical",
            "--split-pane",
            "w1:p1",
        )
        agent_name, api = self.crew_status_api(repeat("blocked"))
        with (
            patch.object(runtime, "herdr", side_effect=api) as calls,
            patch.object(agents, "executable", return_value="/bin/claude"),
            patch.object(panes.time, "sleep"),
            patch.object(panes.time, "monotonic", side_effect=count(0, 2)),
            patch.object(Pane, "nudge_block", REAL_NUDGE_BLOCK),
            patch.object(Pane, "nudge", REAL_NUDGE),
        ):
            agents.create_crew(args, self.pane, self.project)
        sent = [call.args[:2] for call in calls.call_args_list]
        # A held gate never rings; the crew reads its mail once the approval clears.
        self.assertNotIn(("agent", "prompt"), sent)
        self.assertNotIn(("agent", "send-keys"), sent)
        saved = store.read_json(self.directory / "session.json")["crew"]["jack"]
        self.assertEqual(saved["status"], "started")

    def test_our_own_ring_echo_does_not_gate_the_next_ring(self):
        """A composer still showing the ring we typed is ours; anything else still gates."""
        crew = Crew(
            "jack",
            {"name": "Jack", "agent": "c-session-jack", "provider": "codex"},
            sessions.Session(self.directory, self.meta),
        )
        echo = panes.inbox_line(crew)
        for screen, gate in (
            (f"› {echo}", None),
            (f"› {echo[:-4]}", panes.DRAFT_GATE),
            ("› half a sentence", panes.DRAFT_GATE),
            ("› Ask Codex to do anything", None),
        ):
            with self.subTest(screen=screen[:40]):

                def api(*call, screen=screen, **kwargs):
                    if call[:2] == ("agent", "get"):
                        return {"agent": {"name": "c-session-jack", "agent_status": "idle"}}
                    return screen

                with (
                    patch.object(runtime, "herdr", side_effect=api),
                    patch.object(Pane, "nudge_block", REAL_NUDGE_BLOCK),
                ):
                    self.assertEqual(crew.pane.nudge_block(crew), gate)

    def test_claude_try_placeholder_on_a_plain_text_screen_is_not_a_draft(self):
        """Herdr gives plain text, so captured Claude `Try "..."` placeholders do not gate."""
        crew = Crew(
            "jack",
            {"name": "Jack", "agent": "c-session-jack", "provider": "claude"},
            sessions.Session(self.directory, self.meta),
        )
        rule = "─" * 78
        for composer, gate in (
            ('❯\u00a0Try "how do I log an error?"', None),
            ('❯\u00a0Try "fix lint errors"', None),
            ('❯\u00a0Try "how does pane.py work?"', None),
            ('❯\u00a0Try "delete files"', panes.DRAFT_GATE),
            ('❯\u00a0Try "abc', panes.DRAFT_GATE),
            ('❯ Try "fix lint errors"', panes.DRAFT_GATE),
            ("❯ Try fixing the build", panes.DRAFT_GATE),
            ("❯ half a sentence", panes.DRAFT_GATE),
        ):
            screen = "\n".join(
                [rule, composer, rule, "  ⏸ manual mode on · ? for shortcuts · ← for agents"]
            )
            with self.subTest(composer=composer):

                def api(*call, screen=screen, **kwargs):
                    if call[:2] == ("agent", "get"):
                        return {"agent": {"name": "c-session-jack", "agent_status": "idle"}}
                    return screen

                with (
                    patch.object(runtime, "herdr", side_effect=api),
                    patch.object(Pane, "nudge_block", REAL_NUDGE_BLOCK),
                ):
                    self.assertEqual(crew.pane.nudge_block(crew), gate)

    def test_a_done_status_crew_is_as_ringable_as_an_idle_one(self):
        """Herdr reports a crew that just finished a turn as done, not idle."""
        args = self.args(
            "crew",
            "jack",
            "--agent",
            "claude",
            "--task",
            "build",
            "--placement",
            "pane",
            "--direction",
            "vertical",
            "--split-pane",
            "w1:p1",
        )
        agent_name, api = self.crew_status_api(repeat("done"))
        with (
            patch.object(runtime, "herdr", side_effect=api) as calls,
            patch.object(agents, "executable", return_value="/bin/claude"),
            patch.object(panes.time, "sleep"),
            patch.object(panes.time, "monotonic", side_effect=count(0, 2)),
            patch.object(Pane, "nudge_block", REAL_NUDGE_BLOCK),
            patch.object(Pane, "nudge", REAL_NUDGE),
        ):
            agents.create_crew(args, self.pane, self.project)
            crew = Crew(
                "jack",
                store.read_json(self.directory / "session.json")["crew"]["jack"],
                sessions.Session(self.directory, self.meta),
            )
            self.assertIsNone(crew.pane.nudge_block(crew))
        sent = [call.args[:2] for call in calls.call_args_list]
        self.assertEqual(sent.count(("agent", "prompt")), 1)
        self.assertNotIn(("agent", "send-keys"), sent)


class ModuleEntryHookTests(unittest.TestCase):
    """Native hooks fire per event, so `-m captain_barbossa hook` must not import the CLI."""

    PROBE = (
        "import runpy, sys\n"
        "sys.argv = ['captain_barbossa', *sys.argv[1:]]\n"
        "try:\n"
        "    runpy.run_module('captain_barbossa', run_name='__main__')\n"
        "except SystemExit as exit:\n"
        "    code = exit.code\n"
        "print('cli-imported' if 'captain_barbossa.cli' in sys.modules else 'cli-skipped')\n"
        "sys.exit(code)\n"
    )

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.events = root / "events" / "captain.jsonl"
        self.events.parent.mkdir()
        self.env = {**os.environ, "HOME": str(root)}

    def run_entry(self, *argv, stdin=""):
        return subprocess.run(
            [sys.executable, "-c", self.PROBE, *argv],
            input=stdin,
            capture_output=True,
            text=True,
            env=self.env,
            timeout=60,
        )

    def test_a_hook_with_json_in_its_arguments_skips_the_cli(self):
        result = self.run_entry("hook", str(self.events), json.dumps({"event": "from-args"}))
        self.assertEqual((result.returncode, result.stdout.strip()), (0, "cli-skipped"))
        self.assertEqual(json.loads(self.events.read_text())["event"], "from-args")

    def test_a_hook_with_json_on_stdin_skips_the_cli(self):
        result = self.run_entry("hook", str(self.events), stdin=json.dumps({"event": "stdin"}))
        self.assertEqual((result.returncode, result.stdout.strip()), (0, "cli-skipped"))
        self.assertEqual(json.loads(self.events.read_text())["event"], "stdin")

    def test_a_hook_with_invalid_json_still_fails(self):
        result = self.run_entry("hook", str(self.events), "{")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("JSONDecodeError", result.stderr)
        self.assertFalse(self.events.exists())

    def test_other_invocations_still_dispatch_through_the_cli(self):
        result = self.run_entry("--version")
        self.assertEqual(result.returncode, 0)
        self.assertIn("cli-imported", result.stdout)


if __name__ == "__main__":
    unittest.main()
