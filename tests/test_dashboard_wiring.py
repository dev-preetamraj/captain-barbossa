import contextlib
import io
import json
import os
import shlex
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from captain_barbossa import cli
from captain_barbossa.commands import agents, launch
from captain_barbossa.foundation import hosts, runtime, sessions, store
from captain_barbossa.foundation.herdr_app import HerdrApp
from captain_barbossa.foundation.host import TerminalIdentity
from captain_barbossa.foundation.runtime import CaptainError
from captain_barbossa.foundation.sessions import Session
from captain_barbossa.native.pane import Pane
from captain_barbossa.workspace import dashboard
from captain_barbossa.workspace.placement import Placement
from tests.home_isolation import HERDR, SessionCase, pane_transport

PANE = {
    "workspace_id": "w1",
    "tab_id": "w1:t1",
    "pane_id": "w1:p1",
    "terminal_id": "captain-terminal",
}


class LaunchHarness(SessionCase):
    """A captain launch with Herdr, the native CLI and the clock all stubbed out."""

    def setUp(self):
        super().setUp()
        pane_transport(self)
        self.enterContext(patch.dict(os.environ, HERDR))
        os.environ.pop("CAPTAIN_SESSION", None)
        self.calls = []
        self.splits = 0
        self.enterContext(patch.object(runtime, "herdr", self._herdr))
        self.enterContext(patch.object(launch, "check_for_update", lambda: None))
        self.enterContext(patch.object(agents.instructions, "agent_instructions", return_value="x"))
        self.enterContext(patch.object(agents.sys.stdin, "isatty", lambda: True))
        self.execs = []
        self.enterContext(
            patch.object(launch.os, "execvpe", lambda b, c, e: self.execs.append((b, c, e)))
        )
        for module in (agents, launch):
            self.enterContext(patch.object(module, "executable", lambda name: f"/bin/{name}"))
        # This harness exists to test the dashboard pane, so opt in to [dashboard] enabled.
        original_flag = agents.config.flag
        self.enterContext(
            patch.object(
                agents.config,
                "flag",
                lambda *names: True if names == ("dashboard", "enabled") else original_flag(*names),
            )
        )

    def _herdr(self, *args, **kwargs):
        self.calls.append(args)
        if args[:2] == ("pane", "split"):
            # The dashboard splits first, so it is always w1:p2; crew take later ids.
            self.splits += 1
            return {
                "pane": {
                    "pane_id": f"w1:p{self.splits + 1}",
                    "tab_id": "w1:t1",
                    "terminal_id": f"crew-terminal-{self.splits + 1}",
                }
            }
        if args[:2] == ("tab", "create"):
            return {
                "root_pane": {
                    "pane_id": "w1:p9",
                    "tab_id": "w1:t2",
                    "terminal_id": "crew-terminal-9",
                },
                "tab_id": "w1:t2",
            }
        # create_crew's shell_ready_for_input polls a raw `pane read`, which needs text.
        if args[:2] == ("pane", "read"):
            return "~/project $ "
        return {}

    def launch(self, argv=(), pane=PANE):
        args = cli.parser().parse_args(list(argv))
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            launch.launch(args, pane, self.project)
        return stderr.getvalue()

    def split_call(self):
        return next((c for c in self.calls if c[:2] == ("pane", "split")), None)

    def session_dir(self):
        _, _, env = self.execs[0]
        return sessions.session(self.project, PANE, env["CAPTAIN_SESSION"]).directory


