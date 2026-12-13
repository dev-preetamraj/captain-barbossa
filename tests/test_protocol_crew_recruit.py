"""Protocol crew recruitment, pane fallback, and dismissal after owner exit."""

import contextlib
import io
import json
import os
import signal
from unittest.mock import patch

from home_isolation import HERDR, SessionCase
from stubborn_process import alive, stubborn, wait_for_exit

from captain_barbossa import cli, lifetime
from captain_barbossa.commands import agents
from captain_barbossa.coordination import protocol, protocol_owner
from captain_barbossa.coordination.crew import Crew
from captain_barbossa.foundation import config, hosts, processes, runtime, sessions, store
from captain_barbossa.foundation.herdr_app import HerdrApp
from captain_barbossa.foundation.host import TerminalIdentity
from captain_barbossa.native.pane import Pane
from captain_barbossa.transport import protocol_state

VERSIONS = {"codex": "codex-cli 0.172.0", "claude": "2.1.332 (Claude Code)", "pi": "0.73.0"}


class ProtocolCrewRecruitTests(SessionCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, HERDR))
        self.directory, self.meta = sessions.session(self.project, self.pane, create=True)
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.stderr = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.owner = self.enterContext(contextlib.ExitStack())
        self.calls = []

    def herdr(self, *call, **kwargs):
        self.calls.append(call)
        if call[:2] == ("pane", "read"):
            return "~/project $ "
        if call[:2] == ("pane", "split"):
            return {"pane": {"pane_id": "w1:p9", "tab_id": "w1:t1", "terminal_id": "term"}}
        return {}

    def recruit(self, provider, *, version=None, use_protocol=True):
        args = cli.parser().parse_args(
            [
                "--session",
                self.meta["id"],
                "crew",
                "jack",
                "--agent",
                provider,
                *(["--model", "openai/gpt-test"] if provider == "pi" else []),
                "--task",
                "edit a",
                "--owns",
                "a.txt",
                "--allow",
                "edit",
                *(
                    []
                    if self.pane.get("host")
                    else [
                        "--placement",
                        "pane",
                        "--split-pane",
                        "w1:p1",
                    ]
                ),
            ]
        )

        # A real owner holds its lock from the claim on; the claim is when start returns.
        def claim(base):
            self.owner.enter_context(store.lock(protocol_state.paths(base)["owner_lock"]))

        with (
            patch.object(agents, "executable", return_value=f"/bin/{provider}"),
            patch.object(
                agents, "native_version", return_value=version or VERSIONS[provider]
            ) as probe,
            patch.object(protocol_owner, "start", side_effect=claim) as start,
            patch.object(runtime, "herdr", side_effect=self.herdr),
            patch.object(Pane, "wait_for_crew", return_value="idle") as pane_start,
        ):
            agents.create_crew(args, self.pane, self.project)
        if provider != "pi":
            probe.assert_called_once_with(f"/bin/{provider}")
        current = sessions.Session(self.directory, store.read_json(self.directory / "session.json"))
        crew = Crew("jack", current.meta["crew"]["jack"], current)
        if use_protocol:
            start.assert_called_once_with(crew.protocol_base)
            pane_start.assert_not_called()
        else:
            start.assert_not_called()
            pane_start.assert_called_once_with(crew.record["pane"], provider)
        return crew

    def consume_initial_mail(self, crew):
        files = protocol_state.paths(crew.protocol_base)
        [command] = files["commands"].glob("*.json")
        line = protocol_state.encode(
            {"n": 1, "kind": "consumed", "command": store.read_json(command)["id"]}
        )
        protocol_state.append(files["journal"], line, protocol_state.JOURNAL_LIMIT)

    def dismiss(self):
        args = cli.parser().parse_args(["--session", self.meta["id"], "dismiss", "jack"])
        with patch.object(runtime, "herdr", side_effect=self.herdr):
            agents.dismiss_crew(args, self.pane, self.project)

    def assert_dismissed_after_owner_exit(self, crew, owner_state):
        response = protocol.wait(crew, 0)
        self.assertEqual(response["status"], "error")
        self.assertIn("[protocol-exit]", response["summary"])
        self.assertIn(owner_state, response["summary"])
        self.dismiss()  # no report, no ack of the exit notice, and no --force
        self.assertIn(("pane", "close", crew.record["pane"]), self.calls)
        assignment = protocol.active_assignment(crew)
        self.assertEqual((assignment["state"], assignment["outcome"]), ("done", "lost"))
        record = store.read_json(crew.session.meta_path)["crew"]["jack"]
        self.assertEqual(record["status"], "dismissed")

    def test_codex_crew_runs_through_its_owner_with_a_viewer_pane(self):
        crew = self.recruit("codex")
        self.assertEqual((crew.record["execution"], crew.record["pane"]), ("protocol", "w1:p9"))
        launch = protocol_state.read_launch(crew.protocol_base)
        self.assertEqual(
            (launch["options"]["approval"], launch["options"]["sandbox"]),
            ("on-request", "workspace-write"),
        )
        self.assertNotIn("inbox", json.dumps(launch["options"]))
        [command] = protocol_state.paths(crew.protocol_base)["commands"].glob("*.json")
        command = store.read_json(command)
        self.assertEqual(command["kind"], "submit")
        self.assertTrue(command["data"]["text"].endswith("edit a"))
        self.assertIn("protocol_view", (self.directory / "crew-jack.sh").read_text())
        typed = [
            call for call in self.calls if call[0] == "agent" or call[:2] == ("pane", "send-text")
        ]
        self.assertEqual(typed, [])

    def test_owner_recruit_prepares_history_and_instructions_once(self):
        with (
            patch.object(
                agents.native_history, "prepare", wraps=agents.native_history.prepare
            ) as history,
            patch.object(
                agents.instructions,
                "agent_instructions",
                wraps=agents.instructions.agent_instructions,
            ) as instructions,
            patch.object(agents.instructions, "native_args") as native_args,
            patch.object(lifetime, "bind") as bind,
        ):
            self.recruit("codex")
        history.assert_called_once()
        instructions.assert_called_once()
        self.assertTrue(instructions.call_args.kwargs["protocol"])
        native_args.assert_not_called()
        bind.assert_not_called()

    def test_viewer_failure_does_not_release_owner_assignment_or_lose_mail(self):
        with patch.object(agents, "open_pane", side_effect=runtime.CaptainError("no viewer")):
            crew = self.recruit("codex")
        self.assertEqual(crew.record["status"], "started")
        self.assertNotIn("pane", crew.record)
        self.assertNotEqual(protocol.active_assignment(crew)["state"], "done")
        self.assertEqual(
            len(list(protocol_state.paths(crew.protocol_base)["commands"].glob("*.json"))), 1
        )
        self.assertIn("runs without its viewer pane", self.stderr.getvalue())

    def test_owner_setup_failure_releases_assignment(self):
        with (
            patch.object(protocol_owner, "prepare", side_effect=ValueError("bad options")),
            self.assertRaisesRegex(ValueError, "bad options"),
        ):
            self.recruit("codex")
        current = sessions.Session(self.directory, store.read_json(self.directory / "session.json"))
        crew = Crew("jack", current.meta["crew"]["jack"], current)
        self.assertEqual(crew.record["status"], "dismissed")
        self.assertEqual(protocol.active_assignment(crew)["state"], "done")
        self.assertFalse(any(call[:2] == ("pane", "split") for call in self.calls))

    def test_old_codex_recruits_in_its_native_pane_and_explains_fallback(self):
        crew = self.recruit("codex", version="codex-cli 0.171.9", use_protocol=False)
        self.assertFalse(crew.is_protocol)
        self.assertFalse(crew.protocol_base.exists())
        self.assertEqual(crew.record["status"], "started")
        self.assertIn(("pane", "run", "w1:p9", '/bin/sh "$CAPTAIN_CREW_LAUNCHER"'), self.calls)
        output = self.stderr.getvalue()
        self.assertIn("codex-cli 0.171.9 is below the protocol minimum (0.172.0)", output)
        self.assertIn("Jack falls back to pane crew", output)

    def test_failed_owner_can_be_dismissed_without_a_report(self):
        crew = self.recruit("codex")
        self.consume_initial_mail(crew)
        protocol_state.update_launch(crew.protocol_base, state="failed")
        self.owner.close()
        self.assert_dismissed_after_owner_exit(crew, "failed")

    def lose_owner(self):
        crew = self.recruit("codex")
        self.consume_initial_mail(crew)
        self.owner.close()
        ref = crew.record["lifetime_id"]
        record = lifetime.read(crew.session, ref)
        store.write_json(
            self.directory / "lifetimes" / f"{ref}.json",
            {**record, "state": "claimed", "group": 12345},
        )
        return crew

    def test_lost_owner_can_be_dismissed_after_its_group_is_gone(self):
        crew = self.lose_owner()
        with patch.object(lifetime.os, "killpg", side_effect=ProcessLookupError):
            self.assert_dismissed_after_owner_exit(crew, "lost")

    def test_lost_owner_does_not_bypass_group_shutdown_proof(self):
        crew = self.lose_owner()
        with (
            patch.object(lifetime.os, "killpg", return_value=None),
            self.assertRaisesRegex(runtime.CaptainError, "cleanup-pending"),
        ):
            self.dismiss()
        self.assertNotEqual(protocol.active_assignment(crew)["state"], "done")
        self.assertNotIn(("pane", "close", crew.record["pane"]), self.calls)

    def test_live_owner_requires_a_report_even_if_mail_is_unread(self):
        crew = self.recruit("codex")
        with self.assertRaisesRegex(runtime.CaptainError, "no done report"):
            self.dismiss()
        self.consume_initial_mail(crew)
        with self.assertRaisesRegex(runtime.CaptainError, "no done report"):
            self.dismiss()
        self.assertNotIn(("pane", "close", crew.record["pane"]), self.calls)
        self.assertFalse(lifetime.read(crew.session, crew.record["lifetime_id"])["revoked"])

    def test_retained_claude_protocol_pins_history_and_keeps_its_gate(self):
        # Dormant adapter coverage; normal recruitment now selects the native pane.
        with patch.object(agents, "protocol_transport", return_value=True):
            crew = self.recruit("claude")
        launch = protocol_state.read_launch(crew.protocol_base)
        history = store.read_json(self.directory / "native-history" / f"{crew.events.stem}.json")
        self.assertIn(launch["native_id"], json.dumps(history))
        self.assertEqual(launch["options"]["permission_mode"], "auto")
        self.assertIn("PreToolUse", launch["options"]["settings"]["hooks"])

    def test_app_pi_keeps_protocol_mail_and_managed_writer_without_tui_calls(self):
        parent = TerminalIdentity("herdr-app", "/core.sock", "t1", "w1", "w1:t1", "w1:p1")
        child = TerminalIdentity("herdr-app", "/core.sock", "t2", "w1", "w1:t2", "w1:p2")
        self.pane["host"] = hosts.binding(HerdrApp("/app.sock"), parent)
        self.meta["host"] = self.pane["host"]
        store.write_json(self.directory / "session.json", self.meta)
        with (
            patch("captain_barbossa.native.models.resolve_model", return_value="openai/gpt-test"),
            patch.object(HerdrApp, "open_terminal", return_value=child),
            patch.object(HerdrApp, "send_text") as sent,
        ):
            crew = self.recruit("pi")
        self.assertEqual(self.calls, [])
        sent.assert_called_once_with(child, '/bin/sh "$CAPTAIN_CREW_LAUNCHER"')
        self.assertEqual(crew.record["host"]["terminal_id"], "t2")
        self.assertTrue(protocol_state.read_launch(crew.protocol_base)["pane_native"])
        [command] = protocol_state.paths(crew.protocol_base)["commands"].glob("*.json")
        self.assertEqual(store.read_json(command)["kind"], "submit")
        self.assertEqual(
            lifetime.read(crew.session, crew.record["lifetime_id"])["pane"]["host"],
            crew.record["host"],
        )

    def test_pi_uses_pane_writer_and_socket_owner(self):
        with patch("captain_barbossa.native.models.resolve_model", return_value="openai/gpt-test"):
            crew = self.recruit("pi")
        launch = protocol_state.read_launch(crew.protocol_base)
        self.assertTrue(launch["pane_native"])
        self.assertEqual(launch["lifetime_id"], crew.record["lifetime_id"])
        self.assertTrue(launch["socket"].endswith("pi.sock"))
        script = (self.directory / "crew-jack.sh").read_text()
        self.assertIn("captain_barbossa.lifetime", script)
        self.assertNotIn("protocol_view", script)

    def test_timed_out_version_probe_reaps_a_term_ignoring_descendant(self):
        binary, evidence = self.root / "codex", self.root / "pids.json"
        stubborn(binary, evidence)
        capture = processes.capture
        with (
            patch.object(processes, "GROUP_TERMINATE_TIMEOUT", 0.1),
            patch.object(
                processes,
                "capture",
                side_effect=lambda root, command, **kwargs: capture(
                    root, command, **{**kwargs, "timeout": 2}
                ),
            ),
            self.assertRaisesRegex(runtime.CaptainError, r"\[protocol-version\].*exceeded"),
        ):
            agents.native_version(str(binary))
        pids = json.loads(evidence.read_text())[:2]
        self.addCleanup(lambda: [os.kill(pid, signal.SIGKILL) for pid in pids if alive(pid)])
        self.assertFalse(wait_for_exit(pids))

    def test_pane_transport_switch_falls_back(self):
        with patch.object(config, "text", return_value="pane"):
            self.assertFalse(agents.protocol_transport("claude", True))
        with patch.object(config, "text", return_value="protocol"):
            self.assertFalse(agents.protocol_transport("claude", True))
            self.assertTrue(agents.protocol_transport("codex", True))
            self.assertTrue(agents.protocol_transport("pi", True))
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertFalse(agents.protocol_transport("codex", False))
        with (
            patch.object(config, "text", return_value="tmux"),
            self.assertRaises(runtime.CaptainError),
        ):
            agents.protocol_transport("codex", True)
