"""Captain checkpoints and Claude context-boundary hooks, without native model calls."""

import contextlib
import io
import json
import os
import subprocess
from datetime import datetime, timedelta
from unittest.mock import patch

from captain_barbossa import cli
from captain_barbossa.coordination import protocol
from captain_barbossa.coordination.crew import Crew
from captain_barbossa.foundation import sessions
from captain_barbossa.foundation.store import read_json, write_json
from captain_barbossa.lifecycle import checkpoint
from captain_barbossa.native.instructions import hook_command
from tests.home_isolation import SessionCase


class CaptainCheckpointTests(SessionCase):
    def setUp(self) -> None:
        super().setUp()
        self.current = sessions.session(self.project, self.pane, create=True)
        self.directory = self.current.directory
        (self.directory / "events").mkdir()
        self.current.meta["captain_provider"] = "claude"
        write_json(self.directory / "session.json", self.current.meta)
        write_json(self.directory / "captain.json", {"generation": "launch-one"})
        self.transcript = self.root / "transcript.jsonl"
        self.enterContext(patch("captain_barbossa.cli.active_project", return_value=self.project))

    def hook(self, kind: str, **fields: object) -> str:
        event = {
            "hook_event_name": kind,
            "session_id": "native-one",
            "transcript_path": str(self.transcript),
            **fields,
        }
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(
                cli.main(["hook", str(self.current.events("captain")), json.dumps(event)]), 0
            )
        return output.getvalue()

    def native_hook(
        self, kind: str, crew_id: str = "captain", **fields: object
    ) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            hook_command(self.current.events(crew_id)),
            input=json.dumps(
                {
                    "hook_event_name": kind,
                    "session_id": "native-one",
                    "transcript_path": str(self.transcript),
                    **fields,
                }
            ),
            capture_output=True,
            text=True,
            cwd=self.root,
            timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def context(self, tokens: int, native_id: str = "native-one") -> None:
        with self.transcript.open("a", encoding="utf-8") as file:
            file.write(
                json.dumps(
                    {
                        "type": "assistant",
                        "sessionId": native_id,
                        "message": {
                            "usage": {
                                "input_tokens": 1000,
                                "cache_read_input_tokens": tokens - 1500,
                                "cache_creation_input_tokens": 500,
                                "output_tokens": 100000,
                            }
                        },
                    }
                )
                + "\n"
            )

    def save(self, *fields: str) -> tuple[int, str]:
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            result = cli.main(
                [
                    "--session",
                    self.current.meta["id"],
                    "checkpoint",
                    *(fields or ("--state", "Tests passing", "--next", "Review diff")),
                ]
            )
        return result, output.getvalue()

    def test_real_module_command_dispatches_captain_stop_and_clear_hooks(self) -> None:
        self.context(100000)
        self.assertEqual(self.native_hook("Stop").stdout, "")
        self.context(139999)
        self.assertEqual(self.native_hook("Stop").stdout, "")
        self.context(140000)
        self.assertEqual(json.loads(self.native_hook("Stop").stdout)["decision"], "block")
        self.assertEqual(self.save()[0], 0)
        output = json.loads(self.native_hook("SessionStart", source="clear").stdout)
        self.assertIn("Tests passing", output["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(len(self.current.events("captain").read_text().splitlines()), 4)

    def test_real_fast_path_keeps_captain_imports_lazy(self) -> None:
        self.context(100000)
        for kind, source, loads_checkpoint in (
            ("UserPromptSubmit", "", False),
            ("SessionStart", "startup", False),
            ("Stop", "", True),
            ("SessionStart", "clear", True),
            ("SessionEnd", "resume", False),
            ("SessionEnd", "clear", True),
        ):
            with (
                self.subTest(kind=kind, source=source),
                patch.dict(os.environ, {"PYTHONPROFILEIMPORTTIME": "1"}),
            ):
                result = self.native_hook(kind, source=source, reason=source)
                self.assertNotIn("captain_barbossa.cli", result.stderr)
                self.assertEqual(
                    "captain_barbossa.lifecycle.checkpoint" in result.stderr, loads_checkpoint
                )
                self.assertEqual(
                    "captain_barbossa.lifecycle.recovery" in result.stderr,
                    kind == "SessionStart" and source == "clear",
                )
                self.assertEqual(
                    "captain_barbossa.lifecycle.session_handoff" in result.stderr,
                    kind == "SessionEnd" and source != "resume",
                )

    def test_real_module_command_keeps_crew_stop_behavior(self) -> None:
        crew = Crew(
            "jack",
            {"name": "Jack", "agent": "jack", "provider": "claude", "incarnation_id": "first"},
            self.current,
        )
        self.current.meta["crew"]["jack"] = crew.record
        write_json(self.current.meta_path, self.current.meta)
        protocol.begin(crew, self.project, "original", ["src"], ["edit"])
        with patch.dict(os.environ, {"PYTHONPROFILEIMPORTTIME": "1"}):
            result = self.native_hook("Stop", "jack-first")
        self.assertEqual(
            json.loads(result.stdout),
            {
                "decision": "block",
                "reason": "Your assignment is unfinished; "
                "finish with `captain done Jack --report '...'`.",
            },
        )
        self.assertNotIn("captain_barbossa.cli", result.stderr)
        self.assertNotIn("captain_barbossa.lifecycle.captain_hook", result.stderr)
        self.assertNotIn("captain_barbossa.lifecycle.checkpoint", result.stderr)
        self.assertNotIn("captain_barbossa.lifecycle.recovery", result.stderr)
        self.assertEqual(len(crew.events.read_text().splitlines()), 1)
        self.assertFalse((self.directory / "checkpoint-context.json").exists())

    def test_command_replaces_one_private_checkpoint_with_code_stamps(self) -> None:
        self.hook("SessionStart", source="startup")
        self.assertEqual(self.save()[0], 0)
        path = self.directory / "checkpoint.json"
        first = read_json(path)
        self.assertEqual(first["text"], "State: Tests passing\nNext: Review diff\nOpen: \nKeep: ")
        self.assertEqual(first["generation"], "launch-one")
        self.assertEqual(first["native_session_id"], "native-one")
        self.assertEqual(datetime.fromisoformat(first["at"]).utcoffset(), timedelta(0))
        self.assertEqual((first["branch"], first["head"], first["files"]), ("", "", []))
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        inode = path.stat().st_ino
        result, _ = self.save("--state", "Reviewed", "--next", "Report", "--keep", "No commits")
        self.assertEqual(result, 0)
        self.assertNotEqual(path.stat().st_ino, inode)
        self.assertIn("Keep: No commits", read_json(path)["text"])
        self.assertEqual(list(self.directory.glob(".captain-*")), [])
        saved = checkpoint.load(self.directory)
        self.assertEqual(saved, read_json(path))
        self.assertNotEqual(saved["revision"], first["revision"])
        write_json(path, {**saved, "refines": first["revision"]})
        self.assertEqual(checkpoint.load(self.directory), saved)

    def test_expected_checkpoint_preserves_concurrent_saves(self) -> None:
        first = checkpoint.save(self.current, "First", "Review", expected=None)
        self.assertIsNotNone(first)
        self.assertIsNone(checkpoint.save(self.current, "Do not replace", "Review", expected=None))
        self.assertEqual(checkpoint.load(self.directory), first)
        newer = checkpoint.save(self.current, "Newer", "Test")
        paths = [self.directory / name for name in ("checkpoint.json", "checkpoint-context.json")]
        before = [path.read_bytes() for path in paths]
        self.assertIsNone(checkpoint.save(self.current, "Stale", "Review", expected=first))
        self.assertEqual([path.read_bytes() for path in paths], before)
        latest = checkpoint.save(self.current, "Latest", "Report", expected=newer)
        self.assertIsNotNone(latest)
        self.assertEqual(checkpoint.load(self.directory), latest)
        self.assertIn("State: Latest", latest["text"])

    def test_invalid_text_and_crew_leave_existing_checkpoint_unchanged(self) -> None:
        self.assertEqual(self.save()[0], 0)
        path = self.directory / "checkpoint.json"
        before = path.read_bytes()
        for value in (
            "",
            "  ",
            "a" * 1001,
            "new\nline",
            "tab\there",
            "escape\x1b",
            "zero\x00",
            "sk-" + "x" * 24,
            "ghp_" + "x" * 36,
            "AKIA" + "X" * 16,
            "-----BEGIN PRIVATE KEY-----",
            "password=example",
            "invisible\u200b",
        ):
            with self.subTest(value=value):
                code, output = self.save("--state", value, "--next", "Review")
                self.assertEqual(code, 1)
                self.assertNotIn("example", output)
                self.assertEqual(path.read_bytes(), before)
        self.assertEqual(self.save("--state", "Ready", "--next", " ")[0], 1)
        with patch.dict(os.environ, {"CAPTAIN_ROLE": "crew", "CAPTAIN_CREW": "Jack"}):
            self.assertEqual(self.save()[0], 1)
        self.assertEqual(path.read_bytes(), before)

    def test_ordinary_hyphenated_words_are_not_mistaken_for_secret_keys(self) -> None:
        result, _ = self.save(
            "--state", "Checked task-list and disk-usage", "--next", "Review risk-free changes"
        )
        self.assertEqual(result, 0)
        self.assertIn("task-list", checkpoint.load(self.directory)["text"])

    def test_load_is_quiet_for_missing_malformed_and_oversized_data(self) -> None:
        self.assertIsNone(checkpoint.load(self.directory))
        path = self.directory / "checkpoint.json"
        for value in ({}, [], {"text": 4}, {"text": "x" * 40000}):
            write_json(path, value)
            self.assertIsNone(checkpoint.load(self.directory))
        path.write_text("not json")
        self.assertIsNone(checkpoint.load(self.directory))

    def test_stop_uses_first_context_and_each_ask_as_its_baseline(self) -> None:
        self.context(120000)
        self.assertEqual(self.hook("Stop"), "")
        self.context(159999)
        self.assertEqual(self.hook("Stop"), "")
        self.context(160000)
        output = json.loads(self.hook("Stop"))
        self.assertEqual(output["decision"], "block")
        self.assertIn("checkpoint --state", output["reason"])
        self.assertTrue(output["reason"].endswith("then stop without repeating your answer."))
        self.assertEqual(self.hook("Stop"), "")
        self.context(199999)
        self.assertEqual(self.hook("Stop"), "")
        self.context(200000)
        self.assertEqual(json.loads(self.hook("Stop"))["decision"], "block")
        events = self.current.events("captain").read_text().splitlines()
        self.assertEqual(len(events), 6)
        self.assertTrue(all(json.loads(event)["hook_event_name"] == "Stop" for event in events))

    def test_save_resets_the_context_baseline(self) -> None:
        self.context(100000)
        self.hook("Stop")
        self.context(130000)
        self.assertEqual(self.save()[0], 0)
        self.context(140000)
        self.assertEqual(self.hook("Stop"), "")
        self.context(170000)
        self.assertEqual(json.loads(self.hook("Stop"))["decision"], "block")

    def test_save_without_usage_starts_a_new_baseline_at_the_next_readable_stop(self) -> None:
        self.context(100000)
        self.hook("Stop")
        self.transcript.write_text("")
        self.assertEqual(self.save()[0], 0)
        self.context(150000)
        self.assertEqual(self.hook("Stop"), "")
        self.context(190000)
        self.assertEqual(json.loads(self.hook("Stop"))["decision"], "block")

    def test_new_native_session_compaction_and_launch_reset_the_baseline(self) -> None:
        self.context(100000)
        self.hook("Stop")
        self.context(130000)
        self.hook("Stop")
        self.context(110000)
        self.hook("Stop")
        self.context(140000)
        self.assertEqual(self.hook("Stop"), "")
        self.context(150000)
        self.assertEqual(json.loads(self.hook("Stop"))["decision"], "block")
        self.context(200000, "native-two")
        self.assertEqual(self.hook("Stop", session_id="native-two"), "")
        self.context(240000, "native-two")
        self.assertEqual(
            json.loads(self.hook("Stop", session_id="native-two"))["decision"], "block"
        )
        write_json(self.directory / "captain.json", {"generation": "launch-two"})
        self.context(300000, "native-two")
        self.assertEqual(self.hook("Stop", session_id="native-two"), "")

    def test_recursive_stop_and_missing_usage_never_block(self) -> None:
        self.assertEqual(self.hook("Stop"), "")
        self.context(100000)
        self.hook("Stop")
        self.context(140000)
        self.assertEqual(self.hook("Stop", stop_hook_active=True), "")
        self.assertEqual(json.loads(self.hook("Stop"))["decision"], "block")
        self.transcript.write_text('{"type":"assistant","message":{"usage":null}}\n')
        self.assertEqual(self.hook("Stop"), "")

    def test_clear_compact_and_resume_reload_bounded_current_state_but_startup_is_silent(
        self,
    ) -> None:
        self.assertEqual(self.save()[0], 0)
        self.assertEqual(self.hook("SessionStart", source="startup"), "")
        for source in ("clear", "compact", "resume"):
            with self.subTest(source=source):
                output = json.loads(self.hook("SessionStart", source=source))
                specific = output["hookSpecificOutput"]
                self.assertEqual(specific["hookEventName"], "SessionStart")
                body = specific["additionalContext"]
                self.assertIn("Tests passing", body)
                self.assertLessEqual(len(body), 9000)
                self.assertNotIn("decision", output)
        self.assertEqual(len(self.current.events("captain").read_text().splitlines()), 4)

    def test_transcript_tail_does_not_reuse_old_context_outside_its_bound(self) -> None:
        self.context(100000)
        self.hook("Stop")
        self.context(140000)
        with self.transcript.open("a") as file:
            file.write("x" * (checkpoint.TAIL_BYTES + 100) + "\n")
        self.assertEqual(self.hook("Stop"), "")
        self.context(140000)
        self.assertEqual(json.loads(self.hook("Stop"))["decision"], "block")

    def test_failed_stdout_does_not_repeat_an_already_recorded_ask(self) -> None:
        self.context(100000)
        self.hook("Stop")
        self.context(140000)
        with patch("builtins.print", side_effect=BrokenPipeError):
            self.assertEqual(self.hook("Stop"), "")
        self.assertEqual(self.hook("Stop"), "")

    def test_failed_checkpoint_lock_never_blocks_and_preserves_the_event(self) -> None:
        (self.directory / "checkpoint.lock").mkdir()
        self.context(100000)
        self.assertEqual(self.hook("Stop"), "")
        self.context(140000)
        self.assertEqual(self.hook("Stop"), "")
        self.assertEqual(len(self.current.events("captain").read_text().splitlines()), 2)

    def test_failed_reload_prints_nothing_and_preserves_the_event(self) -> None:
        self.current.meta["project"] = str(self.root / "missing")
        write_json(self.directory / "session.json", self.current.meta)
        self.assertEqual(self.hook("SessionStart", source="compact"), "")
        self.assertEqual(len(self.current.events("captain").read_text().splitlines()), 1)

    def test_reload_uses_the_saved_project_after_captain_changes_directory(self) -> None:
        self.assertEqual(self.save()[0], 0)
        with patch.dict(os.environ), contextlib.chdir(self.root):
            os.environ.pop("CAPTAIN_PROJECT", None)
            output = json.loads(self.hook("SessionStart", source="compact"))
        self.assertIn("Tests passing", output["hookSpecificOutput"]["additionalContext"])

    def test_non_claude_captains_do_not_get_checkpoint_requests_or_reload(self) -> None:
        for provider in ("pi", "codex", "grok"):
            self.current.meta["captain_provider"] = provider
            write_json(self.directory / "session.json", self.current.meta)
            self.context(100000)
            self.hook("Stop")
            self.context(140000)
            self.assertNotIn("block", self.hook("Stop"))
            self.assertEqual(self.hook("SessionStart", source="compact"), "")
        self.assertFalse((self.directory / "checkpoint-context.json").exists())

    def test_git_stamps_include_staged_unstaged_and_untracked_names_with_a_cap(self) -> None:
        def git(*args: str) -> str:
            return subprocess.run(
                ["git", "-C", str(self.project), *args],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()

        git("init", "-b", "main")
        tracked = self.project / "tracked.txt"
        tracked.write_text("first\n")
        git("add", "tracked.txt")
        git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-m", "test")
        tracked.write_text("second\n")
        (self.project / "staged.txt").write_text("staged\n")
        git("add", "staged.txt")
        (self.project / "untracked.txt").write_text("new\n")
        self.assertEqual(self.save()[0], 0)
        saved = checkpoint.load(self.directory)
        self.assertIsNotNone(saved)
        self.assertEqual(saved["branch"], "main")
        self.assertEqual(saved["head"], git("rev-parse", "HEAD"))
        self.assertEqual(set(saved["files"]), {"tracked.txt", "staged.txt", "untracked.txt"})
        for index in range(80):
            (self.project / f"new-{index}.txt").touch()
        self.assertEqual(self.save()[0], 0)
        self.assertEqual(len(checkpoint.load(self.directory)["files"]), checkpoint.FILE_LIMIT)
