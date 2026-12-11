import contextlib
import io
import json
import os
import time
from pathlib import Path
from unittest.mock import patch

from captain_barbossa import cli
from captain_barbossa.checkout import captain_worktrees
from captain_barbossa.commands import launch
from captain_barbossa.foundation import sessions
from captain_barbossa.foundation.runtime import CaptainError
from captain_barbossa.lifecycle import captain_removal, retention
from tests.home_isolation import GitProjectCase


class UnreadableCheckoutRecordsTests(GitProjectCase):
    def setUp(self):
        super().setUp()
        self.enterContext(contextlib.chdir(self.project))
        self.record = captain_worktrees.create(self.project, "feature")
        self.bad = captain_worktrees.record_path(self.project, "f" * 32)
        self.bad.write_text(json.dumps({"failure_reason": "x" * (4 * 1024 * 1024)}))
        self.args = cli.parser().parse_args([])

    def test_main_checkout_launch_skips_unreadable_record_with_warning(self):
        with (
            contextlib.redirect_stderr(io.StringIO()) as warning,
            patch.object(launch, "_launch") as native,
        ):
            launch.launch(self.args, None, self.project)
        native.assert_called_once()
        self.assertIn(f"captain: skipped unreadable {self.bad}:", warning.getvalue())

    def test_main_checkout_launch_skips_corrupt_removal_ignored_with_warning(self):
        self.bad.write_text(
            json.dumps(
                dict(
                    self.record,
                    id=self.bad.stem,
                    path=str(self.base / "other"),
                    branch="other",
                    removal_ignored=[{}],
                )
            )
        )
        with (
            contextlib.redirect_stderr(io.StringIO()) as warning,
            patch.object(launch, "_launch") as native,
        ):
            launch.launch(self.args, None, self.project)
        native.assert_called_once()
        self.assertIn(f"captain: skipped unreadable {self.bad}:", warning.getvalue())
        self.assertIn("invalid removal_ignored", warning.getvalue())

    def test_main_checkout_launch_plan_skips_unreadable_record_with_warning(self):
        plan_args = cli.parser().parse_args(["launch-plan", "--agent", "pi", "--model", "sonnet"])
        with (
            contextlib.redirect_stderr(io.StringIO()) as warning,
            patch.object(launch, "executable", return_value="/bin/pi"),
            patch.object(launch, "prepare_launch", return_value=(["/bin/pi"], {})) as prepared,
        ):
            plan = launch.launch_plan(plan_args, self.project)
        prepared.assert_called_once()
        self.assertEqual(plan["cwd"], str(self.project))
        self.assertIn(f"captain: skipped unreadable {self.bad}:", warning.getvalue())

    def test_linked_checkout_launch_and_plan_refuse_unreadable_record(self):
        plan_args = cli.parser().parse_args(["launch-plan", "--agent", "pi", "--model", "sonnet"])
        with (
            contextlib.chdir(self.record["path"]),
            patch.object(launch, "_launch") as native,
            patch.object(launch, "executable", return_value="/bin/pi"),
            patch.object(launch, "prepare_launch") as prepared,
        ):
            for action in (
                lambda: launch.launch(self.args, None, self.project),
                lambda: launch.launch_plan(plan_args, self.project),
            ):
                with self.subTest(action=action), self.assertRaises(CaptainError) as error:
                    action()
                self.assertIn("Cannot verify this checkout is not reserved:", str(error.exception))
                self.assertIn(str(self.bad), str(error.exception))
        native.assert_not_called()
        prepared.assert_not_called()

    def test_resume_pending_session_skips_unreadable_record_with_warning(self):
        args = cli.parser().parse_args(["--resume", self.record["creator_session"]])
        with contextlib.redirect_stderr(io.StringIO()) as warning:
            self.assertEqual(cli.resume_target(args), self.project)
        self.assertEqual(args.session, self.record["creator_session"])
        self.assertEqual(Path.cwd(), Path(self.record["path"]))
        self.assertIn(str(self.bad), warning.getvalue())

    def test_missing_resume_target_names_unreadable_records(self):
        args = cli.parser().parse_args(["--resume", "missing"])
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(CaptainError) as error:
            cli.resume_target(args)
        self.assertIn(str(self.bad), str(error.exception))
        self.assertEqual(Path.cwd(), self.project)

    def test_pruning_keeps_sessions_when_checkout_record_is_unreadable(self):
        current = sessions.session(self.project, None, create=True)
        stamp = time.time() - 30 * 86400
        for path in (*current.directory.rglob("*"), current.directory):
            os.utime(path, (stamp, stamp))
        with patch.object(retention, "live_agents", return_value=(set(), set())):
            self.assertEqual(retention.prune_sessions(self.project), [])
        self.assertTrue(current.directory.exists())

    def test_remove_exact_id_ignores_unreadable_record(self):
        with patch.object(captain_removal.lifetime, "cwd_holders", return_value=[]):
            result = captain_removal.remove(self.project, self.record["id"])
        self.assertEqual(result["phase"], "removed")
        self.assertTrue(self.bad.exists())

    def test_remove_branch_refuses_unreadable_record(self):
        with self.assertRaises(CaptainError) as error:
            captain_removal.remove(self.project, "feature")
        self.assertIn(str(self.bad), str(error.exception))
        self.assertTrue(Path(self.record["path"]).exists())

    def test_create_default_destination_skips_unreadable_record_with_warning(self):
        with contextlib.redirect_stderr(io.StringIO()) as warning:
            record = captain_worktrees.create(self.project, "another")
        self.assertEqual(record["phase"], "created")
        self.assertIn(str(self.bad), warning.getvalue())

    def test_create_explicit_destination_refuses_unreadable_record(self):
        destination = self.base / "explicit"
        with self.assertRaises(CaptainError) as error:
            captain_worktrees.create(self.project, "another", location=destination)
        self.assertIn(str(self.bad), str(error.exception))
        self.assertFalse(destination.exists())
        self.assertNotIn("another", self.git("branch", "--list"))

    def test_list_reports_unreadable_records_beside_readable_records(self):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(cli.main(["worktree", "list"]), 0)
        result = json.loads(output.getvalue())
        self.assertEqual([row["id"] for row in result["captain"]], [self.record["id"]])
        self.assertEqual(result["unreadable"][0]["path"], str(self.bad))
        self.assertTrue(result["unreadable"][0]["reason"])

    def test_inventory_reports_invalid_json_and_nonregular_records(self):
        for content in ("{", "[]"):
            self.bad.write_text(content)
            records, unreadable = captain_worktrees.inventory(self.project)
            self.assertEqual([row["id"] for row in records], [self.record["id"]])
            self.assertEqual([path for path, _ in unreadable], [self.bad])
        self.bad.unlink()
        self.bad.mkdir()
        records, unreadable = captain_worktrees.inventory(self.project)
        self.assertEqual([row["id"] for row in records], [self.record["id"]])
        self.assertEqual([path for path, _ in unreadable], [self.bad])