class DashboardWiringTests(LaunchHarness):
    def test_launch_splits_a_dashboard_pane_and_still_execs(self):
        self.launch(["--agent", "claude"])
        split = self.split_call()
        self.assertIsNotNone(split)
        self.assertEqual(split[split.index("--pane") + 1], "w1:p1")
        self.assertEqual(split[split.index("--direction") + 1], "down")
        self.assertIn("--no-focus", split)
        self.assertEqual([binary for binary, _, _ in self.execs], ["/bin/claude"])

    def test_dashboard_pane_is_short_not_half_the_screen(self):
        self.launch(["--agent", "claude"])
        split = self.split_call()
        ratio = float(split[split.index("--ratio") + 1])
        # Ratio is what the captain keeps, so the dashboard gets the small remainder.
        self.assertGreaterEqual(ratio, 0.7)
        self.assertLess(ratio, 1.0)

    def test_dashboard_pane_runs_captain_dashboard(self):
        self.launch(["--agent", "claude"])
        run = next(c for c in self.calls if c[:2] == ("pane", "run"))
        self.assertEqual(run[2], "w1:p2")
        launcher = next(
            arg.split("=", 1)[1]
            for arg in self.split_call()
            if arg.startswith("CAPTAIN_DASHBOARD_LAUNCHER=")
        )
        # The path travels as an env var so a quote in it cannot inject shell.
        self.assertEqual(run[3], '/bin/sh "$CAPTAIN_DASHBOARD_LAUNCHER"')
        script = Path(launcher).read_text(encoding="utf-8")
        self.assertIn("-m captain_barbossa", script)
        self.assertIn("dashboard", script.split())
        self.assertIn("--session", script.split())

    def test_no_dashboard_skips_the_split(self):
        self.launch(["--agent", "claude", "--no-dashboard"])
        self.assertIsNone(self.split_call())
        self.assertEqual(len(self.execs), 1)

    def test_split_failure_warns_and_still_execs(self):
        def failing(*args, **kwargs):
            self.calls.append(args)
            if args[:2] == ("pane", "split"):
                raise CaptainError("pane is gone")
            return {}

        with patch.object(runtime, "herdr", failing):
            stderr = self.launch(["--agent", "claude"])
        self.assertIn("no dashboard pane", stderr)
        self.assertIn("pane is gone", stderr)
        self.assertEqual(len(self.execs), 1)

    def test_missing_pane_id_warns_and_still_execs(self):
        def empty(*args, **kwargs):
            self.calls.append(args)
            return {}

        with patch.object(runtime, "herdr", empty):
            stderr = self.launch(["--agent", "claude"])
        self.assertIn("no dashboard pane", stderr)
        self.assertEqual(len(self.execs), 1)

    def test_captain_hooks_append_to_its_own_event_file(self) -> None:
        self.launch(["--agent", "claude"])
        _, argv, _ = self.execs[0]
        settings = json.loads(argv[argv.index("--settings") + 1])
        events = self.session_dir() / "events" / "captain.jsonl"
        self.assertEqual(
            set(settings["hooks"]),
            {
                "SessionStart",
                "SessionEnd",
                "PreCompact",
                "UserPromptSubmit",
                "Stop",
                "Notification",
                "PermissionRequest",
            },
        )
        self.assertIn(str(events), json.dumps(settings["hooks"]))
        # append_event creates the file itself, but never its parent directory.
        self.assertTrue(events.parent.is_dir())

    def test_captain_is_not_added_to_the_crew_roster(self):
        self.launch(["--agent", "claude"])
        _, _, env = self.execs[0]
        meta = sessions.session(self.project, PANE, env["CAPTAIN_SESSION"]).meta
        self.assertEqual(meta["crew"], {})

    def test_captain_json_records_the_dashboard_pane(self):
        self.launch(["--agent", "claude"])
        record = json.loads((self.session_dir() / "captain.json").read_text(encoding="utf-8"))
        self.assertEqual(record["dashboard"], "w1:p2")
        self.assertEqual(record["pane"], "w1:p1")

    def test_the_split_forwards_no_dashboard_tuning(self):
        """The dashboard is its own process and reads [dashboard] itself."""
        self.launch(["--agent", "claude"])
        passed = [arg for arg in self.split_call() if arg.startswith("CAPTAIN_")]
        self.assertFalse([arg for arg in passed if "CONTEXT_LIMIT" in arg or "PRICES" in arg])

    def test_no_dashboard_records_no_pane(self):
        self.launch(["--agent", "claude", "--no-dashboard"])
        record = json.loads((self.session_dir() / "captain.json").read_text(encoding="utf-8"))
        self.assertIsNone(record["dashboard"])


