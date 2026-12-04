import io
import sys
from contextlib import chdir, redirect_stderr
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
        self.dashboard = self.enterContext(patch.object(launch, "start_dashboard"))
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

    def test_defaults_leave_the_native_captain_alone(self):
        self.assertEqual(self.launch(), "")
        self.assertEqual(self.calls(), [("tab", "rename", "w1:t1", "Captain Barbossa")])
        self.assertNotIn("panel", store.read_json(self.captain_record))
        self.exec.assert_called_once()
        self.server.assert_not_called()

    def test_enabled_splits_right_without_stealing_focus_or_wrapping_the_native_cli(self):
        self.configure("\n[dashboard]\nenabled = true\n")
        self.assertEqual(self.launch(), "")
        self.server.assert_called_once_with(self.current.directory, self.project)
        splits = [call for call in self.calls() if call[:2] == ("pane", "split")]
        self.assertEqual(len(splits), 1)
        split = splits[0]
        self.assertEqual(split[split.index("--pane") + 1], self.pane["pane_id"])
        self.assertEqual(split[split.index("--direction") + 1], "right")
        self.assertIn("--no-focus", split)
        self.assertIn(f"CAPTAIN_SESSION={self.session_id}", split)
        self.assertIn(f"CAPTAIN_PANEL_PYTHON={sys.executable}", split)
        self.assertIn(
            ("pane", "run", "w1:p2", '"$CAPTAIN_PANEL_PYTHON" -m captain_barbossa panel'),
            self.calls(),
        )
        self.dashboard.assert_not_called()
        self.exec.assert_called_once()
        self.assertEqual(self.exec.call_args.args[:2], ("/bin/pi", self.native))
        record = store.read_json(self.captain_record)
        self.assertEqual(record["panel"], "w1:p2")
        self.assertEqual(record["panel_terminal_id"], "panel-terminal")
        self.assertEqual(record["pane"], self.pane["pane_id"])

    def test_panel_start_failure_rolls_back_the_split_and_still_launches(self):
        self.configure()

        def fail(*args, **kwargs):
            if args[:2] == ("pane", "run"):
                raise CaptainError("pane unavailable")
            return self._herdr(*args, **kwargs)

        self.herdr.side_effect = fail
        self.assertIn("captain: no side panel: pane unavailable", self.launch())
        self.assertIn(("pane", "close", "w1:p2"), self.calls())
        self.assertNotIn("panel", store.read_json(self.captain_record))
        self.exec.assert_called_once()

    def test_exit_closes_only_the_recorded_panel_terminal(self):
        self.configure()
        self.launch()
        self.herdr.reset_mock()
        launch.close_session_panes(self.session_id, self.project)
        self.assertEqual(self.calls(), [("pane", "get", "w1:p2"), ("pane", "close", "w1:p2")])
        self.herdr.reset_mock()
        self.panel["terminal_id"] = "replacement-terminal"
        launch.close_session_panes(self.session_id, self.project)
        self.assertEqual(self.calls(), [("pane", "get", "w1:p2")])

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
        self.calls = []
        self.herdr = self.enterContext(patch.object(runtime, "herdr", side_effect=self.respond))

    def respond(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        if kwargs.get("background"):
            return self.owner
        if args[:2] == ("workspace", "create"):
            return {"workspace": {"workspace_id": "w1"}}
        return {}

    def seed(self, **extra):
        store.write_json(
            self.current.directory / "crew-server.json",
            {"endpoint": self.endpoint, "workspace": "w1", "exited": False, **extra},
        )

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
            [args[:2] for args, _ in self.calls],
            [("session", "stop"), ("status", "server"), ("session", "delete")],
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
