"""An app captain can resume across workspaces only once the old session is clear."""

import contextlib
import copy
from types import SimpleNamespace
from unittest.mock import patch

from captain_barbossa import cli
from captain_barbossa.commands import launch
from captain_barbossa.foundation import crew_server, sessions, store
from captain_barbossa.foundation.host import TerminalState
from captain_barbossa.foundation.runtime import CaptainError
from tests.home_isolation import GitProjectCase


class AppSessionResumeTests(GitProjectCase):
    def setUp(self):
        super().setUp()
        self.enterContext(contextlib.chdir(self.project))
        self.git("init", "-b", "main")
        self.pane = {
            "workspace_id": "space",
            "tab_id": "tab",
            "pane_id": "pane",
            "terminal_id": "terminal",
            "host": {
                "host": "herdr-app",
                "app_socket": "/app.sock",
                "endpoint": "/core.sock",
                "space": "space",
                "tab": "tab",
                "pane": "pane",
                "terminal_id": "terminal",
                "incarnation": "old",
            },
        }
        self.current = sessions.session(self.project, self.pane, create=True)
        self.args = SimpleNamespace(session=self.current.meta["id"], resume="saved")
        self.row = (str(self.project), "saved", self.args.session, 0, self.current.directory)
        self.enterContext(patch.object(cli, "active_project", return_value=self.project))
        self.enterContext(patch.object(cli, "find_session", return_value=self.row))
        self.enterContext(
            patch.object(cli.hosts, "detect", return_value=SimpleNamespace(name="herdr-app"))
        )
        self.enterContext(patch.object(cli, "current_pane", return_value=self.pane))

    def test_named_resume_and_picker_accept_same_namespace(self):
        for target in ("saved", ""):
            with (
                self.subTest(target=target),
                patch.object(cli, "project_sessions", return_value=[self.row]),
                patch.object(cli, "pick_session", return_value=self.args.session),
                patch.object(cli.sys.stdin, "isatty", return_value=True),
                patch.object(cli.os, "chdir") as chdir,
            ):
                self.args.resume = target
                self.assertEqual(cli.resume_target(self.args), self.project)
                chdir.assert_called_once()

    def other_space(self):
        return {
            **self.pane,
            "workspace_id": "other",
            "terminal_id": "new-terminal",
            "host": {**self.pane["host"], "space": "other", "terminal_id": "new-terminal"},
        }

    def save_tui_launch(self):
        with sessions.crew_meta(self.current.directory) as meta:
            meta.pop("host")
            meta["workspace"] = "tui-space"
        store.write_json(
            self.current.directory / "captain.json",
            {"terminal_id": "tui-terminal", "generation": "old", "panel": "tui-panel"},
        )

    def stub_native_launch(self):
        self.enterContext(patch.object(launch.hosts.HerdrApp, "rename_tab"))
        self.enterContext(patch.object(launch.hosts.HerdrApp, "label_captain"))
        self.enterContext(patch.object(launch.sys.stdin, "isatty", return_value=True))
        self.enterContext(patch.object(launch, "check_for_update"))
        self.enterContext(patch.object(launch, "prune_sessions"))
        self.enterContext(patch.object(launch, "close_panes_on_exit"))
        self.enterContext(patch.object(launch, "executable", return_value="/bin/pi"))
        prepare = self.enterContext(patch.object(launch, "prepare_launch", return_value=([], {})))
        start = self.enterContext(patch.object(launch.os, "execvpe"))
        args = cli.parser().parse_args(["--agent", "pi", "--session", self.args.session])
        return args, prepare, start

    def test_named_resume_and_picker_allow_a_tui_session_without_live_crew(self):
        self.save_tui_launch()
        for target in ("saved", ""):
            with (
                self.subTest(target=target),
                patch.object(cli, "project_sessions", return_value=[self.row]),
                patch.object(cli, "pick_session", return_value=self.args.session),
                patch.object(cli.sys.stdin, "isatty", return_value=True),
                patch.object(cli.os, "chdir") as chdir,
            ):
                self.args.resume = target
                self.assertEqual(cli.resume_target(self.args), self.project)
                chdir.assert_called_once()
        self.assertEqual(
            sessions.read_session(self.project, self.args.session).meta["workspace"], "tui-space"
        )  # Selecting a session does not publish a new launch.

    def test_session_flag_moves_tui_session_without_reusing_panel_or_server(self):
        self.save_tui_launch()
        crew = {"jack": {"name": "Jack", "status": "dismissed", "herdr": {"name": "cb-test"}}}
        with sessions.crew_meta(self.current.directory) as meta:
            meta["crew"] = crew
        owned = {"endpoint": {"name": "cb-test"}, "workspace": "crew", "generation": "old"}
        store.write_json(self.current.directory / crew_server.RECORD, owned)
        args, prepare, start = self.stub_native_launch()
        with (
            patch.object(launch, "live_agents", return_value=(set(), set())),
            patch.object(crew_server, "start") as server,
            patch.object(crew_server, "close_panel") as close_panel,
        ):
            launch.launch(args, self.pane, self.project)
        start.assert_called_once()
        server.assert_not_called()
        close_panel.assert_not_called()
        self.assertEqual(prepare.call_args.args[0].meta["host"], self.pane["host"])
        moved = sessions.read_session(self.project, args.session, self.pane)
        self.assertEqual(moved.meta["host"], self.pane["host"])
        self.assertEqual(moved.meta["crew"], crew)
        self.assertEqual(moved.meta["checkout"], self.current.meta["checkout"])
        captain = crew_server.launch_record(moved.directory)
        self.assertEqual(captain["host"], self.pane["host"])
        self.assertNotIn("panel", captain)
        self.assertFalse(crew_server.panel_launch(moved.directory))
        self.assertEqual(crew_server.record(moved.directory), owned)

    def test_exited_captain_with_live_app_shell_can_move_to_another_space(self):
        pane = self.other_space()
        store.write_json(
            self.current.directory / "captain.json", {"host": self.pane["host"], "pid": 12345}
        )
        args, _, start = self.stub_native_launch()
        with (
            patch.object(launch.hosts.HerdrApp, "terminal_state", autospec=True) as old_state,
            patch.object(launch.os, "kill") as probe,
        ):
            old_state.return_value = TerminalState(True)
            with self.assertRaisesRegex(CaptainError, "still has a live agent"):
                launch.launch(args, pane, self.project)
            start.assert_not_called()
            probe.side_effect = ProcessLookupError
            launch.launch(args, pane, self.project)
        start.assert_called_once()
        self.assertEqual(probe.call_count, 3)  # Recheck before publishing the new binding.
        probe.assert_called_with(12345, 0)
        self.assertEqual(old_state.call_args.args[1].space, self.pane["workspace_id"])
        self.assertEqual(
            sessions.read_session(self.project, args.session, pane).meta["host"], pane["host"]
        )
        self.assertEqual(
            crew_server.launch_record(self.current.directory)["pid"], launch.os.getpid()
        )

    def test_live_app_shell_without_captain_process_evidence_refuses_move(self):
        args, prepare, start = self.stub_native_launch()
        for pid in (None, True, 0, -1, "12345"):
            with (
                self.subTest(pid=pid),
                patch.object(
                    launch.hosts.HerdrApp, "terminal_state", return_value=TerminalState(True)
                ),
                patch.object(launch.os, "kill") as probe,
            ):
                store.write_json(
                    self.current.directory / "captain.json",
                    {"host": self.pane["host"], "pid": pid},
                )
                with self.assertRaisesRegex(CaptainError, "liveness is unknown"):
                    launch.launch(args, self.other_space(), self.project)
                probe.assert_not_called()
        prepare.assert_not_called()
        start.assert_not_called()

    def test_unknown_captain_process_state_refuses_move(self):
        store.write_json(
            self.current.directory / "captain.json", {"host": self.pane["host"], "pid": 12345}
        )
        args, prepare, start = self.stub_native_launch()
        with (
            patch.object(launch.hosts.HerdrApp, "terminal_state", return_value=TerminalState(True)),
            patch.object(launch.os, "kill", side_effect=PermissionError),
            self.assertRaisesRegex(CaptainError, "liveness is unknown"),
        ):
            launch.launch(args, self.other_space(), self.project)
        prepare.assert_not_called()
        start.assert_not_called()

    def test_finished_app_terminal_can_move_without_captain_pid(self):
        store.write_json(self.current.directory / "captain.json", {"host": self.pane["host"]})
        args, _, start = self.stub_native_launch()
        with patch.object(
            launch.hosts.HerdrApp, "terminal_state", return_value=TerminalState(False)
        ):
            launch.launch(args, self.other_space(), self.project)
        start.assert_called_once()

    def test_failed_app_move_restores_workspace_host_and_captain(self):
        args, _, start = self.stub_native_launch()
        lookup = launch.config.lookup
        for origin in ("app", "tui"):
            if origin == "tui":
                self.save_tui_launch()
            else:
                store.write_json(
                    self.current.directory / "captain.json",
                    {"host": self.pane["host"], "generation": "old"},
                )
            for failure in ("label", "watcher"):
                with self.subTest(origin=origin, failure=failure):
                    before = sessions.read_session(self.project, args.session).meta
                    previous = crew_server.launch_record(self.current.directory)
                    pane = self.other_space()

                    def fail(*args, **kwargs):
                        moved = sessions.read_session(self.project, self.args.session).meta
                        self.assertEqual(moved["workspace"], pane["workspace_id"])
                        self.assertEqual(moved["host"], pane["host"])
                        with sessions.crew_meta(self.current.directory) as meta:
                            meta["rollback_test"] = "preserved"
                        raise OSError("injected launch failure")

                    presentation = SimpleNamespace(
                        owned_crew_server=False,
                        dashboard=None,
                        panel=(lambda *args: {"panel": "new-panel"})
                        if failure == "watcher"
                        else None,
                    )
                    with (
                        patch.object(launch.host_ui, "for_host", return_value=presentation),
                        patch.object(
                            launch.config,
                            "lookup",
                            side_effect=lambda section, key, **kwargs: (
                                True
                                if (section, key) == ("panel", "enabled")
                                else lookup(section, key, **kwargs)
                            ),
                        ),
                        patch.object(launch.app_panel, "end_panel"),
                        patch.object(launch, "live_agents", return_value=(set(), set())),
                        patch.object(
                            launch.hosts.HerdrApp,
                            "terminal_state",
                            return_value=TerminalState(False),
                        ),
                        patch.object(
                            launch.hosts.HerdrApp,
                            "label_captain",
                            side_effect=fail if failure == "label" else None,
                        ),
                        patch.object(
                            launch,
                            "close_panes_on_exit",
                            side_effect=fail if failure == "watcher" else None,
                        ),
                        self.assertRaisesRegex(OSError, "injected launch failure"),
                    ):
                        launch.launch(args, pane, self.project)
                    after = sessions.read_session(self.project, args.session).meta
                    self.assertEqual(after, {**before, "rollback_test": "preserved"})
                    self.assertEqual(crew_server.launch_record(self.current.directory), previous)
        start.assert_not_called()

    def test_moves_with_live_crew_refuse_before_chdir_or_launch_and_name_them(self):
        pane = self.other_space()
        with sessions.crew_meta(self.current.directory) as meta:
            meta["crew"] = {
                "jack": {"name": "Jack"},
                "gibbs": {"name": "Gibbs", "status": "dismissed"},
            }
        with (
            patch.object(cli, "current_pane", return_value=pane),
            patch.object(cli.os, "chdir") as chdir,
            patch.object(launch, "_launch") as start,
        ):
            with self.assertRaisesRegex(CaptainError, r"live crew: Jack\.$"):
                cli.resume_target(self.args)
            with self.assertRaisesRegex(CaptainError, r"live crew: Jack\.$"):
                launch.launch(self.args, pane, self.project)
            chdir.assert_not_called()
            start.assert_not_called()

    def test_move_rechecks_crew_before_publish(self):
        self.save_tui_launch()
        args, prepare, start = self.stub_native_launch()

        def recruit(*args, **kwargs):
            with sessions.crew_meta(self.current.directory) as meta:
                meta["crew"]["gibbs"] = {"name": "Gibbs"}
            return [], {}

        prepare.side_effect = recruit
        with (
            patch.object(launch, "live_agents", return_value=(set(), set())),
            self.assertRaisesRegex(CaptainError, "live crew: Gibbs"),
        ):
            launch.launch(args, self.pane, self.project)
        start.assert_not_called()
        self.assertEqual(crew_server.launch_record(self.current.directory)["generation"], "old")

    def test_live_tui_captain_blocks_move(self):
        self.save_tui_launch()
        args, prepare, start = self.stub_native_launch()
        with (
            patch.object(launch, "live_agents", return_value=({"tui-terminal"}, set())),
            self.assertRaisesRegex(CaptainError, "still has a live agent"),
        ):
            launch.launch(args, self.pane, self.project)
        prepare.assert_not_called()
        start.assert_not_called()
        self.assertEqual(crew_server.launch_record(self.current.directory)["generation"], "old")

    def test_tui_cannot_use_the_app_move_exception(self):
        pane = {key: value for key, value in self.pane.items() if key != "host"}
        with self.assertRaisesRegex(CaptainError, "another Herdr workspace or host"):
            launch.launch(self.args, pane, self.project)

    def test_session_flag_accepts_matching_app(self):
        with (
            patch.object(launch, "_checkout_records", return_value=[]),
            patch.object(launch, "_launch") as start,
        ):
            launch.launch(self.args, self.pane, self.project)
        start.assert_called_once()

    def test_publish_refreshes_captain_binding_without_touching_crew(self):
        with sessions.crew_meta(self.current.directory) as meta:
            meta["crew"] = {"jack": {"host": copy.deepcopy(self.pane["host"])}}
        before = sessions.read_session(self.project, self.args.session).meta
        binding = {**self.pane["host"], "terminal_id": "new", "incarnation": "new"}
        launch._publish_launch(self.current, {"host": binding, "terminal_id": "new"})
        after = sessions.read_session(self.project, self.args.session).meta
        self.assertEqual(after["host"], binding)
        self.assertEqual(after["crew"], before["crew"])
        self.assertEqual(store.read_json(self.current.directory / "captain.json")["host"], binding)

    def test_managed_checkout_refused_before_restore_or_cwd_change(self):
        with sessions.crew_meta(self.current.directory) as meta:
            meta["captain_checkout"] = "managed"
        with (
            patch.object(cli.os, "chdir") as chdir,
            patch.object(launch.captain_worktrees, "directory_lease") as lease,
        ):
            with self.assertRaisesRegex(CaptainError, "Managed captain checkouts"):
                cli.resume_target(self.args)
            with self.assertRaisesRegex(CaptainError, "Managed captain checkouts"):
                launch.launch(self.args, self.pane, self.project)
            chdir.assert_not_called()
            lease.assert_not_called()

    def test_pending_managed_checkout_refused_before_validation(self):
        with (
            patch.object(cli, "find_session", side_effect=CaptainError("missing")),
            patch.object(
                cli.captain_worktrees,
                "inventory",
                return_value=([{"creator_session": "saved"}], []),
            ),
            patch.object(cli.captain_worktrees, "validate") as validate,
            patch.object(cli.os, "chdir") as chdir,
        ):
            with self.assertRaisesRegex(CaptainError, "Managed captain checkouts"):
                cli.resume_target(self.args)
            validate.assert_not_called()
            chdir.assert_not_called()
