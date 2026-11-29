"""The protocol crew pane is plain text: terminal controls stripped, tool output clipped,
unrendered fields hidden, and a replaced display file never repeats a record."""

import io
import json

from home_isolation import SessionCase

from captain_barbossa import protocol_state, protocol_view, sessions, store


class ViewTextTests(SessionCase):
    def setUp(self):
        super().setUp()
        session = sessions.Session(self.root / "session", {})
        self.base = protocol_state.directory(session, "will", "b" * 32)
        store.private_dir(self.base)
        protocol_state.write_launch(
            self.base,
            {
                "schema": protocol_state.SCHEMA,
                "crew": "will",
                "provider": "claude",
                "model": "\x1b[31mopus\x1b[0m",
                "incarnation": "b" * 32,
                "state": "ready",
            },
        )
        self.display = protocol_state.paths(self.base)["display"]

    def write(self, *records):
        for record in records:
            protocol_state.ring(self.display, json.dumps(record).encode() + b"\n", 1 << 20)

    def test_terminal_controls_are_stripped(self):
        text = "a\x1b[2Jb\x1b]0;owned\x07c\x1b]8;;http://x\x1b\\d\x9be\rf\x00g\n\th"
        self.assertEqual(protocol_view.clean(text), "abcdefg\n\th")

    def test_tool_output_is_clipped_and_unrendered_fields_stay_hidden(self):
        line = protocol_view.render(
            {"kind": "tool", "data": {"name": "Bash", "phase": "result", "summary": "y" * 1000}}
        )
        self.assertTrue(line.startswith("< Bash: " + "y" * protocol_view.TOOL_LIMIT + "... ("))
        shown = protocol_view.render({"kind": "text", "data": {"text": "hi", "raw": "secret"}})
        self.assertEqual(shown, "hi")
        mail = {"kind": "consumed", "command": "c" * 32, "what": "submit", "data": {}}
        self.assertEqual(protocol_view.render(mail), "[submit cccccccc consumed]")

    def test_follow_replays_without_repeats_and_stops_at_owner_exit(self):
        self.write({"n": 1, "kind": "text", "data": {"text": "one"}})
        # A ring rewrite replaces the file and may carry records already shown.
        store.write_text(
            self.display,
            json.dumps({"n": 1, "kind": "text", "data": {"text": "one"}})
            + "\n"
            + json.dumps({"n": 2, "kind": "text", "data": {"text": "two"}})
            + "\n",
        )
        self.write({"n": 3, "kind": "exit", "data": {"reason": "shutdown"}})
        out = io.StringIO()
        protocol_view.follow(self.base, out)
        self.assertEqual(
            out.getvalue().splitlines(),
            [
                "will | claude opus | incarnation bbbbbbbb | read-only: use captain commands",
                "one",
                "two",
                "[owner exited: shutdown]",
            ],
        )
