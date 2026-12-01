"""The native Codex TUI attaches when turn 1 starts, not after it completes: Codex writes the
rollout `resume` needs before it answers the first turn/start."""

import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from captain_barbossa import protocol_view
from captain_barbossa.coordination import protocol_owner
from captain_barbossa.foundation import store
from captain_barbossa.transport import protocol_state
from captain_barbossa.transport.protocol_state import Event


class CodexTuiAttachTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        launch = {
            "schema": protocol_state.SCHEMA,
            "epoch": "e" * 32,
            "endpoint": "unix:///tmp/rpc.sock",
            "state": "ready",
        }
        protocol_state.write_launch(self.base, launch)
        self.owner = protocol_owner.Owner(self.base, launch)

    def test_the_start_reply_marks_the_tui_ready_before_turn_started(self):
        self.owner._event(Event("tui_ready"))
        self.assertTrue(protocol_state.read_launch(self.base)["tui_ready"])

    def test_native_pane_uses_default_screen_behavior(self):
        launch = {
            **self.owner.launch,
            "provider": "codex",
            "binary": "/bin/codex",
            "native_id": "thread",
        }
        out = io.StringIO()
        with (
            store.lock(protocol_state.paths(self.base)["owner_lock"]),
            patch.object(
                protocol_view, "read_launch", side_effect=[launch, {**launch, "tui_ready": True}]
            ),
            patch.object(protocol_view.time, "sleep"),
            patch.object(protocol_view.sys, "stdout", out),
            patch.object(protocol_view.os, "execv") as execute,
        ):
            protocol_view.pane(self.base)
            self.assertEqual(out.getvalue(), "Waiting for Codex's first persisted turn...\n")
            execute.assert_called_once_with(
                "/bin/codex",
                [
                    "/bin/codex",
                    "--remote",
                    "unix:///tmp/rpc.sock",
                    "resume",
                    "thread",
                ],
            )

    def test_a_lost_owner_ends_the_wait_without_attaching(self):
        protocol_state.write_launch(
            self.base,
            {**self.owner.launch, "provider": "codex", "binary": "/bin/codex"},
        )
        out = io.StringIO()
        with (
            patch.object(protocol_view.time, "sleep") as sleep,
            patch.object(protocol_view.sys, "stdout", out),
            patch.object(protocol_view.os, "execv") as execute,
        ):
            protocol_view.pane(self.base)
        sleep.assert_not_called()
        execute.assert_not_called()
        self.assertIn("lost", out.getvalue())

    def test_attachment_requires_codex_and_an_endpoint(self):
        for launch in ({"provider": "codex"}, {**self.owner.launch, "provider": "claude"}):
            with self.subTest(launch=launch):
                protocol_state.write_launch(self.base, {"schema": protocol_state.SCHEMA, **launch})
                with self.assertRaisesRegex(SystemExit, "requires a Codex launch"):
                    protocol_view.pane(self.base)

    def test_a_launch_without_an_endpoint_has_no_tui(self):
        self.owner.launch.pop("endpoint")
        self.owner._event(Event("tui_ready"))
        self.assertNotIn("tui_ready", protocol_state.read_launch(self.base))


if __name__ == "__main__":
    unittest.main()