class AppDashboardWiringTests(LaunchHarness):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(HerdrApp, "rename_tab"))
        self.enterContext(patch.object(HerdrApp, "label_captain"))
        self.enterContext(patch.object(launch, "start_prune"))
        self.enterContext(patch.object(launch, "close_panes_on_exit"))
        self.app = HerdrApp(app_socket="/saved/herdr-app.sock")
        self.parent = TerminalIdentity("herdr-app", "/saved/core.sock", "ct", "space", "tab", "cp")
        self.board = replace(self.parent, terminal_id="dt", tab="board-tab", pane="board-pane")
        self.pane = {
            "workspace_id": self.parent.space,
            "tab_id": self.parent.tab,
            "pane_id": self.parent.pane,
            "terminal_id": self.parent.terminal_id,
            "host": hosts.binding(self.app, self.parent),
        }

    def test_resumed_app_dashboard_starts_after_rebinding_and_closes_via_saved_host(self):
        current = sessions.session(self.project, PANE, create=True)
        session_id = current.meta["id"]

        def tab_new(method, **options):
            board_pane = {**self.pane, "host": hosts.binding(self.app, self.board)}
            sessions.read_session(self.project, session_id, board_pane)
            self.assertEqual(method, "tab.new")
            self.assertEqual(options["space"], self.parent.space)
            self.assertEqual(options["folder"], str(self.project))
            self.assertEqual(options["name"], "Dashboard")
            self.assertIs(options["focus"], False)
            _, _, command = options["argv"]
            argv = shlex.split(command)
            self.assertIn("HERDR_APP_HOME=/saved", argv)
            self.assertEqual(argv[-7:-3], [sys.executable, "-P", "-m", "captain_barbossa"])
            self.assertEqual(argv[-3:], ["--session", session_id, "dashboard"])
            return {"terminal": self.board.terminal_id, "tab": self.board.tab}

        with (
            patch.object(HerdrApp, "checked", return_value=(self.parent, {})),
            patch.object(HerdrApp, "app", side_effect=tab_new) as app,
            patch.object(HerdrApp, "resolve", return_value=(self.board, {"parent": None})),
        ):
            stderr = self.launch(["--agent", "claude", "--session", session_id], pane=self.pane)
        app.assert_called_once()
        self.assertNotIn("no dashboard", stderr)
        record = store.read_json(current.directory / "captain.json")
        self.assertEqual(record["dashboard"], self.board.pane)
        self.assertEqual(record["dashboard_host"], hosts.binding(self.app, self.board))
        with patch.object(HerdrApp, "close", autospec=True) as close:
            launch.close_session_panes(session_id, self.project, record["generation"])
        close.assert_called_once()
        host, terminal = close.call_args.args
        self.assertEqual(host.app_socket, self.app.app_socket)
        self.assertEqual(terminal, self.board)
        self.assertEqual(self.calls, [])
        self.assertEqual(len(self.execs), 1)

    def test_app_no_dashboard_does_not_open_a_tab(self):
        with patch.object(HerdrApp, "open_terminal") as open_terminal:
            self.launch(["--agent", "claude", "--no-dashboard"], pane=self.pane)
        open_terminal.assert_not_called()
        self.assertEqual(self.calls, [])


class DashboardCommandTests(SessionCase):
    def setUp(self):
        super().setUp()
        pane_transport(self)
        self.enterContext(patch.dict(os.environ, HERDR))
        os.environ.pop("CAPTAIN_SESSION", None)
        self.current = sessions.session(self.project, PANE, create=True)
        self.session_id = self.current.meta["id"]

    def run_dashboard(self, argv):
        seen = []
        args = cli.parser().parse_args(["--session", self.session_id, *argv])
        with patch.object(dashboard, "run", lambda *call: seen.append(call)):
            dashboard.run_dashboard(args, PANE, self.project)
        return seen[0]

    def test_resolves_the_session_like_status_does(self):
        current, _ = self.run_dashboard(["dashboard"])
        self.assertTrue(current.directory.exists())
        self.assertIn("id", current.meta)

    def test_interval_is_forwarded_when_given(self):
        self.assertEqual(self.run_dashboard(["dashboard", "--interval", "5"])[1], 5.0)

    def test_an_omitted_interval_is_left_to_the_setting(self):
        self.assertIsNone(self.run_dashboard(["dashboard"])[1])

    def test_passive_startup_preserves_existing_state_permissions_and_bytes(self):
        directory = self.current.directory
        directory.chmod(0o750)
        self.current.meta_path.chmod(0o640)
        before = {
            path: (
                path.stat().st_mode,
                path.stat().st_mtime_ns,
                path.read_bytes() if path.is_file() else None,
            )
            for path in (directory, *directory.rglob("*"))
        }
        with (
            patch.object(store, "private_dir", side_effect=AssertionError("state mutation")),
            patch.object(dashboard.usage, "_prices") as prices,
        ):
            self.run_dashboard(["dashboard"])
        prices.assert_not_called()
        after = {
            path: (
                path.stat().st_mode,
                path.stat().st_mtime_ns,
                path.read_bytes() if path.is_file() else None,
            )
            for path in (directory, *directory.rglob("*"))
        }
        self.assertEqual(after, before)

    def test_interval_and_explicit_price_refresh_are_exposed(self):
        board = cli.parser()._subparsers._group_actions[0].choices["dashboard"]
        flags = {option for action in board._actions for option in action.option_strings}
        self.assertEqual(flags - {"-h", "--help"}, {"--interval", "--refresh-prices", "--once"})


