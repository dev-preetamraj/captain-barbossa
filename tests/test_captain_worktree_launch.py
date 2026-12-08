"""New captain checkouts are journaled once and launched in a verified Herdr root."""

import contextlib
import io
import json
import os
import shlex
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from captain_barbossa import cli
from captain_barbossa.checkout import captain_worktrees
from captain_barbossa.commands import launch
from captain_barbossa.foundation import config, sessions
from captain_barbossa.foundation.runtime import CaptainError
from captain_barbossa.workspace import worktree_launch
from tests.home_isolation import GitProjectCase


class CaptainWorktreeLaunchTests(GitProjectCase):
    def setUp(self):
        super().setUp()
        self.enterContext(contextlib.chdir(self.project))
        self.addCleanup(config.settings.cache_clear)
        config.settings.cache_clear()
        (self.project / "tracked").write_text("base\n")
        self.git("add", "tracked")
        self.git(
            "-c", "user.name=Test", "-c", "user.email=t@example.test", "commit", "-m", "tracked"
        )
        self.oid = self.git("rev-parse", "HEAD")
        self.pane = {
            "workspace_id": "new-workspace",
            "tab_id": "root-tab",
            "pane_id": "root-pane",
            "terminal_id": "terminal",
        }

    def args(self, **changes):
        values = dict(
            worktree="feature/x",
            base=None,
            worktree_path=None,
            agent="pi",
            prompt="a 'quoted' prompt\nsecond line",
            no_plugins=True,
            no_dashboard=True,
            session=None,
        )
        values.update(changes)
        return SimpleNamespace(**values)

    def herdr(self, *args, **kwargs):
        if args[:2] == ("workspace", "create"):
            return {"workspace_id": self.pane["workspace_id"], "root_pane": dict(self.pane)}
        if args[:2] == ("pane", "get"):
            return {"pane": dict(self.pane)}
        return {}

    def start(self, *, inside=True, **changes):
        with (
            patch.object(worktree_launch.sys.stdin, "isatty", return_value=True),
            patch.object(worktree_launch.runtime, "executable", return_value="herdr"),
            patch.object(worktree_launch.runtime, "in_workspace", return_value=inside),
            patch.object(worktree_launch.onboarding, "start_server"),
            patch.object(worktree_launch.runtime, "herdr", side_effect=self.herdr) as herdr,
        ):
            record = worktree_launch.start(self.args(**changes), self.project)
        return record, herdr

    def enter(self, record, **pane_changes):
        args = self.args(session=record["creator_session"])
        with (
            contextlib.chdir(record["path"]),
            patch.dict(
                os.environ,
                {
                    worktree_launch.MARKER: record["id"],
                    worktree_launch.GENERATION: record["generation"],
                },
            ),
        ):
            worktree_launch.enter(args, {**self.pane, **pane_changes}, self.project)
        return sessions.read_session(self.project, record["creator_session"])

    def test_new_branch_uses_main_oid_without_copying_dirty_source(self):
        (self.project / "tracked").write_text("dirty")
        (self.project / "untracked").write_text("not copied")
        (self.project / ".gitignore").write_text("ignored\n")
        (self.project / "ignored").write_text("not copied")
        self.git("add", "tracked")
        record = captain_worktrees.create(self.project, "feature/x")
        root = Path(record["path"])
        self.assertEqual(root.parent, self.base / "project.worktrees")
        self.assertTrue(root.name.startswith("feature-x-"))
        self.assertEqual(record["base_oid"], self.oid)
        self.assertEqual(record["phase"], "created")
        self.assertEqual((root / "tracked").read_text(), "base\n")
        self.assertFalse((root / "untracked").exists())
        self.assertFalse((root / "ignored").exists())
        self.assertEqual(self.git("rev-parse", "feature/x"), self.oid)
        self.assertEqual((self.project / "tracked").read_text(), "dirty")

    def test_missing_main_requires_explicit_base_without_fetch_or_fallback(self):
        self.git("branch", "-m", "trunk")
        with self.assertRaisesRegex(CaptainError, "--base"):
            captain_worktrees.create(self.project, "new")
        self.assertFalse(captain_worktrees.directory(self.project).exists())
        record = captain_worktrees.create(self.project, "new", base="trunk")
        self.assertEqual(record["base_oid"], self.oid)
        self.assertEqual(record["base_ref"], "trunk")

    def test_refuses_existing_branch_occupied_path_and_symlink_or_inside_location(self):
        with self.assertRaisesRegex(CaptainError, "already exists"):
            captain_worktrees.create(self.project, "main")
        occupied = self.base / "occupied"
        occupied.mkdir()
        link = self.base / "alias"
        link.symlink_to(occupied, target_is_directory=True)
        for path in (occupied, link / "new", self.project / "nested"):
            with self.subTest(path=path), self.assertRaises(CaptainError):
                captain_worktrees.create(self.project, "new", location=path)
        with patch.object(captain_worktrees.os, "access", return_value=False):
            with self.assertRaisesRegex(CaptainError, "--worktree-path"):
                captain_worktrees.create(self.project, "new")
        record = captain_worktrees.create(self.project, "new", location=self.base / "chosen")
        self.assertEqual(record["path"], str(self.base / "chosen"))

    def test_creation_refuses_separate_git_dir_and_bare_layouts(self):
        separate = self.base / "separate"
        separate.mkdir()
        subprocess.run(
            ["git", "init", "--separate-git-dir", str(self.base / "metadata"), str(separate)],
            check=True,
            capture_output=True,
        )
        bare = self.base / "bare"
        subprocess.run(["git", "init", "--bare", str(bare)], check=True, capture_output=True)
        for root in (separate, bare):
            with self.subTest(root=root), self.assertRaises(CaptainError):
                captain_worktrees.create(root, "new")

    def test_hooks_do_not_run_and_custom_filters_are_refused(self):
        hook = self.project / ".git/hooks/post-checkout"
        marker = self.base / "hook-ran"
        hook.write_text(f"#!/bin/sh\ntouch {shlex.quote(str(marker))}\n")
        hook.chmod(0o700)
        captain_worktrees.create(self.project, "clean")
        self.assertFalse(marker.exists())
        self.git("config", "filter.custom.smudge", "touch should-not-run")
        with self.assertRaises(CaptainError):
            captain_worktrees.create(self.project, "filtered")

    def test_interrupted_creation_is_retained_and_never_repeats_add_b(self):
        real = captain_worktrees.git

        def interrupted(root, *args):
            result = real(root, *args)
            if args[:2] == ("worktree", "add"):
                raise KeyboardInterrupt()
            return result

        with patch.object(captain_worktrees, "git", side_effect=interrupted):
            with self.assertRaises(KeyboardInterrupt):
                captain_worktrees.create(self.project, "interrupted")
        path = next(captain_worktrees.directory(self.project).glob("*.json"))
        record = captain_worktrees.read(self.project, path.stem)
        self.assertEqual(record["phase"], "failed")
        self.assertTrue(Path(record["path"]).exists())
        with patch.object(captain_worktrees, "git", wraps=real) as git:
            with self.assertRaisesRegex(CaptainError, "retained"):
                captain_worktrees.create(self.project, "interrupted")
        self.assertFalse(any(call.args[1:3] == ("worktree", "add") for call in git.call_args_list))

    def test_launcher_isolates_python_from_branch_modules_and_sitecustomize(self):
        record, _ = self.start()
        root = Path(record["path"])
        marker = self.base / "shadow-executed"
        payload = f"from pathlib import Path\nPath({str(marker)!r}).write_text('executed')\n"
        (root / "captain_barbossa.py").write_text(payload)
        (root / "sitecustomize.py").write_text(payload)
        script = worktree_launch._script(self.args(), self.project, record)
        command = shlex.split(script[script.index("exec ") + 5 :])
        ran = subprocess.run([*command, "--help"], cwd=root, capture_output=True, text=True)
        self.assertEqual(ran.returncode, 0, ran.stderr)
        self.assertIn("--worktree", ran.stdout)
        self.assertFalse(marker.exists())

    def test_workspace_launch_forwards_all_native_flags_and_has_unique_artifact(self):
        record, herdr = self.start()
        create = next(
            call.args for call in herdr.call_args_list if call.args[:2] == ("workspace", "create")
        )
        self.assertEqual(create[create.index("--cwd") + 1], record["path"])
        self.assertEqual(create[create.index("--label") + 1], "project:feature/x")
        artifact = captain_worktrees.directory(self.project) / f"launch-{record['generation']}.sh"
        script = artifact.read_text()
        command = shlex.split(script[script.index("exec ") + 5 :])
        self.assertIn("--no-plugins", command)
        self.assertIn("--no-dashboard", command)
        self.assertEqual(command[command.index("--prompt") + 1], self.args().prompt)
        self.assertEqual(command[command.index("--session") + 1], record["creator_session"])
        self.assertNotIn("--worktree", command)
        self.assertIn(worktree_launch.MARKER, script)
        other, _ = self.start(worktree="other")
        self.assertNotEqual(other["generation"], record["generation"])
        self.assertTrue(artifact.is_file())
        self.assertFalse(any(call.kwargs.get("interactive") for call in herdr.call_args_list))

    def test_outside_launch_attaches_and_reentry_binds_session_once(self):
        record, herdr = self.start(inside=False)
        self.assertTrue(any(call.kwargs.get("interactive") for call in herdr.call_args_list))
        current = self.enter(record)
        self.assertEqual(current.meta["captain_checkout"], record["id"])
        self.assertEqual(current.meta["checkout"]["path"], record["path"])
        self.assertEqual(current.meta["project"], str(self.project))
        with self.assertRaisesRegex(CaptainError, "already consumed"):
            self.enter(record)
        worktree_launch.launched(current, "captain-generation")
        saved = captain_worktrees.read(self.project, record["id"])
        self.assertEqual(saved["phase"], "launched")
        self.assertEqual(saved["captain_generation"], "captain-generation")

    def test_removal_guidance_only_in_managed_captain_checkout(self):
        record, _ = self.start()
        managed = self.enter(record)
        ordinary = sessions.session(self.project, None, create=True)
        for current in (managed, ordinary):
            with self.subTest(managed=current is managed):
                argv, _ = launch.prepare_launch(current, self.project, "pi", "pi", None)
                prompt = argv[argv.index("--append-system-prompt") + 1]
                lines = [line for line in prompt.splitlines() if "worktree remove" in line]
                if current is ordinary:
                    self.assertEqual(lines, [])
                    continue
                self.assertEqual(len(lines), 1)
                self.assertIn("CAPTAIN worktree remove NAME", lines[0])
                self.assertIn("queued until the captain exits", lines[0])
                self.assertIn("--confirm-ignored only after the user approves", lines[0])
                self.assertIn("never git worktree remove", lines[0])

    def test_rpc_launch_plan_refuses_managed_checkout(self):
        record, _ = self.start()
        managed = self.enter(record)
        args = cli.parser().parse_args(["launch-plan", "--agent", "pi", "--model", "test"])
        for session_id, cwd in ((None, record["path"]), (managed.meta["id"], self.project)):
            args.session = session_id
            before = len(list(sessions.session_directories(self.project)))
            with (
                self.subTest(session=session_id),
                contextlib.chdir(cwd),
                patch.object(launch, "executable", return_value="pi"),
            ):
                if session_id:
                    (self.base / "s.jsonl").write_text("")
                    (managed.directory / "pi-session.json").write_text(
                        json.dumps({"sessionFile": str(self.base / "s.jsonl")})
                    )
                with self.assertRaisesRegex(launch.LaunchPlanError, "managed captain checkout"):
                    launch.launch_plan(args, self.project)
            self.assertEqual(len(list(sessions.session_directories(self.project))), before)

    def test_wrong_terminal_and_failed_launch_preserve_checkout(self):
        record, _ = self.start()
        with self.assertRaisesRegex(CaptainError, "owned root"):
            self.enter(record, terminal_id="recycled")
        saved = captain_worktrees.read(self.project, record["id"])
        self.assertEqual(saved["phase"], "failed")
        self.assertTrue(Path(record["path"]).is_dir())
        other, _ = self.start(worktree="another")
        current = self.enter(other)
        worktree_launch.failed(current, CaptainError("native failed"))
        self.assertEqual(
            captain_worktrees.read(self.project, other["id"])["failure_reason"], "native failed"
        )

    def test_base_oid_is_pinned_before_main_moves(self):
        self.git(
            "-c",
            "user.name=Test",
            "-c",
            "user.email=t@example.test",
            "commit",
            "--allow-empty",
            "-m",
            "next",
        )
        next_oid = self.git("rev-parse", "HEAD")
        self.git("update-ref", "refs/heads/main", self.oid)
        real = captain_worktrees.git

        def move_main(root, *args):
            if args[:2] == ("worktree", "add"):
                self.git("update-ref", "refs/heads/main", next_oid)
            return real(root, *args)

        with patch.object(captain_worktrees, "git", side_effect=move_main):
            record = captain_worktrees.create(self.project, "pinned")
        self.assertEqual(record["base_oid"], self.oid)
        self.assertEqual(self.git("rev-parse", "pinned"), self.oid)
        self.assertEqual(self.git("rev-parse", "main"), next_oid)

    def test_workspace_failure_retains_git_and_pending_removal_refuses_recreation(self):
        with patch.object(self, "herdr", side_effect=CaptainError("workspace unavailable")):
            with self.assertRaisesRegex(CaptainError, "workspace unavailable"):
                self.start()
        path = next(captain_worktrees.directory(self.project).glob("*.json"))
        record = captain_worktrees.read(self.project, path.stem)
        self.assertEqual(record["phase"], "failed")
        self.assertTrue(Path(record["path"]).is_dir())
        captain_worktrees.update(self.project, record["id"], record["generation"], phase="removing")
        with self.assertRaisesRegex(CaptainError, "retained"):
            captain_worktrees.create(self.project, record["branch"])

    def test_stale_generation_cannot_change_registry(self):
        record, _ = self.start()
        with (
            contextlib.chdir(record["path"]),
            patch.dict(
                os.environ,
                {
                    worktree_launch.MARKER: record["id"],
                    worktree_launch.GENERATION: "stale",
                },
            ),
        ):
            with self.assertRaisesRegex(CaptainError, "Stale"):
                worktree_launch.enter(
                    self.args(session=record["creator_session"]), self.pane, self.project
                )
        self.assertEqual(captain_worktrees.read(self.project, record["id"]), record)

    def test_cli_reentry_creates_bound_session_without_repeating_git(self):
        record, _ = self.start()
        with (
            contextlib.chdir(record["path"]),
            patch.dict(
                os.environ,
                {
                    "CAPTAIN_PROJECT": str(self.project),
                    "CAPTAIN_SESSION": record["creator_session"],
                    worktree_launch.MARKER: record["id"],
                    worktree_launch.GENERATION: record["generation"],
                },
            ),
            patch.object(cli, "current_pane", return_value=self.pane),
            patch.object(cli, "launch") as launch,
            patch.object(
                captain_worktrees, "create", side_effect=AssertionError("repeated creation")
            ),
        ):
            self.assertEqual(cli.main(["--agent", "codex"]), 0)
            self.assertNotIn(worktree_launch.MARKER, os.environ)
            self.assertEqual(launch.call_args.args[0].agent, "codex")
        current = sessions.read_session(self.project, record["creator_session"])
        self.assertEqual(current.meta["checkout"]["path"], record["path"])

    def test_cli_pane_and_native_failures_are_recorded_without_cleanup(self):
        for failure in ("pane", "native"):
            record, _ = self.start(worktree=f"fail-{failure}")
            with (
                contextlib.chdir(record["path"]),
                patch.dict(
                    os.environ,
                    {
                        "CAPTAIN_PROJECT": str(self.project),
                        "CAPTAIN_SESSION": record["creator_session"],
                        worktree_launch.MARKER: record["id"],
                        worktree_launch.GENERATION: record["generation"],
                    },
                ),
                patch.object(
                    cli,
                    "current_pane",
                    return_value=self.pane,
                    side_effect=CaptainError("pane failed") if failure == "pane" else None,
                ),
                patch.object(cli, "launch", side_effect=CaptainError("native failed")),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                self.assertEqual(cli.main(["--agent", "pi"]), 1)
            saved = captain_worktrees.read(self.project, record["id"])
            self.assertEqual(saved["phase"], "failed")
            self.assertEqual(saved["failure_reason"], f"{failure} failed")
            self.assertTrue(Path(saved["path"]).is_dir())

    def test_outer_attach_failure_cannot_undo_launched_state(self):
        record, _ = self.start()
        current = self.enter(record)
        worktree_launch.launched(current, "native-generation")
        worktree_launch._failure(self.project, record, CaptainError("attach failed"))
        saved = captain_worktrees.read(self.project, record["id"])
        self.assertEqual(saved["phase"], "launched")
        self.assertEqual(saved["failure_reason"], "attach failed")

    def test_cli_rejects_mutating_flags_on_subcommands_or_live_captains(self):
        for argv in (
            ["--base", "main"],
            ["--worktree", "new", "status"],
            ["--worktree", "new", "--session", "old"],
            ["--worktree", "new", "--resume"],
        ):
            with (
                contextlib.redirect_stderr(io.StringIO()),
                patch.object(worktree_launch, "start") as start,
            ):
                self.assertEqual(cli.main(argv), 1)
                start.assert_not_called()
        with (
            patch.dict(os.environ, {"CAPTAIN_ROLE": "captain"}),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(cli.main(["--worktree", "new"]), 1)
