"""Captain checkout removal preserves uncertain users, dirty content and branch history."""

import contextlib
import subprocess
from pathlib import Path
from unittest.mock import patch

from captain_barbossa import cli
from captain_barbossa.checkout import captain_worktrees
from captain_barbossa.foundation import sessions, store
from captain_barbossa.foundation.runtime import CaptainError
from captain_barbossa.lifecycle import captain_removal, recovery
from captain_barbossa.workspace import worktree_resume
from tests.home_isolation import GitProjectCase


class CaptainWorktreeRemovalTests(GitProjectCase):
    def setUp(self):
        super().setUp()
        self.enterContext(contextlib.chdir(self.project))
        self.record = captain_worktrees.create(self.project, "feature")
        self.root = Path(self.record["path"])
        with contextlib.chdir(self.root):
            current = sessions.session(
                self.project, None, self.record["creator_session"], create=True
            )
        with sessions.crew_meta(current.directory) as meta:
            meta.update(
                captain_checkout=self.record["id"],
                captain_checkout_generation=self.record["generation"],
            )
        self.current = sessions.read_session(self.project, current.meta["id"])
        self.record = captain_worktrees.update(
            self.project,
            self.record["id"],
            self.record["generation"],
            phase="launched",
            captain_generation="native",
            entered=True,
        )
        store.write_json(self.current.directory / "captain.json", {"generation": "native"})
        self.holders = self.enterContext(
            patch.object(captain_removal.lifetime, "cwd_holders", return_value=[])
        )

    def remove(self, **kwargs):
        if kwargs.get("current"):
            with contextlib.chdir(self.root):
                return captain_removal.remove(self.project, "feature", **kwargs)
        return captain_removal.remove(self.project, "feature", **kwargs)

    def saved(self):
        return captain_worktrees.read(self.project, self.record["id"])

    def test_new_filter_is_refused_before_execution(self):
        marker = self.base / "filter-ran"
        (self.root / ".gitattributes").write_text("valuable filter=hide\n")
        (self.root / "valuable").write_text("base")
        self.git("-C", str(self.root), "add", ".")
        self.git(
            "-C",
            str(self.root),
            "-c",
            "user.name=Test",
            "-c",
            "user.email=t@test",
            "commit",
            "-m",
            "tracked filter",
        )
        self.git("config", "extensions.worktreeConfig", "true")
        for scope in ("--local", "--worktree"):
            with self.subTest(scope=scope):
                self.git(
                    "-C",
                    str(self.root),
                    "config",
                    scope,
                    "filter.hide.clean",
                    f"touch {marker}; printf base",
                )
                # Equal size forces Git past its stat-only dirty shortcut into the filter.
                (self.root / "valuable").write_text("lost")
                with self.assertRaisesRegex(CaptainError, "filter"):
                    self.remove()
                self.assertFalse(marker.exists())
                self.assertEqual((self.root / "valuable").read_text(), "lost")
                self.git("-C", str(self.root), "config", scope, "--remove-section", "filter.hide")

    def test_detached_unprotected_commit_is_retained(self):
        self.git("-C", str(self.root), "switch", "--detach")
        self.git(
            "-C",
            str(self.root),
            "-c",
            "user.name=Test",
            "-c",
            "user.email=t@test",
            "commit",
            "--allow-empty",
            "-m",
            "valuable detached commit",
        )
        with self.assertRaisesRegex(CaptainError, "branch"):
            self.remove()
        self.assertTrue(self.root.exists())
        self.git("-C", str(self.root), "branch", "saved-detached")
        self.assertEqual(self.remove()["phase"], "removed")

    def test_created_checkout_without_session_metadata_can_be_removed(self):
        record = captain_worktrees.create(self.project, "never-entered")
        result = captain_removal.remove(self.project, record["id"])
        self.assertEqual(result["phase"], "removed")
        self.assertFalse(Path(record["path"]).exists())

    def test_metadata_less_reservation_retry_keeps_lease_and_unknown_sessions_fail_closed(self):
        record = captain_worktrees.create(self.project, "never-entered")
        directory = sessions.session_directory(self.project, record["creator_session"], create=True)
        with captain_worktrees.directory_lease(directory):
            with self.assertRaisesRegex(CaptainError, "still running"):
                captain_removal.remove(self.project, record["id"])
        self.holders.return_value = [123]
        with self.assertRaisesRegex(CaptainError, "Processes"):
            captain_removal.remove(self.project, record["id"])
        self.holders.return_value = []
        unknown = sessions.session_directory(self.project, "a" * 32, create=True)
        with self.assertRaisesRegex(CaptainError, "Cannot read memory"):
            captain_removal.remove(self.project, record["id"])
        unknown.rmdir()
        self.assertEqual(captain_removal.remove(self.project, record["id"])["phase"], "removed")

    def test_inactive_clean_checkout_is_removed_without_deleting_branch(self):
        result = self.remove()
        self.assertEqual(result["phase"], "removed")
        self.assertFalse(self.root.exists())
        self.assertEqual(self.git("rev-parse", "feature"), self.record["base_oid"])
        self.assertEqual(self.remove()["phase"], "removed")
        summary = recovery.checkout_summary(self.current, self.project)
        self.assertEqual(summary["state"], "removed")
        self.assertIn("workspace retained", summary["removal_state"])

    def test_unregistered_and_main_checkout_are_never_candidates(self):
        for name in ("main", str(self.project), "unknown"):
            with self.subTest(name=name), self.assertRaises(CaptainError):
                captain_removal.remove(self.project, name)
        self.assertTrue(self.project.exists())

    def test_dirty_untracked_staged_and_unstaged_content_is_kept(self):
        file = self.root / "valuable"
        file.write_text("untracked")
        for stage in (False, True):
            if stage:
                subprocess.run(["git", "-C", str(self.root), "add", "valuable"], check=True)
                file.write_text("unstaged")
            with self.assertRaisesRegex(CaptainError, "staged, unstaged or untracked"):
                self.remove()
            self.assertTrue(file.exists())
            self.assertEqual(self.saved()["removal_state"], "blocked")

    def test_ignored_content_is_listed_and_requires_confirmation(self):
        exclude = Path(self.record["binding"]["gitdir"]).parent.parent / "info" / "exclude"
        with exclude.open("a") as stream:
            stream.write("\nignored-secret\n")
        (self.root / "ignored-secret").write_text("secret")
        with self.assertRaisesRegex(CaptainError, "ignored-secret"):
            self.remove()
        self.assertEqual(self.saved()["removal_ignored"], ["ignored-secret"])
        self.assertEqual(self.saved()["removal_ignored_omitted"], 0)
        result = self.remove(confirm_ignored=True)
        self.assertEqual(result["phase"], "removed")
        self.assertEqual(result["removal_ignored"], ["ignored-secret"])
        self.assertEqual(result["removal_ignored_omitted"], 0)

    def test_git_lock_identity_change_and_unknown_cwd_liveness_retain(self):
        self.git("worktree", "lock", str(self.root))
        with self.assertRaisesRegex(CaptainError, "locked"):
            self.remove()
        self.git("worktree", "unlock", str(self.root))
        self.holders.side_effect = CaptainError("unknown sweep")
        with self.assertRaisesRegex(CaptainError, "unknown sweep"):
            self.remove()
        self.holders.side_effect = None
        self.holders.return_value = [123]
        with self.assertRaisesRegex(CaptainError, "Processes"):
            self.remove()
        self.root.rename(self.base / "moved")
        self.root.mkdir()
        with self.assertRaises(CaptainError):
            self.remove()
        self.assertTrue((self.base / "moved").exists())

    def test_live_lease_and_unknown_managed_writer_block_removal(self):
        with captain_worktrees.directory_lease(self.current.directory):
            with self.assertRaisesRegex(CaptainError, "still running"):
                self.remove()
        (self.current.directory / "lifetimes").mkdir()
        (self.current.directory / "lifetimes" / ("a" * 32 + ".json")).write_text("{}")
        with self.assertRaises(CaptainError):
            self.remove()
        self.assertTrue(self.root.exists())

    def test_retained_server_and_live_or_unknown_captain_block_removal(self):
        with patch.object(captain_removal.crew_server, "record", return_value={"deleted": False}):
            with self.assertRaisesRegex(CaptainError, "server"):
                self.remove()
        store.write_json(self.current.directory / "captain.json", {"terminal_id": "live"})
        for response in ({"agents": [{"terminal_id": "live"}]}, {"agents": None}):
            with patch.object(captain_removal.runtime, "herdr", return_value=response):
                with self.assertRaises(CaptainError):
                    self.remove()
        self.assertTrue(self.root.exists())

    def test_dismissed_crew_missing_receipt_still_blocks_removal(self):
        from types import SimpleNamespace

        crew = SimpleNamespace(
            is_background=False, is_dismissed=True, record={"lifetime_id": "a" * 32}
        )
        with patch.object(captain_removal.Crew, "members", return_value=[crew]):
            with self.assertRaises(CaptainError):
                self.remove()
        self.assertTrue(self.root.exists())

    def test_live_background_owner_blocks_even_dismissed_crew(self):
        from types import SimpleNamespace

        crew = SimpleNamespace(is_background=True, is_dismissed=True, record={})
        with (
            patch.object(captain_removal.Crew, "members", return_value=[crew]),
            patch.object(captain_removal.background_state, "alive", return_value=True),
            self.assertRaisesRegex(CaptainError, "background"),
        ):
            self.remove()
        self.assertTrue(self.root.exists())

    def test_self_removal_is_queued_until_matching_exit_and_rechecks_content(self):
        result = self.remove(current=self.current)
        self.assertIn("queued", result["removal_state"])
        self.assertTrue(self.root.exists())
        captain_removal.after_exit(self.project, self.current.meta["id"], "older")
        self.assertTrue(self.root.exists())
        valuable = self.root / "late-change"
        valuable.write_text("keep")
        captain_removal.after_exit(self.project, self.current.meta["id"], "native")
        self.assertTrue(valuable.exists())
        self.assertIn("untracked", self.saved()["removal_error"])
        valuable.unlink()
        captain_removal.after_exit(self.project, self.current.meta["id"], "native")
        self.assertFalse(self.root.exists())

    def test_ordinary_exit_never_removes_checkout(self):
        captain_removal.after_exit(self.project, self.current.meta["id"], "native")
        self.assertTrue(self.root.exists())
        self.assertNotIn("removal_request", self.saved())

    def test_resume_invalidates_queued_request_before_dispatch(self):
        self.remove(current=self.current)
        args = cli.parser().parse_args(["--session", self.current.meta["id"]])
        with (
            patch.object(worktree_resume.sys.stdin, "isatty", return_value=True),
            patch.object(worktree_resume, "_workspace", return_value=(False, {})),
            patch.object(
                worktree_resume.worktree_launch,
                "dispatch",
                side_effect=lambda args, project, record, **kw: record,
            ),
        ):
            result = worktree_resume.resume(args, self.current)
        self.assertIsNone(result["removal_request"])
        captain_removal.after_exit(self.project, self.current.meta["id"], "native")
        self.assertTrue(self.root.exists())

    def workspace_fixture(self):
        pane = dict(workspace_id="w", tab_id="t", pane_id="p", terminal_id="term")
        replies = {
            ("workspace", "list"): {"workspaces": [{"workspace_id": "w"}]},
            ("pane", "list"): {"panes": [pane]},
            ("agent", "list"): {"agents": []},
            ("pane", "get"): {"pane": pane},
            ("pane", "process-info"): {
                "process_info": {
                    "pane_id": "p",
                    "shell_pid": 9999999,
                    "foreground_process_group_id": 9999999,
                    "foreground_processes": [{"pid": 9999999}],
                }
            },
        }
        calls = []

        def herdr(*args, **kwargs):
            calls.append(args)
            if args[:2] == ("workspace", "close"):
                self.assertTrue(self.root.exists())
                self.holders.return_value = []
            return replies.get(args[:2], {})

        return pane, replies, calls, herdr

    def test_workspace_closure_requires_unchanged_sole_inactive_terminal(self):
        pane, replies, calls, herdr = self.workspace_fixture()
        record = dict(self.record, **pane, workspace_verified=True)
        for extra, replaced, agents, closed in (
            (False, False, [], True),
            (True, False, [], False),
            (False, True, [], False),
            (False, False, [{"terminal_id": "term"}], False),
            (False, False, None, False),
        ):
            calls.clear()
            replies[("pane", "list")] = {"panes": [pane, {}] if extra else [pane]}
            replies[("agent", "list")] = {"agents": agents}
            replies[("pane", "get")] = {
                "pane": dict(pane, terminal_id="replaced") if replaced else pane
            }

            with self.subTest(extra=extra, replaced=replaced, agents=agents):
                with patch.object(captain_removal.runtime, "herdr", side_effect=herdr):
                    if closed:
                        captain_removal._close_workspace(self.project, record)
                    else:
                        with self.assertRaises(CaptainError):
                            captain_removal._close_workspace(self.project, record)
                self.assertEqual(("workspace", "close", "w") in calls, closed)

    def test_idle_root_shell_is_closed_before_removal_but_other_panes_keep_everything(self):
        pane, replies, calls, herdr = self.workspace_fixture()
        captain_worktrees.update(
            self.project,
            self.record["id"],
            self.record["generation"],
            workspace_verified=True,
            **pane,
        )
        self.holders.return_value = [9999999]
        replies[("pane", "list")] = {"panes": [pane, {}]}

        with patch.object(captain_removal.runtime, "herdr", side_effect=herdr):
            with self.assertRaisesRegex(CaptainError, "other or unknown terminals"):
                self.remove()
            self.assertNotIn(("workspace", "close", "w"), calls)
            self.assertTrue(self.root.exists())
            replies[("pane", "list")] = {"panes": [pane]}
            self.assertEqual(self.remove()["phase"], "removed")
        self.assertIn(("workspace", "close", "w"), calls)
        self.assertFalse(self.root.exists())

    def test_unknown_foreground_jobs_children_and_foreign_holders_keep_workspace(self):
        pane, replies, calls, herdr = self.workspace_fixture()
        record = dict(self.record, **pane, workspace_verified=True)
        idle = replies[("pane", "process-info")]["process_info"]
        for info, parents, holders in (
            (None, "1", []),
            (dict(idle, foreground_processes=[{"pid": 123}]), "1", []),
            (idle, "9999999", []),
            (idle, "", []),
            (idle, "1", [123]),
        ):
            calls.clear()
            replies[("pane", "process-info")] = {"process_info": info}

            self.holders.return_value = holders
            with (
                self.subTest(info=info, parents=parents, holders=holders),
                patch.object(captain_removal.runtime, "herdr", side_effect=herdr),
                patch.object(
                    captain_removal.processes,
                    "capture",
                    return_value=subprocess.CompletedProcess([], 0, parents, ""),
                ),
                self.assertRaises(CaptainError),
            ):
                captain_removal._close_workspace(self.project, record)
            self.assertNotIn(("workspace", "close", "w"), calls)
            self.assertTrue(self.root.exists())

    def test_masked_index_entries_refuse_even_when_status_is_clean(self):
        tracked = self.root / "masked"
        tracked.write_text("original")

        def git(*args):
            return subprocess.run(
                ["git", "-C", str(self.root), *args],
                check=True,
                capture_output=True,
            ).stdout

        git("add", "masked")
        git("-c", "user.name=Test", "-c", "user.email=t@test", "commit", "-m", "fixture")
        for flag, undo in (
            ("--assume-unchanged", "--no-assume-unchanged"),
            ("--skip-worktree", "--no-skip-worktree"),
        ):
            with self.subTest(flag=flag):
                git("update-index", flag, "masked")
                tracked.write_text("hidden valuable change")
                self.assertEqual(git("status", "--porcelain"), b"")
                with self.assertRaisesRegex(CaptainError, "assume-unchanged or skip-worktree"):
                    self.remove()
                self.assertEqual(tracked.read_text(), "hidden valuable change")
                tracked.write_text("original")
                git("update-index", undo, "masked")

    def test_abandoned_pending_generation_can_be_removed_but_live_lease_blocks(self):
        captain_worktrees.update(
            self.project,
            self.record["id"],
            self.record["generation"],
            phase="created",
        )
        with captain_worktrees.directory_lease(self.current.directory):
            with self.assertRaisesRegex(CaptainError, "still running"):
                self.remove()
        self.assertEqual(self.saved()["generation"], self.record["generation"])
        result = self.remove()
        self.assertEqual(result["phase"], "removed")
        self.assertNotEqual(result["generation"], self.record["generation"])

    def test_interrupted_post_git_journal_is_reconciled_without_another_remove(self):
        captain_worktrees.update(
            self.project,
            self.record["id"],
            self.record["generation"],
            phase="removing",
        )
        self.git("worktree", "remove", str(self.root))
        with patch.object(captain_worktrees, "git") as git:
            self.assertEqual(self.remove()["phase"], "removed")
        git.assert_not_called()

    def test_git_failure_is_journaled_and_retryable_without_force_or_prune(self):
        git = captain_worktrees.git

        def fail(root, *args):
            if args[:2] == ("worktree", "remove"):
                self.assertNotIn("--force", args)
                raise CaptainError("Git refused")
            return git(root, *args)

        with patch.object(captain_worktrees, "git", side_effect=fail):
            with self.assertRaisesRegex(CaptainError, "Git refused"):
                self.remove()
        self.assertEqual(self.saved()["phase"], "removing")
        self.assertEqual(self.remove()["phase"], "removed")
