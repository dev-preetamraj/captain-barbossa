"""`crew --dry-run` resolves a recruit's choices and sources without touching any state."""

import contextlib
import io
import json
from unittest.mock import patch

from captain_barbossa import cli
from captain_barbossa.commands import agents
from captain_barbossa.foundation import config, runtime, sessions
from captain_barbossa.foundation.runtime import CaptainError
from captain_barbossa.native.pane import Pane
from tests.home_isolation import SessionCase, pane_transport

READS = {("tab", "list"), ("pane", "list")}


class CrewDryRunTests(SessionCase):
    def setUp(self):
        super().setUp()
        pane_transport(self)
        self.directory, self.meta = sessions.session(self.project, self.pane, create=True)
        self.settings = {}
        self.enterContext(
            patch.object(config, "settings", lambda: config.merge(config.defaults(), self.settings))
        )
        self.enterContext(patch.object(config, "source", return_value=None))
        self.api = self.enterContext(
            patch.object(
                runtime,
                "herdr",
                return_value={"tabs": [{"tab_id": self.pane["tab_id"]}], "panes": [self.pane]},
            )
        )
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))

    def args(self, *flags):
        return cli.parser().parse_args(
            ["--session", self.meta["id"], "crew", "--task", "review", *flags]
        )

    def run_crew(self, *flags):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            agents.create_crew(self.args(*flags), self.pane, self.project)
        return out.getvalue()

    def files(self):
        return {p: p.read_bytes() for p in self.directory.rglob("*") if p.is_file()}

    def test_text_names_each_choice_with_its_source(self):
        output = self.run_crew("--dry-run", "--agent", "codex", "--placement", "tab")
        self.assertIn("A real recruit resolves again", output)
        self.assertRegex(output, r"agent\s+codex\s+\(--agent\)")
        self.assertRegex(output, r"placement\s+tab\s+\(--placement\)")
        self.assertRegex(output, r"checkout\s+\w+\s+\(\[crew\] checkout")
        self.assertRegex(output, r"execution\s+foreground")

    def test_json_carries_effective_choices_and_sources(self):
        self.settings = {"profiles": {"review": {"agent": "codex", "model": "strong"}}}
        result = json.loads(self.run_crew("--dry-run", "--json", "--profile", "review"))
        self.assertTrue(result["dry_run"])
        self.assertEqual(result["effective"]["agent"], "codex")
        self.assertEqual(
            result["effective"]["model"], config.defaults()["models"]["codex"]["strong"]
        )
        self.assertIn("profiles.review", result["sources"]["agent"])
        self.assertLessEqual(set(result["effective"]), set(result["sources"]))

    def test_background_resolution_has_no_placement(self):
        result = json.loads(
            self.run_crew("--dry-run", "--json", "--background", "--agent", "codex")
        )
        self.assertEqual(result["effective"]["execution"], "background")
        self.assertNotIn("placement", result["effective"])
        self.assertEqual(result["sources"]["execution"], "--background")

    def test_nothing_is_reserved_written_or_opened(self):
        before = self.files()
        self.run_crew("--dry-run", "--agent", "codex", "jack")
        self.assertEqual(self.files(), before)
        self.assertEqual(sessions.read_session(self.project, self.meta["id"]).meta["crew"], {})
        self.assertLessEqual({call.args[:2] for call in self.api.call_args_list}, READS)

    def test_dry_run_matches_what_a_real_recruit_then_resolves(self):
        flags = ("--agent", "codex", "--placement", "tab", "--checkout", "shared")
        dry = json.loads(self.run_crew("--dry-run", "--json", *flags))
        self.api.return_value = {
            "tabs": [{"tab_id": self.pane["tab_id"]}],
            "panes": [self.pane],
            "root_pane": {"pane_id": "w1:p9", "terminal_id": "crew-terminal"},
            "tab_id": "w1:t9",
        }
        with (
            patch.object(agents, "executable", return_value="/bin/codex"),
            patch.object(agents, "shell_ready_for_input", return_value=True),
            patch.object(agents.protocol, "ring"),
            patch.object(Pane, "wait_for_crew"),
        ):
            real = json.loads(self.run_crew(*flags))
        self.assertEqual(dry["effective"]["agent"], real["provider"])
        self.assertEqual(dry["effective"]["model"], real["model"])
        self.assertEqual(dry["effective"]["checkout"], real["checkout"])
        self.assertEqual(dry["effective"]["placement"], real["placement"])

    def test_json_without_dry_run_is_refused(self):
        with self.assertRaises(CaptainError):
            self.run_crew("--json")
