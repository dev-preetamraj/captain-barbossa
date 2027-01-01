"""Detached retention, exclusion and resume-versus-prune handoff."""

import contextlib
import io
import os
import sys
import threading
import time
from unittest.mock import patch

from captain_barbossa import cli
from captain_barbossa.checkout import captain_worktrees
from captain_barbossa.commands import launch
from captain_barbossa.foundation import runtime, sessions, store
from captain_barbossa.foundation.runtime import CaptainError
from captain_barbossa.lifecycle import retention
from tests.home_isolation import HERDR, SessionCase


class BackgroundPruneTests(SessionCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, HERDR))
        self.directory = store.state_storage(self.project) / "sessions" / ("a" * 32)
        self.directory.mkdir(parents=True)
        store.write_json(
            self.directory / "session.json",
            {
                "id": self.directory.name,
                "project": str(self.project),
                "workspace": "w1",
                "crew": {},
            },
        )
        old = time.time() - 30 * 86400
        os.utime(self.directory / "session.json", (old, old))
        self.enterContext(patch.object(retention, "live_agents", return_value=(set(), set())))

    def test_daily_incomplete_guardians_do_not_restart_seven_day_retention(self):
        started = int(time.time())
        os.utime(self.directory / "session.json", (started, started))
        outcome = {
            "state": "complete",
            "reason": "native-delete-succeeded",
            "guardian_coverage": {"state": "incomplete", "reason": "unreadable"},
        }

        def retry(current, *, automatic):
            self.assertTrue(automatic)
            for name in (
                "native-history/crew.json",
                "native-history/crew.retry",
                "lifetimes/crew.json",
                "events/crew.usage.json",
            ):
                path = current.directory / name
                path.parent.mkdir(parents=True, exist_ok=True)
                store.write_json(path, outcome)
                os.utime(path, (time.time(), time.time()))
            return [outcome]

        with (
            patch.object(retention.retirement, "retry_history", side_effect=retry),
            patch.object(retention, "unresolved", return_value=False),
            patch.object(retention.time, "time", return_value=started) as clock,
        ):
            for day in range(7):
                clock.return_value = started + day * 86400
                self.assertEqual(retention.prune_sessions(self.project), [])
                self.assertEqual(sessions.newest_mtime(self.directory), started)
            clock.return_value = started + 7 * 86400 + 1
            removed = retention.prune_sessions(self.project)
            self.assertEqual(
                removed,
                [self.directory],
                store.read_json(store.state_storage(self.project) / "prune.json"),
            )

    def test_real_native_activity_during_retry_prevents_pruning(self):
        def retry(current, *, automatic):
            path = current.directory / "native-history" / "pi-id" / "session.jsonl"
            path.parent.mkdir(parents=True)
            store.write_text(path, "turn\n")
            return []

        with patch.object(retention.retirement, "retry_history", side_effect=retry):
            self.assertEqual(retention.prune_sessions(self.project), [])
        self.assertTrue(self.directory.exists())

    def test_cleanup_change_after_evidence_baseline_prevents_pruning(self):
        def liveness():
            (self.directory / "lifetimes").mkdir()
            store.write_json(self.directory / "lifetimes" / "changed.json", {"state": "claimed"})
            return set(), set()

        with patch.object(retention, "live_agents", side_effect=liveness):
            self.assertEqual(retention.prune_sessions(self.project), [])
        self.assertTrue(self.directory.exists())

    def test_history_retry_includes_recent_and_current_sessions_without_pruning_them(self):
        os.utime(self.directory / "session.json", None)
        for current in (None, self.directory.name):
            with (
                self.subTest(current=current),
                patch.object(retention.retirement, "retry_history", return_value=[]) as retry,
                patch.object(retention, "unresolved") as unresolved,
            ):
                self.assertEqual(retention.prune_sessions(self.project, current=current), [])
                retry.assert_called_once()
                self.assertEqual(retry.call_args.args[0].directory, self.directory)
                unresolved.assert_not_called()
                self.assertTrue(self.directory.exists())

    def test_opening_existing_session_restores_private_directory_permissions(self):
        self.directory.chmod(0o755)
        sessions.session(self.project, None, self.directory.name)
        self.assertEqual(self.directory.stat().st_mode & 0o777, 0o700)

    def test_session_lock_rejects_foreign_owner_before_chmod_or_creating_files(self):
        before = set(self.directory.iterdir())
        with (
            patch.object(sessions.os, "getuid", return_value=os.getuid() + 1),
            patch.object(sessions.os, "fchmod") as chmod,
        ):
            with self.assertRaisesRegex(CaptainError, "belongs to another user"):
                with sessions.session_lock(self.directory):
                    self.fail("foreign-owned session was opened")
        chmod.assert_not_called()
        self.assertEqual(set(self.directory.iterdir()), before)

    def test_spawn_is_detached_and_pins_both_roots_without_passing_leases(self):
        with patch.object(retention.subprocess, "Popen") as spawn:
            retention.start_prune(self.project, "b" * 32)
        args, options = spawn.call_args
        self.assertEqual(args[0][:4], [sys.executable, "-P", "-m", retention.__name__])
        self.assertEqual(options["cwd"], self.project)
        self.assertTrue(options["close_fds"])
        self.assertTrue(options["start_new_session"])
        self.assertNotIn("pass_fds", options)
        for name in ("stdin", "stdout", "stderr"):
            self.assertEqual(options[name], retention.subprocess.DEVNULL)
        self.assertEqual(options["env"]["CAPTAIN_STATE_ROOT"], str(store.state_root()))
        self.assertEqual(options["env"]["CAPTAIN_TEMP_ROOT"], str(store.temp_root()))
        spawn.return_value.wait.assert_not_called()

    def test_stuck_worker_does_not_block_launch_exec_or_concurrent_prune(self):
        entered, release = threading.Event(), threading.Event()
        errors, threads = [], []

        def retry(current, **kwargs):
            entered.set()
            if not release.wait(10):
                raise AssertionError("worker was not released")
            return []

        def worker():
            try:
                retention.prune_sessions(self.project)
            except Exception as exc:
                errors.append(exc)

        def spawn(*args, **kwargs):
            thread = threading.Thread(target=worker)
            threads.append(thread)
            thread.start()
            self.assertTrue(entered.wait(5))

        def execute(*args):
            self.assertTrue(entered.is_set())
            self.assertFalse(release.is_set())
            with self.assertRaisesRegex(CaptainError, "cleanup already in progress"):
                retention.prune_sessions(self.project)

        try:
            with (
                patch.object(retention.retirement, "retry_history", side_effect=retry),
                patch.object(retention.subprocess, "Popen", side_effect=spawn),
                patch.object(runtime, "herdr"),
                patch.object(launch, "check_for_update"),
                patch.object(launch, "close_panes_on_exit"),
                patch.object(launch, "prepare_launch", return_value=(["/bin/claude"], {})),
                patch.object(launch, "executable", return_value="/bin/claude"),
                patch.object(sys.stdin, "isatty", return_value=True),
                patch.object(os, "execvpe", side_effect=execute) as exec_,
                contextlib.redirect_stdout(io.StringIO()),
            ):
                launch.launch(
                    cli.parser().parse_args(["--agent", "claude"]), self.pane, self.project
                )
                exec_.assert_called_once()
        finally:
            release.set()
            for thread in threads:
                thread.join(5)
                self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])

    def test_manual_prune_reports_an_existing_worker(self):
        with (
            store.lock(store.state_storage(self.project) / "prune.lock"),
            patch.object(cli, "current_pane", return_value=self.pane),
            patch.object(cli, "active_project", return_value=self.project),
            contextlib.redirect_stderr(io.StringIO()) as error,
        ):
            self.assertEqual(cli.main(["memory", "prune"]), 1)
        self.assertIn("cleanup already in progress", error.getvalue())
        self.assertTrue(self.directory.exists())

    def test_resume_during_retry_keeps_session_and_does_not_wait_for_cleanup(self):
        def retry(current, **kwargs):
            sessions.session(self.project, None, self.directory.name)
            return []

        with patch.object(retention.retirement, "retry_history", side_effect=retry):
            self.assertEqual(retention.prune_sessions(self.project), [])
        self.assertTrue((self.directory / "active.json").exists())

    def test_prune_wins_before_resume_without_recreating_a_session(self):
        real_lock = sessions.session_lock

        @contextlib.contextmanager
        def prune_first(directory):
            self.assertEqual(retention.prune_sessions(self.project), [directory])
            with real_lock(directory):
                yield

        with patch.object(sessions, "session_lock", side_effect=prune_first):
            with self.assertRaisesRegex(CaptainError, "pruned"):
                sessions.session(self.project, None, self.directory.name)
        self.assertFalse(self.directory.exists())

    def test_resume_after_rename_fails_while_delete_is_stuck_and_locks_are_free(self):
        def delete(project, retired):
            with store.lock(retired / "session.lock", timeout=0):
                pass
            with self.assertRaisesRegex(CaptainError, "does not exist"):
                sessions.session(self.project, None, self.directory.name)
            self.assertEqual(list(sessions.session_directories(self.project)), [])
            self.assertEqual(sessions.all_sessions(self.project), [])
            return False

        with patch.object(retention, "_delete_retired", side_effect=delete):
            self.assertEqual(retention.prune_sessions(self.project), [])
        retired = self.directory.with_name(f".pruned-{self.directory.name}")
        self.assertTrue(retired.exists())
        retention.prune_sessions(self.project)
        self.assertFalse(retired.exists())

    def test_registry_change_during_liveness_check_keeps_session(self):
        registry = captain_worktrees.directory(self.project)
        registry.mkdir()
        with store.lock(registry / "registry.lock"):
            pass

        def liveness():
            store.write_json(registry / "changed.json", {"changed": True})
            return set(), set()

        with patch.object(retention, "live_agents", side_effect=liveness):
            self.assertEqual(retention.prune_sessions(self.project), [])
        self.assertTrue(self.directory.exists())

    def test_retry_and_liveness_run_without_registry_or_session_locks(self):
        registry = captain_worktrees.directory(self.project)
        registry.mkdir()
        with store.lock(registry / "registry.lock"):
            pass

        def unlocked(*args, **kwargs):
            with (
                store.lock(registry / "registry.lock", timeout=0),
                store.lock(self.directory / "session.lock", timeout=0),
            ):
                pass
            return []

        with (
            patch.object(retention.retirement, "retry_history", side_effect=unlocked),
            patch.object(retention, "live_agents", side_effect=lambda: (unlocked(), set())),
        ):
            self.assertEqual(retention.prune_sessions(self.project), [self.directory])

    def test_many_history_retries_use_one_summary_and_preserve_prior_errors(self):
        retention.log(self.project, "spawn-failed", error="earlier failure")
        outcomes = [{"state": "complete", "reason": "removed"} for _ in range(70)] + [
            {"state": "partial", "reason": "retry me"} for _ in range(6)
        ]
        outcomes[0]["guardian_coverage"] = {"state": "incomplete", "reason": "inventory failed"}
        with (
            patch.object(retention.retirement, "retry_history", return_value=outcomes),
            patch.object(retention, "unresolved", return_value=True),
        ):
            retention.prune_sessions(self.project)
        rows = store.read_json(store.state_storage(self.project) / "prune.json")
        self.assertEqual(
            [row["event"] for row in rows],
            ["spawn-failed", "started", "history-retry", "completed"],
        )
        summary = rows[2]["detail"]
        self.assertIn("'total': 76", summary)
        self.assertIn("'states': {'complete': 70, 'partial': 6}", summary)
        self.assertIn("'reasons': {'removed': 70, 'retry me': 6}", summary)
        self.assertIn("('incomplete', 'inventory failed'): 1", summary)
        self.assertIn(self.directory.name, summary)

    def test_partial_retry_and_spawn_errors_are_logged_and_log_is_bounded(self):
        with (
            patch.object(
                retention.retirement,
                "retry_history",
                return_value=[{"state": "partial", "reason": "retry me"}],
            ),
            patch.object(retention, "unresolved", return_value=True),
        ):
            retention.prune_sessions(self.project)
        path = store.state_storage(self.project) / "prune.json"
        rows = store.read_json(path)
        self.assertTrue(any("retry me" in row["detail"] for row in rows))
        with patch.object(retention.subprocess, "Popen", side_effect=OSError("no process")):
            retention.start_prune(self.project, "b" * 32)
        self.assertEqual(store.read_json(path)[-1]["event"], "spawn-failed")
        for _ in range(40):
            retention.log(self.project, "test", reason="x" * 10000)
        self.assertEqual(len(store.read_json(path)), 32)
        self.assertLess(path.stat().st_size, 65536)
