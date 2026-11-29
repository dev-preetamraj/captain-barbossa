"""Recruiting a claude or codex crew starts a protocol owner, hands it the task as one
submit command and opens a read-only viewer pane; nothing is typed into a pane. The
[crew] transport = "pane" switch falls back to pane crew."""

import contextlib
import io
import json
import os
from unittest.mock import patch

from home_isolation import HERDR, SessionCase

from captain_barbossa import (
    agents,
    cli,
    config,
    protocol_owner,
    protocol_state,
    runtime,
    sessions,
    store,
)
from captain_barbossa.crew import Crew

VERSIONS = {"codex": "codex-cli 0.172.0", "claude": "2.1.332 (Claude Code)", "pi": "0.73.0"}


class ProtocolCrewRecruitTests(SessionCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, HERDR))
        self.directory, self.meta = sessions.session(self.project, self.pane, create=True)
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.calls = []

    def herdr(self, *call, **kwargs):
        self.calls.append(call)
        if call[:2] == ("pane", "read"):
            return "~/project $ "
        if call[:2] == ("pane", "split"):
            return {"pane": {"pane_id": "w1:p9", "tab_id": "w1:t1", "terminal_id": "term"}}
        return {}

    def recruit(self, provider):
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
                "--placement",
                "pane",
                "--split-pane",
                "w1:p1",
            ]
        )

        # A real owner holds its lock from the claim on; the claim is when start returns.
        def claim(base):
            self.enterContext(store.lock(protocol_state.paths(base)["owner_lock"]))

        with (
            patch.object(agents, "executable", return_value=f"/bin/{provider}"),
            patch.object(agents, "native_version", return_value=VERSIONS[provider]),
            patch.object(protocol_owner, "start", side_effect=claim) as start,
            patch.object(runtime, "herdr", side_effect=self.herdr),
        ):
            agents.create_crew(args, self.pane, self.project)
        current = sessions.Session(self.directory, store.read_json(self.directory / "session.json"))
        crew = Crew("jack", current.meta["crew"]["jack"], current)
        start.assert_called_once_with(crew.protocol_base)
        return crew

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

    def test_retained_claude_protocol_pins_history_and_keeps_its_gate(self):
        # Dormant adapter coverage; normal recruitment now selects the native pane.
        with patch.object(agents, "protocol_transport", return_value=True):
            crew = self.recruit("claude")
        launch = protocol_state.read_launch(crew.protocol_base)
        history = store.read_json(self.directory / "native-history" / f"{crew.events.stem}.json")
        self.assertIn(launch["native_id"], json.dumps(history))
        self.assertEqual(launch["options"]["permission_mode"], "auto")
        self.assertIn("PreToolUse", launch["options"]["settings"]["hooks"])

    def test_pi_uses_pane_writer_and_socket_owner(self):
        with patch("captain_barbossa.models.resolve_model", return_value="openai/gpt-test"):
            crew = self.recruit("pi")
        launch = protocol_state.read_launch(crew.protocol_base)
        self.assertTrue(launch["pane_native"])
        self.assertEqual(launch["lifetime_id"], crew.record["lifetime_id"])
        self.assertTrue(launch["socket"].endswith("pi.sock"))
        script = (self.directory / "crew-jack.sh").read_text()
        self.assertIn("captain_barbossa.lifetime", script)
        self.assertNotIn("protocol_view", script)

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
