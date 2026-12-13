import io
import subprocess
import sys
from contextlib import chdir, redirect_stderr
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock, patch

from captain_barbossa import cli, workspace
from captain_barbossa.commands import launch
from captain_barbossa.foundation import config, crew_server, runtime, sessions, store
from captain_barbossa.foundation.runtime import CaptainError
from tests.home_isolation import SessionCase


class SidePanelLaunchTests(SessionCase):
    def setUp(self):
        super().setUp()
        self.enterContext(chdir(self.project))
        config.settings.cache_clear()
        self.addCleanup(config.settings.cache_clear)
        self.current = sessions.session(self.project, self.pane, create=True)
        self.session_id = self.current.meta["id"]
        self.captain_record = self.current.directory / "captain.json"
        self.overrides = {
            "CAPTAIN_SESSION": self.session_id,
            "CAPTAIN_PROJECT": str(self.project),
            "CAPTAIN_STATE_ROOT": str(store.state_root()),
            "CAPTAIN_TEMP_ROOT": str(store.temp_root()),
        }
        self.native = ["/bin/pi", "--extension", "native-extension"]
        self.enterContext(patch.object(launch, "check_for_update"))
        self.enterContext(patch.object(launch, "prune_sessions"))
        self.enterContext(patch.object(launch, "close_panes_on_exit"))
        self.server = self.enterContext(patch.object(crew_server, "start"))
        self.enterContext(patch.object(launch, "executable", return_value="/bin/pi"))
        self.enterContext(patch.object(launch.sys.stdin, "isatty", return_value=True))
        self.enterContext(patch.object(launch, "session", return_value=self.current))
        self.enterContext(
            patch.object(launch, "prepare_launch", return_value=(self.native, self.overrides))
        )
        self.exec = self.enterContext(patch.object(launch.os, "execvpe"))
        self.herdr = self.enterContext(patch.object(runtime, "herdr", side_effect=self._herdr))
        self.dashboard = Mock()
        self.enterContext(
            patch.dict(
                launch.host_ui.IMPLEMENTATIONS,
                {
                    "herdr-tui": replace(
                        launch.host_ui.for_host("herdr-tui"), dashboard=self.dashboard
                    ),
                },
            )
        )
        self.panel = {"pane_id": "w1:p2", "terminal_id": "panel-terminal"}

    def _herdr(self, *args, **kwargs):
        if args[:2] in (("pane", "split"), ("pane", "get")):
            return {"pane": self.panel}
        return {}

    def configure(self, extra=""):
        path = self.project / config.SETTINGS_PATH
        path.parent.mkdir()
        path.write_text("[panel]\nenabled = true\n" + extra)

    def launch(self):
        args = cli.parser().parse_args(["--agent", "pi"])
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            launch.launch(args, self.pane, self.project)
        return stderr.getvalue()

    def calls(self):
        return [call.args for call in self.herdr.call_args_list]

    def test_app_panel_suppresses_dashboard_without_tui_presentations(self):
        self.configure("\n[dashboard]\nenabled = true\n")
        self.pane["host"] = {
            "host": "herdr-app",
            "endpoint": "/core.sock",
            "app_socket": "/app.sock",
            "terminal_id": "t1",
            "space": "space1",
            "tab": "tab1",
            "pane": "pane1",
        }
        panel = Mock(return_value={"app_panel": {"space": "space1"}})
        board = Mock()
        presentation = replace(launch.host_ui.for_host("herdr-app"), panel=panel, dashboard=board)
        with (
            patch.object(launch.hosts.HerdrApp, "rename_tab"),
            patch.object(launch.hosts.HerdrApp, "label_captain"),
            patch.dict(launch.host_ui.IMPLEMENTATIONS, {"herdr-app": presentation}),
        ):
            notice = self.launch()
        self.assertEqual(notice, "")
        panel.assert_called_once_with(self.pane, self.project, self.overrides)
        board.assert_not_called()
        self.assertEqual(store.read_json(self.captain_record)["app_panel"], {"space": "space1"})
        self.herdr.assert_not_called()
        self.dashboard.assert_not_called()
        self.server.assert_not_called()
        self.exec.assert_called_once()
        self.assertEqual(store.read_json(self.captain_record)["host"], self.pane["host"])

    def test_app_cannot_resume_tui_session_before_native_or_tui_launch(self):
        self.pane["host"] = {"host": "herdr-app"}
        args = cli.parser().parse_args(["--agent", "pi", "--session", self.session_id])
        with self.assertRaisesRegex(CaptainError, "another Herdr workspace or host"):
            launch.launch(args, self.pane, self.project)
        self.herdr.assert_not_called()
        self.exec.assert_not_called()

    def test_defaults_leave_the_native_captain_alone(self):
        self.assertEqual(self.launch(), "")
        self.assertEqual(self.calls(), [("tab", "rename", "w1:t1", "Captain Barbossa")])
        self.assertNotIn("panel", store.read_json(self.captain_record))
        self.exec.assert_called_once()
        self.server.assert_not_called()

    def test_enabled_splits_right_without_stealing_focus_or_wrapping_the_native_cli(self):
        self.configure("\n[dashboard]\nenabled = true\n")
        self.assertEqual(self.launch(), "")
        generation = store.read_json(self.captain_record)["generation"]
        self.server.assert_called_once_with(self.current.directory, self.project, generation)
        splits = [call for call in self.calls() if call[:2] == ("pane", "split")]
        self.assertEqual(len(splits), 1)
        split = splits[0]
        self.assertEqual(split[split.index("--pane") + 1], self.pane["pane_id"])
        self.assertEqual(split[split.index("--direction") + 1], "right")
        self.assertIn("--no-focus", split)
        self.assertIn(f"CAPTAIN_SESSION={self.session_id}", split)
        self.assertIn(f"CAPTAIN_PANEL_PYTHON={sys.executable}", split)
        self.assertIn(
            ("pane", "run", "w1:p2", '"$CAPTAIN_PANEL_PYTHON" -I -m captain_barbossa panel'),
            self.calls(),
        )
        self.dashboard.assert_not_called()
        self.exec.assert_called_once()
        self.assertEqual(self.exec.call_args.args[:2], ("/bin/pi", self.native))
        record = store.read_json(self.captain_record)
        self.assertEqual(record["panel"], "w1:p2")
        self.assertEqual(record["panel_terminal_id"], "panel-terminal")
        self.assertEqual(record["pane"], self.pane["pane_id"])

    def test_panel_ratio_uses_layered_configuration(self):
        self.configure("ratio = 0.6\n")
        self.launch()
        split = next(call for call in self.calls() if call[:2] == ("pane", "split"))
        self.assertEqual(split[split.index("--ratio") + 1], "0.6")

    def test_panel_start_failure_refuses_launch_and_rolls_back(self):
        self.configure()
        finish = self.enterContext(patch.object(crew_server, "finish"))

        def fail(*args, **kwargs):
            if args[:2] == ("pane", "run"):
                raise CaptainError("pane unavailable")
            return self._herdr(*args, **kwargs)

        self.herdr.side_effect = fail
        with self.assertRaisesRegex(CaptainError, r"pane unavailable.*\[panel\] enabled = false"):
            self.launch()
        self.assertIn(("pane", "close", "w1:p2"), self.calls())
        finish.assert_called_once()
        self.assertTrue(finish.call_args.kwargs["exiting"])
        self.assertFalse(self.captain_record.exists())
        self.exec.assert_not_called()

    def test_failed_captain_record_write_rolls_back_new_resources(self):
        self.configure()
        finish = self.enterContext(patch.object(crew_server, "finish"))
        self.enterContext(patch.object(launch, "write_json", side_effect=OSError("disk full")))
        with self.assertRaisesRegex(OSError, "disk full"):
            self.launch()
        self.assertIn(("pane", "close", "w1:p2"), self.calls())
        finish.assert_called_once()
        self.exec.assert_not_called()

    def test_panel_identity_is_resolved_when_split_omits_terminal_id(self):
        self.configure()

        def respond(*args, **kwargs):
            if args[:2] == ("pane", "split"):
                return {"pane": {"pane_id": "w1:p2"}}
            if args[:2] == ("pane", "get"):
                return {"pane": {**self.panel, "workspace_id": "w1", "tab_id": "w1:t1"}}
            return {}

        self.herdr.side_effect = respond
        self.launch()
        self.assertIn(("pane", "get", "w1:p2"), self.calls())
        self.assertEqual(
            store.read_json(self.captain_record)["panel_terminal_id"], "panel-terminal"
        )

    def exit(self, generation):
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            launch.close_session_panes(self.session_id, self.project, generation)
        return stderr.getvalue()

    def seed_server(self, generation, crew=None):
        store.write_json(
            self.current.directory / "crew-server.json",
            {
                "endpoint": {"name": "cb-test"},
                "workspace": "w1",
                "exited": False,
                "generation": generation,
            },
        )
        if crew:
            with sessions.crew_meta(self.current.directory) as meta:
                meta["crew"] = crew

    def test_exit_closes_only_the_recorded_panel_terminal(self):
        self.configure()
        self.launch()
        generation = store.read_json(self.captain_record)["generation"]
        self.herdr.reset_mock()
        self.exit(generation)
        self.assertEqual(self.calls(), [("pane", "get", "w1:p2"), ("pane", "close", "w1:p2")])
        self.herdr.reset_mock()
        self.panel["terminal_id"] = "replacement-terminal"
        self.exit(generation)
        self.assertEqual(self.calls(), [("pane", "get", "w1:p2")])

    def test_old_exit_watcher_cannot_clean_up_resumed_launch(self):
        self.configure()
        self.launch()
        old = store.read_json(self.captain_record)["generation"]
        self.launch()
        new = store.read_json(self.captain_record)["generation"]
        self.seed_server(new)
        self.herdr.reset_mock()
        self.exit(old)
        self.assertEqual(self.calls(), [])
        self.assertFalse(crew_server.record(self.current.directory)["exited"])
        self.exit(new)
        self.assertIn(("pane", "close", "w1:p2"), self.calls())
        self.assertTrue(crew_server.record(self.current.directory)["exited"])

    def test_relaunch_closes_the_recorded_panel_only_after_the_new_one_started(self):
        self.configure()
        self.launch()
        self.panel = {"pane_id": "w1:p3", "terminal_id": "new-terminal"}
        self.herdr.reset_mock()
        self.herdr.side_effect = lambda *args, **kwargs: (
            {"pane": {"pane_id": "w1:p2", "terminal_id": "panel-terminal"}}
            if args[:3] == ("pane", "get", "w1:p2")
            else self._herdr(*args, **kwargs)
        )
        self.launch()
        calls = self.calls()
        run = next(i for i, call in enumerate(calls) if call[:2] == ("pane", "run"))
        self.assertEqual(calls[run + 1 :], [("pane", "get", "w1:p2"), ("pane", "close", "w1:p2")])
        self.assertEqual(store.read_json(self.captain_record)["panel"], "w1:p3")

    def test_failed_relaunch_keeps_the_old_panel_and_its_record(self):
        self.configure()
        self.launch()
        old = store.read_json(self.captain_record)
        self.enterContext(patch.object(crew_server, "finish"))
        self.server.side_effect = CaptainError("server down")
        self.herdr.reset_mock()
        with self.assertRaisesRegex(CaptainError, "server down"):
            self.launch()
        self.assertNotIn(("pane", "close", "w1:p2"), self.calls())
        self.assertEqual(store.read_json(self.captain_record), old)

    def test_resume_without_panel_keeps_a_panel_still_fronting_server_crew(self):
        self.configure()
        self.launch()
        old = store.read_json(self.captain_record)
        self.seed_server(old["generation"])
        (self.project / config.SETTINGS_PATH).write_text("[panel]\nenabled = false\n")
        config.settings.cache_clear()
        self.herdr.reset_mock()
        self.launch()
        record = store.read_json(self.captain_record)
        self.assertNotEqual(record["generation"], old["generation"])
        self.assertEqual(
            (record["panel"], record["panel_terminal_id"]), ("w1:p2", "panel-terminal")
        )
        self.assertNotIn(("pane", "close", "w1:p2"), self.calls())
        self.assertFalse(crew_server.panel_launch(self.current.directory))

    def test_resume_without_panel_closes_a_panel_whose_server_is_gone(self):
        self.configure()
        self.launch()
        (self.project / config.SETTINGS_PATH).write_text("[panel]\nenabled = false\n")
        config.settings.cache_clear()
        self.herdr.reset_mock()
        self.launch()
        self.assertIn(("pane", "close", "w1:p2"), self.calls())
        self.assertNotIn("panel", store.read_json(self.captain_record))

    def test_panel_without_terminal_identity_refuses_launch(self):
        self.configure()
        self.enterContext(patch.object(crew_server, "finish"))

        def respond(*args, **kwargs):
            if args[:2] == ("pane", "split"):
                return {"pane": {"pane_id": "w1:p2"}}
            if args[:2] == ("pane", "get"):
                return {"pane": {"pane_id": "w1:p2", "workspace_id": "w1", "tab_id": "w1:t1"}}
            return {}

        self.herdr.side_effect = respond
        with self.assertRaisesRegex(CaptainError, "no terminal identity"):
            self.launch()
        self.assertIn(("pane", "close", "w1:p2"), self.calls())
        self.assertNotIn("run", [call[1] for call in self.calls()])
        self.exec.assert_not_called()

    def test_exit_finishes_panel_and_server_even_when_crew_cleanup_raises(self):
        self.configure()
        self.launch()
        generation = store.read_json(self.captain_record)["generation"]
        self.seed_server(generation)
        finish = self.enterContext(patch.object(crew_server, "finish"))
        self.enterContext(
            patch.object(launch, "_close_crew_panes", side_effect=RuntimeError("collect broke"))
        )
        self.herdr.reset_mock()
        with self.assertRaisesRegex(RuntimeError, "collect broke"):
            self.exit(generation)
        self.assertIn(("pane", "close", "w1:p2"), self.calls())
        finish.assert_called_once()
        self.assertTrue(finish.call_args.kwargs["exiting"])

    def test_kept_crew_keep_panel_after_captain_exit(self):
        self.configure()
        self.launch()
        generation = store.read_json(self.captain_record)["generation"]
        self.seed_server(
            generation,
            {"jack": {"name": "Jack", "herdr": {"name": "cb-test"}, "status": "cleanup_pending"}},
        )
        self.herdr.reset_mock()
        message = self.exit(generation)
        self.assertIn("kept the side panel open for crew still on the crew server: Jack.", message)
        self.assertEqual(self.calls(), [])
        self.assertTrue(crew_server.record(self.current.directory)["exited"])
        self.assertFalse(crew_server.record(self.current.directory).get("deleted"))

    def test_panel_command_resolves_the_session_and_does_not_drain_crew_mail(self):
        main = Mock(return_value=7)
        with (
            patch.object(workspace, "panel", SimpleNamespace(main=main), create=True),
            patch.object(cli, "current_pane", return_value=self.pane),
            patch.object(cli, "pump_mail") as pump,
        ):
            status = cli.main(["--session", self.session_id, "panel"])
        self.assertEqual(status, 7)
        main.assert_called_once_with(self.current)
        pump.assert_not_called()


