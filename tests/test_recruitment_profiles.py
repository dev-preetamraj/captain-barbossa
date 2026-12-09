"""Skill profiles enrich worker context without changing recruitment choices."""

import contextlib
import io
import json
from types import SimpleNamespace
from unittest.mock import patch

from captain_barbossa import cli
from captain_barbossa.commands import agents, do, profiles
from captain_barbossa.coordination import background, protocol
from captain_barbossa.foundation import config, runtime, sessions
from captain_barbossa.foundation.store import read_json
from captain_barbossa.native import instructions, skill_profiles
from captain_barbossa.native.pane import Pane
from tests.home_isolation import SessionCase, pane_transport


class RecruitmentProfilesTests(SessionCase):
    def setUp(self):
        super().setUp()
        pane_transport(self)
        self.directory, self.meta = sessions.session(self.project, self.pane, create=True)
        self.settings = {}
        self.text = "Skill profile review: inspect carefully"
        self.profile = SimpleNamespace(name="review", revision=1, text=self.text)
        self.load = self.enterContext(
            patch.object(skill_profiles, "load", return_value=self.profile)
        )
        self.enterContext(
            patch.object(config, "settings", lambda: config.merge(config.defaults(), self.settings))
        )
        self.enterContext(patch.object(config, "source", return_value=None))
        self.enterContext(patch.object(agents, "executable", return_value="/bin/codex"))
        self.enterContext(patch.object(agents, "shell_ready_for_input", return_value=True))
        self.enterContext(patch.object(Pane, "wait_for_crew"))
        self.enterContext(patch.object(protocol, "ring"))
        self.api = self.enterContext(
            patch.object(
                runtime,
                "herdr",
                return_value={
                    "tabs": [{"tab_id": self.pane["tab_id"]}],
                    "panes": [self.pane],
                    "root_pane": {"pane_id": "w1:p9", "terminal_id": "crew-terminal"},
                    "tab_id": "w1:t9",
                },
            )
        )
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))

    def args(self, *flags):
        return cli.parser().parse_args(
            ["--session", self.meta["id"], "crew", "--task", "review", *flags]
        )

    def recruit_with_stderr(self, *flags):
        with (
            contextlib.redirect_stdout(io.StringIO()) as out,
            contextlib.redirect_stderr(io.StringIO()) as error,
        ):
            agents.create_crew(self.args(*flags), self.pane, self.project)
        return json.loads(out.getvalue()), error.getvalue()

    def recruit(self, *flags):
        result, _ = self.recruit_with_stderr(*flags)
        return result

    def test_foreground_profile_is_snapshotted_and_appended_to_instructions(self):
        with patch.object(instructions, "native_args", wraps=instructions.native_args) as native:
            result = self.recruit(
                "--profile", "review", "--agent", "codex", "--model", "strong", "--placement", "tab"
            )
        self.load.assert_called_once_with("review")
        self.assertIn(self.text, native.call_args.args[1])
        self.assertEqual(result["provider"], "codex")
        self.assertEqual(result["placement"], "tab")
        self.assertEqual(result["model"], config.defaults()["models"]["codex"]["strong"])
        expected = {
            "name": "review",
            "revision": 1,
            "text": self.text,
        }
        self.assertEqual(result["skill_profile"], expected)
        saved = read_json(self.directory / "session.json")["crew"][result["id"]]
        self.assertEqual(saved["skill_profile"], expected)
        self.assertNotIn("effective", saved)
        self.assertNotIn("profile", saved)

    def test_followup_keeps_snapshot_without_reloading_profile(self):
        result = self.recruit("--profile", "review", "--agent", "codex", "--placement", "tab")
        with protocol.checkpoint(self.directory) as state:
            previous = state["active"][result["id"]]
            assignment = state["assignments"][previous]
            assignment.update(state="done", pending=None, ack_seq=len(assignment["notices"]))
        self.load.side_effect = runtime.CaptainError("profile removed since recruitment")
        args = cli.parser().parse_args(
            [
                "--session",
                self.meta["id"],
                "assign",
                result["id"],
                "--task",
                "follow up",
                "--handoff",
                previous,
            ]
        )
        with (
            contextlib.redirect_stdout(io.StringIO()),
            patch.object(protocol, "deliver", return_value="message-id"),
        ):
            agents.protocol_command(args, self.pane, self.project)
        saved = read_json(self.directory / "session.json")["crew"][result["id"]]
        self.assertEqual(saved["skill_profile"], result["skill_profile"])
        self.load.assert_called_once_with("review")

    def test_no_profile_short_placement_flag_recruits_with_flag_provenance(self):
        result, printed = self.recruit_with_stderr("--agent", "codex", "--p", "tab")
        self.assertEqual(result["placement"], "tab")
        self.assertIn('"placement": "--placement"', printed)
        saved = read_json(self.directory / "session.json")["crew"][result["id"]]
        self.assertEqual(saved["placement"], result["placement"])
        self.assertNotIn("sources", saved)
        self.assertNotIn("skill_profile", saved)
        self.load.assert_not_called()
        self.assertNotIn("profile", result)
        self.assertNotIn("profile", saved)

    def test_background_profile_is_snapshotted_and_included_in_prompt(self):
        with (
            patch.object(background, "start"),
            patch.object(background, "headless_argv", wraps=background.headless_argv) as argv,
        ):
            result = self.recruit("--profile", "review", "--background", "--agent", "codex")
        self.api.assert_not_called()
        self.assertEqual(result["execution"], "background")
        self.assertIn(self.text, argv.call_args.args[2])

    def test_invalid_profile_allocates_nothing(self):
        self.load.side_effect = runtime.CaptainError("Unknown skill profile")
        for flags in ((), ("--background",)):
            with (
                self.subTest(flags=flags),
                patch.object(agents, "session") as session,
                self.assertRaisesRegex(runtime.CaptainError, "Unknown skill profile"),
            ):
                self.recruit("--profile", "missing", *flags)
            session.assert_not_called()
        self.api.assert_not_called()

    def test_legacy_presets_error_with_plain_flag_migration(self):
        self.settings = {"profiles": {"review": {"agent": "codex"}}}
        with self.assertRaisesRegex(runtime.CaptainError, "removed.*plain --agent"):
            self.recruit("--profile", "review")
        self.load.assert_not_called()
        self.api.assert_not_called()
        self.assertEqual(read_json(self.directory / "session.json")["crew"], {})

    def test_omitting_profile_does_not_load_or_read_presets(self):
        with patch.object(config, "lookup") as lookup:
            self.assertIsNone(profiles.selected(None))
        lookup.assert_not_called()
        self.load.assert_not_called()

    def test_quiet_rejects_invalid_profile_before_launch(self):
        self.load.side_effect = runtime.CaptainError("Unknown skill profile")
        args = cli.parser().parse_args(["quiet", "--task", "review", "--profile", "missing"])
        with (
            patch.object(do, "capture") as capture,
            self.assertRaisesRegex(runtime.CaptainError, "Unknown skill profile"),
        ):
            do._quiet(args, self.project, self.directory)
        capture.assert_not_called()

    def test_quiet_appends_profile_to_prompt(self):
        (self.directory / "captain.json").write_text('{"provider":"codex"}')
        args = cli.parser().parse_args(["quiet", "--task", "review", "--profile", "review"])
        with (
            patch.object(do, "executable", return_value="/bin/codex"),
            patch.object(do, "headless_argv", return_value=["codex"]) as argv,
            patch.object(
                do, "capture", return_value=SimpleNamespace(stdout="ok", stderr="", returncode=0)
            ),
            patch.object(do, "headless_report", return_value=("ok", {})),
        ):
            do._quiet(args, self.project, self.directory)
        self.assertIn(self.text, argv.call_args.args[2])

    def test_profile_commands_need_no_session_or_pane(self):
        with (
            patch.object(skill_profiles, "index", return_value="review: use_when reviewing"),
            patch.object(cli, "current_pane") as pane,
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            self.assertEqual(cli.main(["profile", "list"]), 0)
            self.assertEqual(cli.main(["profile", "show", "review"]), 0)
        self.assertIn("use_when reviewing", output.getvalue())
        self.assertIn(self.text, output.getvalue())
        pane.assert_not_called()

    def test_captain_gets_index_but_crew_does_not(self):
        with patch.object(skill_profiles, "index", return_value="PROFILE INDEX") as index:
            captain = instructions.agent_instructions(self.directory, "captain")
            crew = instructions.agent_instructions(self.directory, "crew member Jack")
        self.assertIn("PROFILE INDEX", captain)
        self.assertIn("always use one the user names", captain)
        self.assertNotIn("PROFILE INDEX", crew)
        index.assert_called_once_with()