class RenestTests(unittest.TestCase):
    """`pane move` is a no-op inside one tab, so re-nesting goes out to a scratch tab."""

    def test_dashboard_moves_out_and_back_under_the_captain(self):
        calls = []
        with patch.object(runtime, "herdr", lambda *call, **kw: calls.append(call) or {}):
            dashboard.renest_dashboard("w1:p2", PANE)
        self.assertEqual(calls[0], ("pane", "move", "w1:p2", "--new-tab", "--no-focus"))
        back = calls[1]
        self.assertEqual(back[:3], ("pane", "move", "w1:p2"))
        self.assertEqual(back[back.index("--tab") + 1], "w1:t1")
        self.assertEqual(back[back.index("--target-pane") + 1], "w1:p1")
        self.assertEqual(back[back.index("--split") + 1], "down")
        self.assertEqual(float(back[back.index("--ratio") + 1]), dashboard.dashboard_ratio())


class CrewRenestTests(LaunchHarness):
    """A crew pane in the captain's tab leaves the dashboard spanning it; re-nest it."""

    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(Pane, "wait_for_crew", lambda *a: None))
        self.renests = []
        self.enterContext(
            patch.object(agents, "renest_dashboard", lambda *call: self.renests.append(call))
        )

    def recruit(self, *flags):
        _, _, env = self.execs[0]
        argv = ["--session", env["CAPTAIN_SESSION"], "crew", "jack", "--agent", "claude"]
        argv += ["--task", "build", *flags]
        with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
            agents.create_crew(cli.parser().parse_args(argv), PANE, self.project)

    def test_crew_split_in_the_captain_tab_renests_the_dashboard(self):
        self.launch(["--agent", "claude"])
        self.recruit("--placement", "pane", "--direction", "vertical", "--split-pane", "w1:p1")
        self.assertEqual(self.renests, [("w1:p2", PANE)])

    def test_crew_in_another_tab_leaves_the_dashboard_alone(self):
        self.launch(["--agent", "claude"])
        self.recruit("--placement", "tab")
        self.assertEqual(self.renests, [])

    def test_no_dashboard_means_nothing_to_renest(self):
        self.launch(["--agent", "claude", "--no-dashboard"])
        self.recruit("--placement", "pane", "--direction", "vertical", "--split-pane", "w1:p1")
        self.assertEqual(self.renests, [])


class DashboardSplitTargetTests(unittest.TestCase):
    """The dashboard is a few rows of table; crew must never be split off it."""

    PANES = ("w1:p1", "w1:p2")

    def setUp(self):
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))

    def herdr(self, *call, **kwargs):
        if call[:2] == ("tab", "list"):
            return {"tabs": [{"tab_id": "w1:t1", "label": "Captain Barbossa"}]}
        return {"panes": [{"pane_id": p, "tab_id": "w1:t1"} for p in self.PANES]}

    def placement(self):
        return Placement(PANE, Session(None, {"crew": {}}), "w1:p2")

    def test_auto_placement_can_never_target_the_dashboard_pane(self):
        """The shape only ever splits the captain's pane or a pane it placed itself."""
        with patch.object(runtime, "herdr", self.herdr):
            spot = self.placement().auto_split()
        self.assertEqual(spot.pane, "w1:p1")

    def test_the_pane_menu_omits_the_dashboard(self):
        with patch.object(runtime, "herdr", self.herdr):
            groups = self.placement().workspace_panes()
        self.assertEqual(set(groups["w1:t1"][1]), {"w1:p1"})

    def test_asking_for_the_dashboard_by_id_is_refused(self):
        with patch.object(runtime, "herdr", self.herdr):
            with self.assertRaises(CaptainError):
                self.placement().fixed_split("vertical", "w1:p2")


if __name__ == "__main__":
    unittest.main()
