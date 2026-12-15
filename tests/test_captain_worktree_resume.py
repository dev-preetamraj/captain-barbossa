"""Saved captain checkouts resume conservatively and remain inspectable and retained."""

import contextlib
import io
import json
import os
import subprocess
import time
from pathlib import Path
from unittest.mock import patch

from captain_barbossa import cli
from captain_barbossa.checkout import captain_worktrees
from captain_barbossa.commands import launch
from captain_barbossa.foundation import checkout_identity, config, runtime, sessions, store
from captain_barbossa.foundation.runtime import CaptainError
from captain_barbossa.lifecycle import recovery, retention
from captain_barbossa.workspace import worktree_launch, worktree_resume
from tests.home_isolation import GitProjectCase


class CaptainWorktreeResumeTests(GitProjectCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, {"HOME": str(self.base / "home")}))
        self.enterContext(contextlib.chdir(self.project))
        self.addCleanup(config.settings.cache_clear)
        config.settings.cache_clear()
        self.git("init", "-b", "main")
        self.git(
            "-c",
            "user.name=Test",
            "-c",
            "user.email=t@example.test",
            "commit",
            "--allow-empty",
            "-m",
            "base",
        )
        self.record = captain_worktrees.create(self.project, "feature")
        self.root = Path(self.record["path"])
        self.pane = {
            "workspace_id": "old",
            "tab_id": "old-tab",
            "pane_id": "old-pane",
            "terminal_id": "old-terminal",
        }
        self.new_pane = {
            "workspace_id": "new",
            "tab_id": "new-tab",
            "pane_id": "new-pane",
            "terminal_id": "new-terminal",
        }
        with contextlib.chdir(self.root):
            current = sessions.session(
                self.project, self.pane, self.record["creator_session"], create=True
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
            entered=True,
            workspace_verified=True,
            endpoint={"socket_path": "/saved/socket"},
            **self.pane,
        )
        store.write_json(
            self.current.directory / "captain.json",
            {"generation": "old-native", "terminal_id": "old-terminal"},
        )
        self.alive = True
        self.agents = []
        self.recycled = False
        self.args = cli.parser().parse_args(["--agent", "pi", "--session", self.current.meta["id"]])

    def herdr(self, *args, **kwargs):
        self.assertEqual(kwargs.get("endpoint"), {"socket_path": "/saved/socket"})
        if args[:2] == ("workspace", "list"):
            return {"workspaces": [{"workspace_id": "old"}] if self.alive else []}
        if args[:2] == ("agent", "list"):
            return {"agents": self.agents}
        if args[:2] == ("workspace", "create"):
            return {"workspace_id": "new", "root_pane": dict(self.new_pane)}
        if args[:2] == ("pane", "get"):
            pane = dict(self.pane if args[2] == "old-pane" else self.new_pane)
            if self.recycled:
                pane["terminal_id"] = "foreign-terminal"
            return {"pane": pane}
        return {}

    def resume(self):
        with (
            patch.object(worktree_resume.sys.stdin, "isatty", return_value=True),
            patch.object(runtime, "in_workspace", return_value=True),
            patch.object(runtime, "herdr", side_effect=self.herdr) as herdr,
        ):
            record = worktree_resume.resume(self.args, self.current)
        return record, herdr

    def enter(self, record, pane):
        with (
            contextlib.chdir(self.root),
            patch.dict(
                os.environ,
                {
                    worktree_launch.MARKER: record["id"],
                    worktree_launch.GENERATION: record["generation"],
                    "HERDR_SOCKET_PATH": "/saved/socket",
                },
            ),
        ):
            worktree_launch.enter(self.args, pane, self.project)
        return sessions.read_session(self.project, self.current.meta["id"])

    def snapshot(self):
        return {
            str(path.relative_to(self.base)): (
                path.stat().st_mtime_ns,
                path.stat().st_mode,
                path.read_bytes() if path.is_file() else None,
            )
            for path in self.base.rglob("*")
        }

    def test_resume_clears_ignored_removal_sample_and_omitted_count(self):
        captain_worktrees.update(
            self.project,
            self.record["id"],
            self.record["generation"],
            removal_ignored=[".venv/"],
            removal_ignored_omitted=100,
        )
        record, _ = self.resume()
        self.assertEqual(record["removal_ignored"], [])
        self.assertEqual(record["removal_ignored_omitted"], 0)
        saved = captain_worktrees.read(self.project, record["id"])
        self.assertEqual(saved["removal_ignored"], [])
        self.assertEqual(saved["removal_ignored_omitted"], 0)

    def test_reuses_verified_workspace_and_invalidates_old_watcher_before_entry(self):
        record, herdr = self.resume()
        self.assertNotEqual(record["generation"], self.record["generation"])
        self.assertTrue(
            any(call.args[:2] == ("workspace", "focus") for call in herdr.call_args_list)
        )
        self.assertFalse(
            any(call.args[:2] == ("workspace", "create") for call in herdr.call_args_list)
        )
        with patch.object(launch, "_close_crew_panes") as close:
            launch.close_session_panes(self.current.meta["id"], self.project, "old-native")
        close.assert_not_called()
        current = self.enter(record, self.pane)
        self.assertEqual(current.meta["checkout"], self.current.meta["checkout"])
        self.assertEqual(current.meta["captain_checkout_generation"], record["generation"])
        with self.assertRaisesRegex(CaptainError, "Stale"):
            worktree_launch.failed(self.current, CaptainError("old launch failure"))

    def test_dead_workspace_is_rebound_only_at_verified_entry(self):
        self.alive = False
        record, herdr = self.resume()
        self.assertEqual(record["workspace_id"], "new")
        self.assertEqual(
            sessions.read_session(self.project, self.current.meta["id"]).meta["workspace"], "old"
        )
        current = self.enter(record, self.new_pane)
        self.assertEqual(current.meta["workspace"], "new")
        self.assertEqual(current.meta["checkout"]["path"], str(self.root))
        self.assertEqual(
            sum(call.args[:2] == ("workspace", "create") for call in herdr.call_args_list), 1
        )

    def test_live_unknown_and_recycled_terminals_refuse_without_generation_change(self):
        for agents, recycled in (
            ([{"terminal_id": "old-terminal"}], False),
            (None, False),
            ([], True),
        ):
            self.agents, self.recycled = agents, recycled
            with self.subTest(agents=agents, recycled=recycled), self.assertRaises(CaptainError):
                self.resume()
            self.assertEqual(captain_worktrees.read(self.project, self.record["id"]), self.record)

    def test_native_lease_refuses_resume_even_when_herdr_has_no_agent(self):
        with captain_worktrees.directory_lease(self.current.directory):
            with self.assertRaisesRegex(CaptainError, "still running"):
                self.resume()
        self.assertEqual(captain_worktrees.read(self.project, self.record["id"]), self.record)

    def test_native_launch_holds_an_exec_closed_lease_before_mutations(self):
        def native(args, pane, project, *, lease_fd):
            self.assertFalse(os.get_inheritable(lease_fd))
            with self.assertRaisesRegex(CaptainError, "still running"):
                self.resume()

        with patch.object(launch, "_launch", side_effect=native):
            launch.launch(self.args, self.pane, self.project)
        with captain_worktrees.directory_lease(self.current.directory):
            pass

    def test_pending_resume_blocks_direct_launch_but_can_be_atomically_replaced(self):
        pending, _ = self.resume()
        self.alive = False
        before = self.current.meta_path.read_bytes()
        with patch.object(launch, "_launch") as native:
            with self.assertRaisesRegex(CaptainError, "pending"):
                launch.launch(self.args, self.pane, self.project)
        native.assert_not_called()
        self.assertEqual(self.current.meta_path.read_bytes(), before)
        replacement, _ = self.resume()
        self.assertNotEqual(replacement["generation"], pending["generation"])
        with self.assertRaisesRegex(CaptainError, "Stale"):
            self.enter(pending, self.pane)
        self.assertEqual(
            captain_worktrees.read(self.project, pending["id"])["generation"],
            replacement["generation"],
        )

    def test_new_session_cannot_bypass_the_pending_checkout_reservation(self):
        self.resume()
        args = cli.parser().parse_args(["--agent", "pi"])
        with contextlib.chdir(self.root), patch.object(launch, "_launch") as native:
            with self.assertRaisesRegex(CaptainError, "reserved captain session"):
                launch.launch(args, self.pane, self.project)
        native.assert_not_called()

    def test_entry_takes_lease_before_mutation_and_holds_it_through_launch(self):
        record, _ = self.resume()
        before = self.current.meta_path.read_bytes()
        with captain_worktrees.directory_lease(self.current.directory):
            with self.assertRaisesRegex(CaptainError, "still running"):
                self.enter(record, self.pane)
        self.assertEqual(self.current.meta_path.read_bytes(), before)
        self.assertFalse(captain_worktrees.read(self.project, record["id"])["entered"])

        def native(*args, lease_fd):
            with self.assertRaisesRegex(CaptainError, "still running"):
                with captain_worktrees.directory_lease(self.current.directory):
                    pass

        with (
            contextlib.chdir(self.root),
            patch.dict(
                os.environ,
                {
                    worktree_launch.MARKER: record["id"],
                    worktree_launch.GENERATION: record["generation"],
                    "HERDR_SOCKET_PATH": "/saved/socket",
                },
            ),
        ):
            worktree_launch.enter(self.args, self.pane, self.project, launch=native)

    def test_provider_descendant_does_not_keep_launch_lease(self):
        import sys

        script = (
            "import subprocess, sys; "
            "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(2)'], "
            "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=False); "
            "print(p.pid)"
        )
        with captain_worktrees.directory_lease(self.current.directory):
            provider = subprocess.run(
                [sys.executable, "-c", script],
                close_fds=False,
                capture_output=True,
                text=True,
                check=True,
            )
        child = int(provider.stdout)
        try:
            os.kill(child, 0)
            with captain_worktrees.directory_lease(self.current.directory):
                pass
        finally:
            with contextlib.suppress(ProcessLookupError):
                os.kill(child, 15)

    def test_exit_watcher_keeps_the_fork_inherited_lease(self):
        with (
            patch.object(launch.os, "fork", return_value=0),
            patch.object(launch.os, "setsid"),
            patch.object(launch.os, "close") as close,
            patch.object(launch.os, "open", return_value=999),
            patch.object(launch.os, "dup2"),
            patch.object(launch.os, "getppid", return_value=0),
            patch.object(launch.os, "_exit", side_effect=RuntimeError("child exit")),
            patch.object(launch, "close_session_panes"),
            patch.object(launch.captain_removal, "after_exit") as after_exit,
            self.assertRaisesRegex(RuntimeError, "child exit"),
        ):
            launch.close_panes_on_exit(self.current.meta["id"], self.project, "old", lease_fd=987)
        close.assert_not_called()
        after_exit.assert_called_once_with(self.project, self.current.meta["id"], "old")

    def test_missing_and_replaced_checkout_refuse_before_launch_or_chdir(self):
        self.root.rename(self.base / "moved")
        for replaced in (False, True):
            if replaced:
                self.root.mkdir()
            with self.subTest(replaced=replaced), self.assertRaises(CaptainError):
                self.resume()
            args = cli.parser().parse_args(["--resume", self.current.meta["id"]])
            with patch.object(os, "chdir") as chdir, self.assertRaises(CaptainError):
                cli.resume_target(args)
            chdir.assert_not_called()

    def test_resume_selection_uses_saved_checkout_and_selected_settings(self):
        (self.root / ".captain").mkdir()
        (self.root / ".captain/settings.toml").write_text('[captain]\nmodel = "saved"\n')
        seen = []

        def resumed(args, current):
            seen.append((Path.cwd(), current.meta["id"], config.text("captain", "model")))

        with patch.object(worktree_resume, "resume", side_effect=resumed):
            self.assertEqual(cli.main(["--resume", self.current.meta["id"]]), 0)
        self.assertEqual(seen, [(self.root, self.current.meta["id"], "saved")])

    def test_recover_and_lists_are_read_only_after_checkout_removal(self):
        self.root.rename(self.base / "gone")
        for phase in ("created", "removing", "removed", "failed"):
            captain_worktrees.update(
                self.project, self.record["id"], self.record["generation"], phase=phase
            )
            before = self.snapshot()
            result = recovery.digest(self.current, self.project)
            self.assertEqual(
                result["checkout"]["state"], "retained" if phase == "created" else phase
            )
            self.assertEqual(self.snapshot(), before)
        before = self.snapshot()
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(cli.main(["worktree", "list"]), 0)
        result = json.loads(output.getvalue())
        self.assertEqual(result["captain"][0]["id"], self.record["id"])
        self.assertEqual(result["crew"], [])
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(cli.main(["--session", self.current.meta["id"], "recover"]), 0)
        self.assertEqual(json.loads(output.getvalue())["checkout"]["state"], "failed")
        self.assertEqual(self.snapshot(), before)

    def test_retained_and_pending_checkouts_pin_creator_and_other_bound_sessions(self):
        with contextlib.chdir(self.root):
            other = sessions.session(self.project, self.pane, create=True)
        unrelated = sessions.session(self.project, self.pane, create=True)
        stamp = time.time() - 30 * 86400
        for directory in (self.current.directory, other.directory, unrelated.directory):
            for path in (*directory.rglob("*"), directory):
                os.utime(path, (stamp, stamp))
        with patch.object(retention, "live_agents", return_value=(set(), set())):
            removed = retention.prune_sessions(self.project)
        self.assertEqual(removed, [unrelated.directory])
        for phase in ("failed", "removing"):
            captain_worktrees.update(
                self.project, self.record["id"], self.record["generation"], phase=phase
            )
            with patch.object(retention, "live_agents", return_value=(set(), set())):
                self.assertEqual(retention.prune_sessions(self.project), [])
        captain_worktrees.update(
            self.project, self.record["id"], self.record["generation"], phase="removed"
        )
        with patch.object(retention, "live_agents", return_value=(set(), set())):
            self.assertEqual(
                set(retention.prune_sessions(self.project)),
                {self.current.directory, other.directory},
            )

    def test_missing_registry_record_does_not_unpin_its_session(self):
        stamp = time.time() - 30 * 86400
        for path in (*self.current.directory.rglob("*"), self.current.directory):
            os.utime(path, (stamp, stamp))
        captain_worktrees.record_path(self.project, self.record["id"]).rename(
            self.base / "lost-record"
        )
        with patch.object(retention, "live_agents", return_value=(set(), set())):
            self.assertEqual(retention.prune_sessions(self.project), [])
        self.assertTrue(self.current.directory.exists())

    def test_failed_pre_entry_reservation_can_restore_its_saved_session_id(self):
        record = captain_worktrees.create(self.project, "failed-before-entry")
        captain_worktrees.update(self.project, record["id"], record["generation"], phase="failed")
        self.assertIsNone(sessions.locate(self.project, record["creator_session"]))
        with patch.object(worktree_resume, "resume") as resume:
            self.assertEqual(cli.main(["--resume", record["creator_session"]]), 0)
        saved = resume.call_args.args[1]
        self.assertEqual(saved.meta["checkout"], record["binding"])
        self.assertEqual(saved.meta["captain_checkout"], record["id"])
        self.assertEqual(Path.cwd(), Path(record["path"]))

    def test_pending_session_restores_and_reenters_after_device_number_changes(self):
        created = captain_worktrees.create(self.project, "pending-after-reboot")
        binding = {
            key: [value[0] + 1, value[1]] if isinstance(value, list) else value
            for key, value in created["binding"].items()
        }
        identifier = created["creator_session"]
        captain_worktrees.update(
            self.project,
            created["id"],
            created["generation"],
            binding=binding,
            endpoint={"socket_path": "/saved/socket"},
        )
        self.assertIsNone(sessions.locate(self.project, identifier))
        self.alive = False
        with (
            patch.object(worktree_resume.sys.stdin, "isatty", return_value=True),
            patch.object(runtime, "in_workspace", return_value=True),
            patch.object(runtime, "herdr", side_effect=self.herdr),
        ):
            self.assertEqual(cli.main(["--resume", identifier]), 0)
        record = captain_worktrees.read(self.project, created["id"])
        self.assertNotEqual(record["generation"], created["generation"])
        saved = sessions.read_session(self.project, identifier)
        self.assertEqual(saved.meta["checkout"], created["binding"])
        self.assertEqual(saved.meta["captain_checkout"], created["id"])
        with patch.dict(
            os.environ,
            {
                worktree_launch.MARKER: record["id"],
                worktree_launch.GENERATION: record["generation"],
                "HERDR_SOCKET_PATH": "/saved/socket",
            },
        ):
            args = cli.parser().parse_args(["--session", identifier])
            worktree_launch.enter(args, self.new_pane, self.project)
        saved = sessions.read_session(self.project, identifier)
        self.assertEqual(saved.meta["checkout"], created["binding"])
        self.assertEqual(saved.meta["workspace"], self.new_pane["workspace_id"])

    def test_replaced_local_checkout_is_rejected_before_session_metadata_is_written(self):
        for action in ("restore", "enter"):
            with self.subTest(action=action):
                record = captain_worktrees.create(self.project, f"replaced-{action}")
                record = captain_worktrees.update(
                    self.project,
                    record["id"],
                    record["generation"],
                    workspace_verified=True,
                    **self.pane,
                )
                identifier = record["creator_session"]
                binding = record["binding"]
                device, inode = binding["identity"]
                replaced = {**binding, "identity": [device, inode + 1]}
                args = cli.parser().parse_args(["--session", identifier])
                self.assertIsNone(sessions.locate(self.project, identifier))
                with (
                    contextlib.chdir(record["path"]),
                    patch.dict(
                        os.environ,
                        {
                            worktree_launch.MARKER: record["id"],
                            worktree_launch.GENERATION: record["generation"],
                        },
                    ),
                    # The saved checkout validates, but the subsequent local bind differs.
                    patch.object(checkout_identity, "bind", side_effect=[binding, replaced]),
                    self.assertRaisesRegex(CaptainError, "bound to another checkout"),
                ):
                    if action == "restore":
                        worktree_resume.restore(self.project, record)
                    else:
                        worktree_launch.enter(args, self.pane, self.project)
                with self.subTest(effect="session metadata"):
                    self.assertIsNone(sessions.locate(self.project, identifier))
                with self.subTest(effect="entry record"):
                    saved = captain_worktrees.read(self.project, record["id"])
                    self.assertFalse(saved.get("entered"))

    def test_empty_project_list_does_not_create_a_namespace(self):
        other = self.base / "empty"
        other.mkdir()
        before = self.snapshot()
        with contextlib.chdir(other), contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(cli.main(["worktree", "list"]), 0)
        self.assertEqual(
            json.loads(output.getvalue()), {"captain": [], "crew": [], "unreadable": []}
        )
        self.assertEqual(self.snapshot(), before)

    def test_resume_socket_routing_drops_callers_workspace_environment(self):
        with (
            patch.dict(
                os.environ, {"HERDR_SOCKET_PATH": "/caller/socket", "HERDR_WORKSPACE_ID": "caller"}
            ),
            patch.object(runtime, "executable", return_value="herdr"),
            patch.object(
                runtime.subprocess,
                "run",
                return_value=subprocess.CompletedProcess([], 0, '{"result": {}}', ""),
            ) as run,
        ):
            runtime.herdr("workspace", "list", endpoint={"socket_path": "/saved/socket"})
        self.assertEqual(run.call_args.kwargs["env"]["HERDR_SOCKET_PATH"], "/saved/socket")
        self.assertNotIn("HERDR_WORKSPACE_ID", run.call_args.kwargs["env"])
        self.assertEqual(run.call_args.args[0], ["herdr", "workspace", "list"])

    def test_removal_states_and_pending_live_launch_refuse_resume(self):
        for phase in ("removed", "removing", "created"):
            captain_worktrees.update(
                self.project, self.record["id"], self.record["generation"], phase=phase
            )
            with self.subTest(phase=phase):
                lease = (
                    captain_worktrees.directory_lease(self.current.directory)
                    if phase == "created"
                    else contextlib.nullcontext()
                )
                with lease, self.assertRaises(CaptainError):
                    self.resume()
