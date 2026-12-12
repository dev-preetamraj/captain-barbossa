"""Registered terminal and presentation strategies are reached by real callers."""

import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from captain_barbossa import cli
from captain_barbossa.commands import agents, launch
from captain_barbossa.foundation import hosts
from captain_barbossa.foundation.host import Capabilities, TerminalIdentity
from captain_barbossa.foundation.runtime import CaptainError
from captain_barbossa.foundation.sessions import Session
from captain_barbossa.workspace import host_ui
from captain_barbossa.workspace.placement import Placement


class ThirdHost:
    name = "third"
    capabilities = Capabilities(splits=True)
    splits = []

    def split_terminal(self, parent, **options):
        self.splits.append((parent, options))
        return replace(parent, terminal_id="child-terminal", pane="child")


class HostPlugAndPlayTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.current = Session(self.root, {"id": "session", "crew": {}})
        self.terminal = TerminalIdentity("third", "endpoint", "terminal", "space", "tab", "pane")
        self.pane = {
            "workspace_id": "space",
            "tab_id": "tab",
            "pane_id": "pane",
            "terminal_id": "terminal",
            "host": hosts.binding(ThirdHost(), self.terminal),
        }
        ThirdHost.splits = []
        self.enter(mock.patch.dict(hosts.REGISTRY, third=ThirdHost))
        self.enter(mock.patch.dict(os.environ, {}, clear=True))
        self.herdr = self.enter(mock.patch.object(agents.runtime, "herdr"))

    def enter(self, patch):
        result = patch.start()
        self.addCleanup(patch.stop)
        return result

    def test_split_capable_third_host_resolves_and_opens_through_strategy(self):
        args = cli.parser().parse_args(
            [
                "crew",
                "--task",
                "work",
                "--placement",
                "pane",
                "--split-pane",
                "pane",
                "--direction",
                "vertical",
            ]
        )
        with mock.patch(
            "captain_barbossa.workspace.placement.launch_choices",
            return_value=("pi", None, {}),
        ):
            recruitment = Placement(self.pane, self.current).resolve(args, self.root)
        created, pane, tab = agents.open_pane(
            self.pane, self.current, None, recruitment, self.root, "Will", ["--env", "A=b=c"]
        )
        self.assertEqual((pane, tab), ("child", "tab"))
        self.assertEqual(created["pane"]["host"]["terminal_id"], "child-terminal")
        self.assertEqual(
            ThirdHost.splits,
            [
                (
                    self.terminal,
                    {
                        "pane": "pane",
                        "direction": "right",
                        "cwd": self.root,
                        "env": {"A": "b=c"},
                    },
                )
            ],
        )
        self.herdr.assert_not_called()

    def test_saved_incarnation_round_trips_without_replacing_missing_evidence(self):
        terminal = replace(self.terminal, incarnation={"generation": "original"})
        saved = hosts.binding(ThirdHost(), terminal)
        self.assertEqual(hosts.restore({"host": saved})[1], terminal)
        del saved["incarnation"]
        self.assertIsNone(hosts.restore({"host": saved})[1].incarnation)

    def prepare_launch(self, presentation):
        self.enter(mock.patch.dict(host_ui.IMPLEMENTATIONS, third=presentation))
        for name, value in {
            "check_for_update": None,
            "choose": "pi",
            "executable": "/bin/pi",
            "session": self.current,
            "prune_sessions": None,
            "prepare_launch": (["pi"], {}),
            "close_panes_on_exit": None,
        }.items():
            self.enter(mock.patch.object(launch, name, return_value=value))
        self.enter(mock.patch.object(launch.sys.stdin, "isatty", return_value=True))
        self.enter(mock.patch.object(launch.config, "text", return_value=None))
        self.enter(mock.patch.object(launch.config, "lookup", return_value=True))
        self.enter(mock.patch.object(launch.config, "flag", return_value=True))
        self.enter(mock.patch.object(launch.crew_server, "launch_record", return_value={}))
        self.server = self.enter(mock.patch.object(launch.crew_server, "start"))
        self.publish = self.enter(mock.patch.object(launch, "_publish_launch"))
        self.enter(mock.patch.object(launch.worktree_launch, "launched"))
        self.enter(mock.patch.object(launch.os, "execvpe"))
        return cli.parser().parse_args(["--agent", "pi"])

    def test_non_tui_panel_does_not_start_tui_crew_server(self):
        panel = mock.Mock(return_value={"panel": "panel", "panel_terminal_id": "panel-t"})
        args = self.prepare_launch(host_ui.Presentation(panel=panel))
        launch._launch(args, self.pane, self.root)
        panel.assert_called_once_with(self.pane, self.root, {})
        self.server.assert_not_called()
        self.herdr.assert_not_called()
        self.assertEqual(self.publish.call_args.args[1]["panel"], "panel")

    def test_non_tui_panel_rollback_uses_registered_cleanup(self):
        panel = mock.Mock(return_value={"panel": "panel", "panel_terminal_id": "panel-t"})
        close = mock.Mock()
        args = self.prepare_launch(host_ui.Presentation(panel=panel, close_panel=close))
        self.publish.side_effect = CaptainError("publish failed")
        with self.assertRaisesRegex(CaptainError, "publish failed"):
            launch._launch(args, self.pane, self.root)
        close.assert_called_once_with(panel.return_value)
        self.server.assert_not_called()
        self.herdr.assert_not_called()

    def test_non_tui_dashboard_starts_through_launch(self):
        dashboard = mock.Mock(return_value="dashboard")
        args = self.prepare_launch(host_ui.Presentation(dashboard=dashboard))
        launch._launch(args, self.pane, self.root)
        dashboard.assert_called_once_with(self.current, self.pane, self.root)
        self.assertEqual(self.publish.call_args.args[1]["dashboard"], "dashboard")
        self.server.assert_not_called()
        self.herdr.assert_not_called()

    def test_dashboard_command_dispatches_registered_runner(self):
        runner = mock.Mock()
        self.enter(
            mock.patch.dict(
                host_ui.IMPLEMENTATIONS, third=host_ui.Presentation(dashboard_runner=runner)
            )
        )
        self.enter(mock.patch.object(cli, "current_pane", return_value=self.pane))
        self.enter(mock.patch.object(cli, "active_project", return_value=self.root))
        self.enter(mock.patch.object(cli, "pump_mail"))
        self.assertEqual(cli.main(["dashboard"]), 0)
        self.assertEqual(runner.call_args.args[1:], (self.pane, self.root))
        self.herdr.assert_not_called()
