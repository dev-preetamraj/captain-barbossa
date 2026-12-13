"""Generated panel notes are bounded, disposable and never wait for a model."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from captain_barbossa import cli
from captain_barbossa.foundation.sessions import Session
from captain_barbossa.foundation.store import lock, read_json, write_json
from captain_barbossa.workspace import panel_data, panel_notes


def batch(prefix="A"):
    return [
        {
            "kind": "concept" if i < 9 else "tip",
            "topic": "Testing",
            "title": f"{prefix} Test boundary {i}",
            "body": (
                f"{prefix} Check case {i} before shipping."
                if i < 9
                else f"{prefix} Ask Captain to verify task {i} with tests."
            ),
        }
        for i in range(12)
    ]


class PanelNotePoolTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.session = Session(self.root / "session", {"project": str(self.root)})
        self.session.directory.mkdir()
        write_json(self.session.directory / "session.json", self.session.meta)
        write_json(self.session.directory / "captain.json", {"provider": "codex"})
        self.directory = self.root / "state" / "panel-notes"
        self.directory.mkdir(parents=True)
        for name, value in (
            ("state_storage", self.root / "state"),
            ("config.flag", True),
            ("executable", "codex"),
            ("resolve_model", "cheap-model"),
        ):
            mocker = patch(f"captain_barbossa.workspace.panel_notes.{name}", return_value=value)
            mocker.start()
            self.addCleanup(mocker.stop)
        spawn = patch.object(panel_notes.subprocess, "Popen")
        self.spawn = spawn.start()
        self.addCleanup(spawn.stop)

    def save(self, notes, recent=()):
        write_json(
            self.directory / "pool.json",
            {
                "version": 1,
                "pending": notes,
                "recent": list(recent),
                "retry_at": 0,
            },
        )

    def refill(self, notes):
        with (
            patch.object(
                panel_notes,
                "capture",
                return_value=SimpleNamespace(returncode=0, stdout="result", stderr=""),
            ) as capture,
            patch.object(
                panel_notes, "headless_report", return_value=(json.dumps(notes), "12 tokens")
            ),
        ):
            panel_notes.refill(self.root, self.session.directory)
        return capture

    def test_strict_schema_style_lengths_ratio_and_duplicates(self):
        self.assertEqual(panel_notes.validate(batch()), batch())
        for field, value in (
            ("title", "x" * 40),
            ("body", "x" * 160),
            ("topic", "x" * 40),
            ("body", "Use — a dash"),
            ("body", "<script>"),
            ("body", "a\nb"),
            ("body", "https://example.com"),
            ("body", " padded"),
            ("kind", "other"),
            ("body", 1),
        ):
            notes = batch()
            notes[0][field] = value
            with self.subTest(field=field, value=value):
                accepted = panel_notes.validate(notes)
                self.assertNotIn(notes[0], accepted)
                self.assertEqual(accepted[:8], notes[1:9])
                with self.assertRaises(ValueError):
                    panel_notes.validate(notes, batch=False)
        self.assertEqual(panel_notes.validate(batch()[:-1]), batch()[:-1])
        for notes in (batch() + batch(), [{}] * 12):
            with self.assertRaises(ValueError):
                panel_notes.validate(notes)
        notes = batch()
        notes[0]["kind"] = "tip"
        self.assertEqual(panel_notes.validate(notes), notes[1:11])
        notes = batch()
        notes[1]["title"] = notes[0]["title"].upper() + "!"
        self.assertNotIn(notes[1], panel_notes.validate(notes))
        with self.assertRaises(ValueError):
            panel_notes.validate(batch(), batch())

    def test_empty_returns_fallback_and_launches_once_during_backoff(self):
        self.assertEqual(panel_notes.take(self.session), {"source": "fallback", "note": None})
        panel_notes.take(self.session)
        self.spawn.assert_called_once()
        self.assertTrue(self.spawn.call_args.kwargs["start_new_session"])

    def test_consumes_pool_and_remembers_recent_without_refilling_full_pool(self):
        self.save(batch())
        result = panel_notes.take(self.session)
        self.assertEqual(result, {"source": "generated", "note": batch()[0]})
        saved = read_json(self.directory / "pool.json")
        self.assertEqual(saved["pending"], batch()[1:])
        self.assertEqual(saved["recent"], batch()[:1])
        self.spawn.assert_not_called()

    def test_busy_reader_and_disabled_feature_use_fallback(self):
        self.save(batch())
        with lock(self.directory / "pool.lock"):
            self.assertEqual(panel_notes.take(self.session)["source"], "fallback")
        with patch.object(panel_notes.config, "flag", return_value=False):
            self.assertEqual(panel_notes.take(self.session)["source"], "fallback")
        self.spawn.assert_not_called()
        self.assertEqual(read_json(self.directory / "pool.json")["pending"], batch())

    def test_refill_uses_headless_read_only_cheap_turn_and_records_cost(self):
        capture = self.refill(batch())
        saved = read_json(self.directory / "pool.json")
        self.assertEqual(saved["pending"], batch())
        self.assertEqual(saved["last_refill"]["model"], "cheap-model")
        argv = capture.call_args.args[1]
        self.assertIn("read-only", argv)
        self.assertIn("cheap-model", argv)
        self.assertEqual(capture.call_args.kwargs["timeout"], 120)
        self.assertNotEqual(capture.call_args.args[0], self.root)

    def test_single_flight_and_full_pool_skip_turn(self):
        with lock(self.directory / "refill.lock"):
            self.refill(batch()).assert_not_called()
        self.save(batch())
        self.refill(batch("B")).assert_not_called()

    def test_invalid_output_and_unsupported_provider_keep_fallback(self):
        self.refill([{}])
        self.assertFalse((self.directory / "pool.json").exists())
        write_json(self.session.directory / "captain.json", {"provider": "unknown"})
        self.refill(batch()).assert_not_called()
        self.assertEqual(panel_notes.take(self.session)["source"], "fallback")

    def test_recent_dedup_and_corrupt_cache_recovery(self):
        self.save([], batch())
        self.refill(batch())
        self.assertEqual(read_json(self.directory / "pool.json")["pending"], [])
        (self.directory / "pool.json").write_text("not JSON")
        self.assertEqual(panel_notes.take(self.session)["source"], "fallback")
        self.refill(batch("B"))
        self.assertEqual(len(read_json(self.directory / "pool.json")["pending"]), 12)

    def test_failed_turn_has_bounded_diagnostics_and_success_clears_output(self):
        result = SimpleNamespace(returncode=1, stdout="x" * 3000, stderr="offline " * 1000)
        with patch.object(panel_notes, "capture", return_value=result):
            panel_notes.refill(self.root, self.session.directory)
        diagnostic = read_json(self.directory / "last-attempt.json")
        self.assertEqual(diagnostic["status"], "failed")
        self.assertEqual(diagnostic["phase"], "model")
        self.assertEqual(diagnostic["exit_code"], 1)
        self.assertEqual(diagnostic["model"], "cheap-model")
        self.assertEqual(len(diagnostic["stdout_tail"]), 1200)
        self.assertEqual(len(diagnostic["stderr_tail"]), 1200)
        self.assertFalse((self.directory / "pool.json").exists())
        self.refill(batch())
        diagnostic = read_json(self.directory / "last-attempt.json")
        self.assertEqual(diagnostic["status"], "complete")
        self.assertEqual(diagnostic["count"], 12)
        self.assertNotIn("stdout_tail", diagnostic)
        self.assertNotIn("stderr_tail", diagnostic)

    def test_validation_failure_and_busy_worker_diagnostics(self):
        self.refill([{}])
        diagnostic = read_json(self.directory / "last-attempt.json")
        self.assertEqual(diagnostic["status"], "failed")
        self.assertEqual(diagnostic["phase"], "validation")
        self.assertEqual(diagnostic["reason"], "No valid engineering notes")
        with lock(self.directory / "refill.lock"):
            self.refill(batch()).assert_not_called()
        self.assertEqual(read_json(self.directory / "last-attempt.json"), diagnostic)

    def test_partial_batch_keeps_valid_concepts_and_bounds_captain_tips(self):
        notes = batch()
        notes[0]["kind"] = "tip"
        notes[0]["topic"] = "Rate limiting"
        notes[1]["body"] = "x" * 160
        notes[2] = {"kind": "concept"}
        self.refill(notes)
        saved = read_json(self.directory / "pool.json")
        self.assertEqual(saved["pending"], notes[3:11])
        diagnostic = read_json(self.directory / "last-attempt.json")
        self.assertEqual(diagnostic["status"], "complete")
        self.assertEqual(diagnostic["count"], 8)
        self.assertEqual(diagnostic["rejected_count"], 4)
        self.assertEqual(panel_notes.take(self.session)["source"], "generated")

    def test_duplicate_keys_discard_only_the_affected_entry(self):
        text = json.dumps(batch())
        text = text.replace('"topic": "Testing"', '"topic": "Testing", "topic": "Other"', 1)
        raw = json.loads(text, object_pairs_hook=panel_notes._object)
        self.assertIsNone(raw[0])
        self.assertEqual(panel_notes.validate(raw), batch()[1:11])

    def test_bare_or_single_fenced_array_only(self):
        text = json.dumps(batch(), indent=2)
        for wrapped in (text, f"```json\n{text}\n```", f"```\n{text}\n```"):
            with self.subTest(wrapped=wrapped[:10]):
                self.assertEqual(panel_notes.parse_notes(" \n" + wrapped + "\n "), batch())
        for invalid in (
            "Here are your notes:\n" + text,
            text + "\nExtra advice",
            f"```json\n{text}\n```\nTrailing text",
            f"Before\n```json\n{text}\n```",
            f"```json\n{text}\n```\n```json\n{text}\n```",
            f"```python\n{text}\n```",
            f"```json\n{text}",
            f"```json {text}```",
            "```json\n{}\n```",
            "null",
            text + text,
        ):
            with self.subTest(invalid=invalid[:30]), self.assertRaises(ValueError):
                panel_notes.parse_notes(invalid)

    def test_claude_fenced_success_publishes_real_output_shape(self):
        notes = batch()
        notes[8] = {
            "kind": "concept",
            "topic": "Feature flags",
            "title": "Ship behind a flag",
            "body": "Put risky changes behind a feature flag so you can roll back by flipping "
            "a switch instead of reverting a deploy.",
        }
        notes[9] = {
            "kind": "tip",
            "topic": "Crew recruiting",
            "title": "Recruit crew for tasks",
            "body": "Use Captain to recruit crew members for parallel work instead of doing "
            "every task yourself in one long session.",
        }
        stdout = json.dumps(
            {
                "type": "result",
                "subtype": "success",
                "is_error": False,
                "result": "```json\n" + json.dumps(notes, indent=2) + "\n```",
                "duration_ms": 21978,
            }
        )
        write_json(self.session.directory / "captain.json", {"provider": "claude"})
        with patch.object(
            panel_notes,
            "capture",
            return_value=SimpleNamespace(returncode=0, stdout=stdout, stderr=""),
        ):
            panel_notes.refill(self.root, self.session.directory)
        self.assertEqual(read_json(self.directory / "pool.json")["pending"], notes)
        diagnostic = read_json(self.directory / "last-attempt.json")
        self.assertEqual(diagnostic["status"], "complete")
        self.assertEqual(diagnostic["count"], 12)
        self.assertEqual(panel_notes.take(self.session)["source"], "generated")

    def test_note_contract_is_additive_and_requires_session(self):
        args = cli.parser().parse_args(["--session", "a" * 32, "panel-data", "note"])
        output = io.StringIO()
        with (
            patch.object(panel_data, "read_session", return_value=self.session),
            redirect_stdout(output),
        ):
            self.assertEqual(panel_data.run(args, self.root), 0)
        envelope = json.loads(output.getvalue())
        self.assertEqual(envelope["schema_version"], 1)
        self.assertEqual(envelope["kind"], "note")
        self.assertEqual(envelope["data"], {"source": "fallback", "note": None})
        args.session = None
        with redirect_stdout(io.StringIO()):
            self.assertEqual(panel_data.run(args, self.root), 1)
