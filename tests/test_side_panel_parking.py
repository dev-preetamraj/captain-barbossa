"""Panel recruitment leaves the captain's two-pane tab alone."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from captain_barbossa.commands import agents
from captain_barbossa.coordination.crew import Crew
from captain_barbossa.foundation import crew_server, runtime, store
from captain_barbossa.foundation.runtime import CaptainError
from captain_barbossa.foundation.sessions import Session
from captain_barbossa.workspace.placement import Placement


class SidePanelParkingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.session = Session(Path(self.temp.name), {"crew": {}})
        self.pane = {"workspace_id": "w1", "tab_id": "captain", "pane_id": "p1"}
        self.launched(panel=True)
        self.placement = Placement(self.pane, self.session)
        self.groups = {"captain": ("Captain", {"p1": "Captain", "panel": "Panel"})}

    def launched(self, panel):
        """Record a launch that did or did not start its panel on server cb-test."""
        store.write_json(
            self.session.directory / "crew-server.json",
            {"endpoint": {"name": "cb-test"}, "workspace": "hidden", "generation": "g1"},
        )
        record = {"pane": "p1", "generation": "g2"}
        if panel:
            record.update(panel="panel", panel_terminal_id="t9", generation="g1")
        store.write_json(self.session.directory / "captain.json", record)

    def test_first_crew_gets_new_parking_tab(self):
        with patch.object(self.placement, "workspace_panes", return_value=self.groups):
            spot = self.placement.grid_spot()
        self.assertIsNone(spot.pane)
        self.assertEqual((spot.column, spot.row), (1, 1))

    def test_next_crew_reuses_parking_not_captain(self):
        self.placement.active = [{"tab": "park", "pane": "p2", "column": 1, "row": 1}]
        self.placement.crew_tabs = ["park"]
        self.groups["park"] = ("Jack", {"p2": "Jack"})
        with patch.object(self.placement, "workspace_panes", return_value=self.groups):
            spot = self.placement.grid_spot()
        self.assertEqual(spot.tab, "park")
        self.assertEqual(spot.pane, "p2")

    def test_detached_recruitment_rejects_split_flags_before_grid_selection(self):
        with (
            patch.object(
                crew_server,
                "recruitable",
                return_value={"endpoint": {"name": "cb-test"}, "workspace": "hidden"},
            ),
            patch(
                "captain_barbossa.workspace.placement.launch_choices",
                return_value=("pi", "model", {}),
            ),
            patch.object(self.placement, "fixed_split") as split,
        ):
            for pane in ("p1", "panel"):
                args = SimpleNamespace(placement=None, direction=None, split_pane=pane)
                with (
                    self.subTest(pane=pane),
                    self.assertRaisesRegex(CaptainError, "omit split flags"),
                ):
                    self.placement.resolve(args, self.session.directory)
            split.assert_not_called()

    def test_disabled_preserves_captain_first(self):
        self.launched(panel=False)
        placement = Placement(self.pane, self.session)
        self.assertEqual(placement.tab_order(), ["captain"])
        self.assertEqual(placement.fixed_split("vertical", "p1").pane, "p1")

    def test_routing_follows_this_launch_not_the_panel_setting(self):
        flag = "captain_barbossa.workspace.placement.config.flag"
        with patch(flag, return_value=False):
            self.assertEqual(self.placement.tab_order(), [])
        # A launch without its panel routes to the default server even with the setting on,
        # including when an older launch's kept panel is still recorded.
        self.launched(panel=False)
        record = store.read_json(self.session.directory / "captain.json")
        record.update(panel="old-panel", panel_terminal_id="old")
        store.write_json(self.session.directory / "captain.json", record)
        with patch(flag, return_value=True):
            self.assertEqual(Placement(self.pane, self.session).tab_order(), ["captain"])

    def test_closed_parking_pane_is_not_split(self):
        self.placement.active = [{"tab": "park", "pane": "gone", "column": 1, "row": 1}]
        self.placement.crew_tabs = ["park"]
        with patch.object(self.placement, "workspace_panes", return_value=self.groups):
            self.assertIsNone(self.placement.grid_spot().pane)

    def test_detached_recruitment_never_uses_a_default_server_tab(self):
        endpoint = {"name": "cb-test"}
        args = SimpleNamespace(placement=None, direction=None, split_pane=None)
        with (
            patch.object(
                crew_server,
                "recruitable",
                return_value={"endpoint": endpoint, "workspace": "hidden"},
            ),
            patch(
                "captain_barbossa.workspace.placement.launch_choices",
                return_value=("pi", "model", {}),
            ),
            patch(
                "captain_barbossa.workspace.placement.crew_placement",
                return_value=("auto", "default"),
            ),
        ):
            rec = self.placement.resolve(args, self.session.directory)
        self.assertEqual(rec.placement, "tab")
        self.assertIsNone(rec.spot.pane)
        self.assertEqual(rec.endpoint, endpoint)
        self.assertEqual(rec.workspace, "hidden")
        store.write_json(self.session.directory / "crew-server.json", {"deleted": True})
        response = {"root_pane": {"pane_id": "p1", "tab_id": "t1"}}
        with patch.object(runtime, "herdr", return_value=response) as herdr:
            agents.open_pane(self.pane, self.session, None, rec, Path(self.temp.name), "Jack", [])
        self.assertEqual(herdr.call_args.kwargs, {"endpoint": endpoint})
        self.assertEqual(herdr.call_args.args[:4], ("tab", "create", "--workspace", "hidden"))

    def test_disabled_panel_ignores_existing_server_for_new_recruits(self):
        args = SimpleNamespace(placement="tab", direction=None, split_pane=None)
        self.launched(panel=False)
        self.placement = Placement(self.pane, self.session)
        with (
            patch(
                "captain_barbossa.workspace.placement.launch_choices",
                return_value=("pi", "model", {}),
            ),
            patch.object(
                crew_server,
                "recruitable",
                return_value={"endpoint": {"name": "cb-test"}, "workspace": "hidden"},
            ) as recruitable,
        ):
            rec = self.placement.resolve(args, self.session.directory)
        recruitable.assert_not_called()
        self.assertIsNone(rec.endpoint)
        self.assertEqual(rec.workspace, "w1")
        with patch.object(runtime, "herdr", return_value={"root_pane": {"pane_id": "p2"}}) as herdr:
            agents.open_pane(self.pane, self.session, None, rec, Path(self.temp.name), "Jack", [])
        self.assertEqual(herdr.call_args.args[:4], ("tab", "create", "--workspace", "w1"))
        self.assertEqual(herdr.call_args.kwargs, {})

    def test_crew_reads_and_doorbells_use_its_recorded_endpoint(self):
        endpoint = {"name": "cb-test"}
        crew = Crew("jack", {"agent": "crew-jack", "herdr": endpoint}, self.session)
        with patch.object(
            runtime, "herdr", return_value={"agent": {"agent_status": "idle"}}
        ) as herdr:
            self.assertEqual(crew.pane.agent_status(), "idle")
            crew.pane.herdr("agent", "prompt", "crew-jack", "mail")
        self.assertTrue(all(call.kwargs["endpoint"] == endpoint for call in herdr.call_args_list))

    def test_read_hints_name_the_crew_server(self):
        crew = Crew("jack", {"agent": "crew-jack", "herdr": {"name": "cb-test"}}, self.session)
        self.assertEqual(crew.pane.read_command, "herdr --session cb-test agent read crew-jack")
        self.assertEqual(
            Crew("will", {"agent": "crew-will"}, self.session).pane.read_command,
            "herdr agent read crew-will",
        )

    def test_panel_launch_without_a_recruitable_server_refuses(self):
        store.write_json(
            self.session.directory / "crew-server.json",
            {"endpoint": {"name": "cb-test"}, "generation": "g1", "deleted": True},
        )
        args = SimpleNamespace(placement=None, direction=None, split_pane=None)
        with (
            patch(
                "captain_barbossa.workspace.placement.launch_choices",
                return_value=("pi", "model", {}),
            ),
            self.assertRaisesRegex(CaptainError, "relaunch the captain"),
        ):
            self.placement.resolve(args, self.session.directory)

    def test_runtime_scopes_explicit_route_and_keeps_default_argv_unchanged(self):
        result = SimpleNamespace(returncode=0, stdout='{"result": {}}', stderr="")
        with (
            patch.object(runtime, "executable", return_value="herdr"),
            patch.object(runtime.subprocess, "run", return_value=result) as run,
        ):
            runtime.herdr("pane", "get", "p1")
            self.assertEqual(run.call_args.args[0], ["herdr", "pane", "get", "p1"])
            self.assertNotIn("env", run.call_args.kwargs)
            runtime.herdr("pane", "get", "p1", endpoint={"name": "cb-test"})
            self.assertEqual(
                run.call_args.args[0], ["herdr", "--session", "cb-test", "pane", "get", "p1"]
            )
            self.assertNotIn("HERDR_SOCKET_PATH", run.call_args.kwargs["env"])