class DetachedServerTests(SessionCase):
    def setUp(self):
        super().setUp()
        self.current = sessions.session(self.project, self.pane, create=True)
        self.endpoint = {"name": "cb-test"}
        self.owner = Mock()
        self.owner.poll.return_value = None
        self.running = True
        self.status = None
        self.calls = []
        self.path = self.current.directory / "crew-server.json"
        self.herdr = self.enterContext(patch.object(runtime, "herdr", side_effect=self.respond))

    def respond(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        if kwargs.get("background"):
            return self.owner
        match args[:2]:
            case ("workspace", "create"):
                return {"workspace": {"workspace_id": "w1"}}
            case ("status", "server"):
                if self.status:
                    return self.status()
                return {
                    "status": "running" if self.running else "not_running",
                    "running": self.running,
                }
            case ("session", "stop"):
                self.running = False
            case ("session", "delete"):
                return {"deleted": True}
        return {}

    def seed(self, **extra):
        store.write_json(
            self.path, {"endpoint": self.endpoint, "workspace": "w1", "exited": False, **extra}
        )

    def verbs(self):
        return [args[:2] for args, _ in self.calls]

    def test_start_owns_short_named_server_and_waits_for_api_before_workspace(self):
        owned = crew_server.start(self.current.directory, self.project)
        self.assertLessEqual(len(owned["endpoint"]["name"]), 15)
        self.assertEqual(owned["workspace"], "w1")
        self.assertEqual(
            [args[:2] for args, _ in self.calls],
            [("server",), ("workspace", "list"), ("workspace", "create")],
        )
        self.assertTrue(all(kw["endpoint"] == owned["endpoint"] for _, kw in self.calls))
        self.assertTrue(self.calls[0][1]["background"])

    def test_exit_keeps_unlanded_or_failed_crew_then_last_retirement_stops_and_deletes(self):
        self.seed()
        self.current.meta["crew"] = {"jack": {"herdr": self.endpoint, "status": "cleanup_pending"}}
        crew_server.finish(self.current, exiting=True)
        self.herdr.assert_not_called()
        self.assertTrue(crew_server.record(self.current.directory)["exited"])
        crew_server.finish(self.current, retired="jack")
        self.assertEqual(
            self.verbs(),
            [
                ("status", "server"),
                ("session", "stop"),
                ("status", "server"),
                ("session", "delete"),
            ],
        )
        self.assertTrue(crew_server.record(self.current.directory)["deleted"])

    def test_last_dismissal_during_captain_launch_keeps_server(self):
        self.seed()
        crew_server.finish(self.current, retired="jack")
        self.herdr.assert_not_called()

    def test_start_failure_cleans_only_owned_name(self):
        self.owner.poll.return_value = 1
        with self.assertRaisesRegex(CaptainError, "exited before readiness"):
            crew_server.start(self.current.directory, self.project)
        owned = crew_server.record(self.current.directory)
        self.assertTrue(owned["deleted"])
        self.assertIn(
            (("session", "stop", owned["endpoint"]["name"], "--json"), {"envelope": False}),
            self.calls,
        )

    def test_resume_replaces_confirmed_dead_owned_server(self):
        self.seed(exited=True)
        self.running = False
        owned = crew_server.start(self.current.directory, self.project)
        self.assertNotEqual(owned["endpoint"], self.endpoint)
        self.assertEqual(owned["workspace"], "w1")
        self.assertIn((("session", "delete", "cb-test", "--json"), {"envelope": False}), self.calls)
        self.assertNotIn(("session", "stop"), self.verbs())
        self.assertEqual(crew_server.recruitable(self.current.directory), owned)

    def test_resume_rejects_ambiguous_server_failure(self):
        failures = {
            "timeout": subprocess.TimeoutExpired("herdr", 15),
            "permission": PermissionError("socket denied"),
            "error": CaptainError("Herdr failed."),
            "malformed": None,
        }
        for label, failure in failures.items():
            with self.subTest(label):
                self.seed()
                self.calls.clear()

                def status(failure=failure):
                    if failure is None:
                        return {"status": "unknown"}
                    raise failure

                self.status = status
                with self.assertRaises((CaptainError, OSError, subprocess.TimeoutExpired)):
                    crew_server.start(self.current.directory, self.project)
                self.assertEqual(self.verbs(), [("status", "server")])
                self.assertEqual(
                    crew_server.record(self.current.directory)["endpoint"], self.endpoint
                )

    def test_incomplete_server_record_is_not_recruitable(self):
        store.write_json(self.path, {"endpoint": self.endpoint, "exited": False})
        self.assertEqual(crew_server.recruitable(self.current.directory), {})
        owned = crew_server.start(self.current.directory, self.project)
        self.assertIn((("session", "stop", "cb-test", "--json"), {"envelope": False}), self.calls)
        self.assertEqual(crew_server.recruitable(self.current.directory), owned)

    def test_cleanup_failure_does_not_mask_startup_error(self):
        self.owner.poll.return_value = 1

        def respond(*args, **kwargs):
            if args[:2] == ("session", "stop"):
                raise CaptainError("stop failed")
            return self.respond(*args, **kwargs)

        self.herdr.side_effect = respond
        with self.assertRaisesRegex(CaptainError, "exited before readiness"):
            crew_server.start(self.current.directory, self.project)
        self.owner.wait.assert_called_once()
        owned = crew_server.record(self.current.directory)
        self.assertNotIn("deleted", owned)
        self.assertEqual(crew_server.recruitable(self.current.directory), {})

    def test_startup_spawn_failure_cleans_owned_record(self):
        def respond(*args, **kwargs):
            if kwargs.get("background"):
                raise OSError("no herdr")
            return self.respond(*args, **kwargs)

        self.herdr.side_effect = respond
        self.running = False
        with self.assertRaisesRegex(OSError, "no herdr"):
            crew_server.start(self.current.directory, self.project)
        self.assertTrue(crew_server.record(self.current.directory)["deleted"])

    def test_stop_accepts_already_stopped_owned_server(self):
        self.seed()
        self.running = False
        crew_server.finish(self.current, exiting=True)
        self.assertEqual(self.verbs(), [("status", "server"), ("session", "delete")])
        self.assertTrue(crew_server.record(self.current.directory)["deleted"])

    def test_stop_accepts_server_that_stops_before_its_stop_request(self):
        self.seed()

        def respond(*args, **kwargs):
            if args[:2] == ("session", "stop"):
                self.running = False
                raise CaptainError("session is not running")
            return self.respond(*args, **kwargs)

        self.herdr.side_effect = respond
        crew_server.stop(self.current.directory)
        self.assertTrue(crew_server.record(self.current.directory)["deleted"])

    def test_unready_server_process_group_is_killed(self):
        self.owner.pid = 4321

        def respond(*args, **kwargs):
            if args[:2] == ("workspace", "list"):
                raise CaptainError("socket not ready")
            return self.respond(*args, **kwargs)

        self.herdr.side_effect = respond
        self.running = False
        with (
            patch.object(crew_server.time, "monotonic", side_effect=[0, 100]),
            patch.object(crew_server.os, "killpg") as killpg,
            self.assertRaisesRegex(CaptainError, "did not become ready"),
        ):
            crew_server.start(self.current.directory, self.project)
        killpg.assert_called_once_with(4321, crew_server.signal.SIGKILL)
        self.assertTrue(crew_server.record(self.current.directory)["deleted"])

    def test_ready_server_failure_is_stopped_not_killed(self):
        def respond(*args, **kwargs):
            if args[:2] == ("workspace", "create"):
                raise CaptainError("no workspace")
            return self.respond(*args, **kwargs)

        self.herdr.side_effect = respond
        with (
            patch.object(crew_server.os, "killpg") as killpg,
            self.assertRaisesRegex(CaptainError, "no workspace"),
        ):
            crew_server.start(self.current.directory, self.project)
        killpg.assert_not_called()
        self.assertIn(("session", "stop"), self.verbs())

    def test_stop_treats_missing_herdr_session_as_deleted(self):
        self.seed()
        self.running = False

        def respond(*args, **kwargs):
            if args[:2] == ("session", "delete"):
                raise CaptainError("Herdr: session not found: cb-test")
            return self.respond(*args, **kwargs)

        self.herdr.side_effect = respond
        crew_server.stop(self.current.directory)
        self.assertTrue(crew_server.record(self.current.directory)["deleted"])
        self.herdr.side_effect = self.respond
        owned = crew_server.start(self.current.directory, self.project)
        self.assertNotEqual(owned["endpoint"], self.endpoint)

    def test_reused_server_keeps_a_workspace_that_still_exists(self):
        self.seed(exited=True)

        def respond(*args, **kwargs):
            if args[:2] == ("workspace", "list"):
                return {"workspaces": [{"workspace_id": "w1"}]}
            return self.respond(*args, **kwargs)

        self.herdr.side_effect = respond
        owned = crew_server.start(self.current.directory, self.project, "g2")
        self.assertEqual((owned["endpoint"], owned["workspace"]), (self.endpoint, "w1"))
        self.assertNotIn(("workspace", "create"), self.verbs())
        self.assertEqual(owned["generation"], "g2")

    def test_reused_server_replaces_a_closed_workspace(self):
        self.seed(exited=True)

        def respond(*args, **kwargs):
            if args[:2] == ("workspace", "list"):
                return {"workspaces": [{"workspace_id": "w7"}]}
            if args[:2] == ("workspace", "create"):
                return {"workspace": {"workspace_id": "w8"}}
            return self.respond(*args, **kwargs)

        self.herdr.side_effect = respond
        owned = crew_server.start(self.current.directory, self.project)
        self.assertEqual((owned["endpoint"], owned["workspace"]), (self.endpoint, "w8"))
        self.assertEqual(crew_server.recruitable(self.current.directory), owned)
        self.assertNotIn(("session", "stop"), self.verbs())

    def test_stop_keeps_record_until_deletion_is_confirmed(self):
        self.seed()
        self.running = False

        def respond(*args, **kwargs):
            if args[:2] == ("session", "delete"):
                return {"deleted": False}
            return self.respond(*args, **kwargs)

        self.herdr.side_effect = respond
        with self.assertRaisesRegex(CaptainError, "not deleted"):
            crew_server.stop(self.current.directory)
        self.assertNotIn("deleted", crew_server.record(self.current.directory))

    def test_invalid_server_record_fails_without_side_effects(self):
        records = {
            "list": [],
            "no endpoint": {"workspace": "w1"},
            "option name": {"endpoint": {"name": "--help"}},
            "foreign name": {"endpoint": {"name": "default"}},
            "flag": {"endpoint": self.endpoint, "exited": "no"},
            "workspace": {"endpoint": self.endpoint, "workspace": 3},
            "oversize": {"endpoint": self.endpoint, "pad": "x" * 8192},
        }
        for label, data in records.items():
            with self.subTest(label):
                store.write_json(self.path, data)
                before = self.path.read_bytes()
                for action in (
                    lambda: crew_server.start(self.current.directory, self.project),
                    lambda: crew_server.stop(self.current.directory),
                    lambda: crew_server.recruitable(self.current.directory),
                ):
                    with self.assertRaises(CaptainError):
                        action()
                self.herdr.assert_not_called()
                self.assertEqual(self.path.read_bytes(), before)
