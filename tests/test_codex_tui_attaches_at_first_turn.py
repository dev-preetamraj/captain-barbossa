"""The native Codex TUI attaches when turn 1 starts, not after it completes: Codex writes the
rollout `resume` needs before it answers the first turn/start."""

import tempfile
import unittest
from pathlib import Path

from captain_barbossa import protocol_owner, protocol_state
from captain_barbossa.protocol_state import Event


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

    def test_the_first_turn_start_marks_the_tui_ready(self):
        self.owner._event(Event("turn", data={"state": "started", "turn": "t1"}))
        self.assertTrue(protocol_state.read_launch(self.base)["tui_ready"])

    def test_a_launch_without_an_endpoint_has_no_tui(self):
        self.owner.launch.pop("endpoint")
        self.owner._event(Event("turn", data={"state": "started", "turn": "t1"}))
        self.assertNotIn("tui_ready", protocol_state.read_launch(self.base))


if __name__ == "__main__":
    unittest.main()
