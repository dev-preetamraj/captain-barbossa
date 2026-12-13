"""Saved app crew retain their exact writer and explain failed reattachment."""

import contextlib
import io
import json
import os
import time
from dataclasses import replace
from unittest.mock import patch

from captain_barbossa import cli, lifetime
from captain_barbossa.commands import agents, launch
from captain_barbossa.coordination.crew import Crew
from captain_barbossa.foundation import hosts, sessions, store
from captain_barbossa.foundation.herdr_app import HerdrApp, TerminalAbsent
from captain_barbossa.foundation.runtime import CaptainError
from captain_barbossa.lifecycle import retention, retirement
from captain_barbossa.native.pane import Pane
from captain_barbossa.workspace import panel_data
from tests.home_isolation import SessionCase


class AppCrewReattachTests(SessionCase):
    def setUp(self):
        super().setUp()
        self.host = HerdrApp(self.root / "app.sock")
        self.endpoint = str(self.root / "core.sock")
        self.inventory = {
            "spaces": [
                {
                    "id": "space",
                    "machine": None,
                    "tabs": [{"id": "tab", "terminals": [{"terminal": "t2", "pane": "pane"}]}],
                }
            ]
        }
        self.record = {
            "address": "t2",
            "pid": 1234,
            "created_ms": 1000,
            "state": "live",
            "status": {"state": "working"},
            "labels": {"herdr.space": "space", "herdr.tab": "tab"},
        }
        self.app = self.enterContext(patch.object(self.host, "app", return_value=self.inventory))
        self.rpc = self.enterContext(
            patch(
                "captain_barbossa.foundation.herdr_app.request",
                side_effect=lambda *args, **kwargs: {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "result": self.record,
                },
            )
        )
        self.terminal, _ = self.host.resolve(self.endpoint, "t2")
        self.current = sessions.session(
            self.project,
            {"workspace_id": "space", "tab_id": "captain-tab", "pane_id": "captain"},
            create=True,
        )
        self.saved = json.loads(
            json.dumps(
                {
                    "id": "jack",
                    "agent": "Jack",
                    "incarnation_id": "b" * 32,
                    "workspace": "space",
                    "tab": "tab",
                    "pane": "pane",
                    "terminal_id": "t2",
                    "host": hosts.binding(self.host, self.terminal),
                }
            )
        )
        self.current.meta["crew"]["jack"] = self.saved
        store.write_json(self.current.meta_path, self.current.meta)
        store.write_json(
            self.current.directory / "captain.json", {"pane": "captain", "terminal_id": "t1"}
        )
        self.enterContext(patch.object(hosts, "for_name", return_value=self.host))
        self.enterContext(patch("captain_barbossa.coordination.crew.event_incarnation"))
        self.crew = Crew("jack", self.saved, self.current)
        self.app.reset_mock()

    def absent_reply(self):
        # hc 0.1.23 api.rs terminal_get/record and rpc.rs RpcError::to_json:
        # only the typed local terminal.get not_found response proves absence.
        return {
            "jsonrpc": "2.0",
            "id": 1,
            "error": {
                "code": -32000,
                "message": "t2 was removed",
                "data": {"kind": "not_found", "hint": "see `hc ls --all`"},
            },
        }

    def close_lifetime(self):
        ref = lifetime.prepare(self.current, self.saved, ["native"], {}, self.project)
        lifetime.bind(self.current, ref, self.saved)
        with patch.object(lifetime, "check", return_value=lifetime.Verdict(True, "stopped")):
            verdict = lifetime.close(self.current, ref)
        return verdict, lifetime.read(self.current, ref)["close_state"]

    def test_legacy_resume_refuses_app_recruit_before_opening_terminal(self):
        self.enterContext(patch.dict(os.environ, CAPTAIN_TEMP_ROOT=str(self.root / "legacy=tmp")))
        with patch.object(sessions, "state_storage", return_value=store.storage(self.project)):
            legacy = sessions.session(self.project, self.pane, create=True)
        self.assertFalse(sessions.is_durable(legacy.directory, self.project))
        pane = {
            "workspace_id": "space",
            "tab_id": "tab",
            "pane_id": "pane",
            "terminal_id": "t2",
            "host": hosts.binding(self.host, self.terminal),
        }
        args = cli.parser().parse_args(["--agent", "pi", "--session", legacy.meta["id"]])
        with (
            patch.object(launch.sys.stdin, "isatty", return_value=True),
            patch.object(launch, "check_for_update"),
            patch.object(launch, "prune_sessions"),
            patch.object(launch, "close_panes_on_exit"),
            patch.object(launch, "executable", return_value="/bin/pi"),
            patch.object(launch, "prepare_launch", return_value=([], {})),
            patch.object(launch.os, "execvpe"),
            patch.object(launch, "live_agents", return_value=(set(), set())),
        ):
            launch.launch(args, pane, self.project)
        resumed = sessions.read_session(self.project, legacy.meta["id"], pane)
        self.assertEqual(resumed.directory, legacy.directory)
        self.assertEqual(resumed.meta["host"], pane["host"])
        args = cli.parser().parse_args(
            [
                "--session",
                legacy.meta["id"],
                "crew",
                "Jack",
                "--agent",
                "claude",
                "--task",
                "standby",
                "--checkout",
                "shared",
                "--placement",
                "tab",
            ]
        )
        with (
            patch.object(self.host, "open_terminal") as opened,
            patch.object(agents, "open_pane") as open_pane,
            self.assertRaisesRegex(
                CaptainError,
                "Legacy sessions cannot recruit Herdr app crew. Start a new captain session.",
            ),
        ):
            agents.create_crew(args, pane, self.project)
        opened.assert_not_called()
        open_pane.assert_not_called()
        self.assertEqual(store.read_json(resumed.meta_path)["crew"], {})

    def test_app_recruit_preserves_environment_and_excludes_launcher_from_native(self):
        self.enterContext(patch.dict(os.environ, CAPTAIN_TEMP_ROOT=str(self.root / "legacy=tmp")))
        pane = {
            "workspace_id": "space",
            "tab_id": "tab",
            "pane_id": "pane",
            "terminal_id": "t2",
            "host": hosts.binding(self.host, self.terminal),
        }
        current = sessions.session(self.project, pane, create=True)
        args = cli.parser().parse_args(
            [
                "--session",
                current.meta["id"],
                "crew",
                "Jack",
                "--agent",
                "claude",
                "--task",
                "standby",
                "--checkout",
                "shared",
                "--placement",
                "tab",
            ]
        )
        with (
            patch.object(agents, "executable", return_value="/bin/claude"),
            patch.object(self.host, "open_terminal", return_value=self.terminal) as opened,
            patch.object(Pane, "wait_for_crew"),
            patch.object(agents.protocol, "ring"),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            agents.create_crew(args, pane, self.project)
        record = store.read_json(current.meta_path)["crew"]["jack"]
        saved = lifetime.read(current, record["lifetime_id"])
        environment = opened.call_args.kwargs["env"]
        self.assertEqual(environment["CAPTAIN_WORKTREE_ID"], "")
        self.assertEqual(environment["CAPTAIN_TEMP_ROOT"], str(self.root / "legacy=tmp"))
        self.assertIn("CAPTAIN_CREW_LAUNCHER", environment)
        self.assertNotIn("CAPTAIN_CREW_LAUNCHER", saved["env"])
        self.assertEqual(saved["env"]["CAPTAIN_WORKTREE_ID"], "")
        self.assertEqual(saved["env"]["CAPTAIN_TEMP_ROOT"], environment["CAPTAIN_TEMP_ROOT"])
        self.assertEqual(record["host"], hosts.binding(self.host, self.terminal))

    def test_panel_launch_recruits_without_pane_and_saved_writer_reattaches(self):
        labels = {
            "captain.session": self.current.meta["id"],
            "captain.project": str(self.project),
            "captain.parent": "t1",
            "captain.crew": "Jack",
            "captain.incarnation": "b" * 32,
            "captain.space": "space",
        }
        self.record["labels"] = labels
        self.inventory["spaces"][0]["tabs"] = []
        terminal, _ = self.host.resolve(self.endpoint, "t2", crew_labels=labels)
        self.saved.update(pane=None, tab=None, host=hosts.binding(self.host, terminal))
        store.write_json(self.current.meta_path, self.current.meta)
        crew = Crew("jack", self.saved, self.current)
        self.assertEqual(crew.current_state().state, "working")
        crew.pane.send_text("resumed")
        pane = {
            "workspace_id": "space",
            "tab_id": "captain-tab",
            "pane_id": "captain",
            "host": hosts.binding(self.host, self.terminal),
        }
        store.write_json(
            self.current.directory / "captain.json",
            {
                "host": pane["host"],
                "app_panel": {"space": "space", "generation": "generation"},
            },
        )
        args = cli.parser().parse_args(["crew", "Jack", "--task", "standby", "--agent", "claude"])
        recruitment = agents.Placement(pane, self.current).resolve(args, self.current.directory)
        self.assertEqual(recruitment.placement, "paneless")
        with (
            patch.object(self.host, "open_panel_terminal", return_value=terminal) as opened,
            patch.object(self.host, "open_terminal") as tab,
        ):
            result, binding = agents.open_pane(
                pane, self.current, None, recruitment, self.project, "Jack", {}
            )
        self.assertEqual(result, terminal)
        self.assertEqual(binding, self.saved["host"])
        opened.assert_called_once()
        tab.assert_not_called()
        store.write_json(self.current.directory / "captain.json", {"terminal_id": "t1"})
        verdict, state = self.close_lifetime()
        self.assertTrue(verdict.ok)
        self.assertEqual(state, "closed")
        self.assertEqual(self.rpc.call_args.args[1]["method"], "terminal.kill")
        self.rpc.side_effect = None
        self.rpc.return_value = self.absent_reply()
        self.assertTrue(
            lifetime._terminal_absent(
                {
                    "pane": {
                        "pane_id": None,
                        "terminal_id": "t2",
                        "host": self.saved["host"],
                    }
                }
            )
        )

    def test_same_space_captain_replacement_preserves_verified_panel_crew(self):
        labels = {
            "captain.session": self.current.meta["id"],
            "captain.project": str(self.project),
            "captain.parent": "captain-a",
            "captain.crew": "Jack",
            "captain.incarnation": self.saved["incarnation_id"],
            "captain.space": "space",
        }
        self.record["labels"] = labels
        self.inventory["spaces"][0]["tabs"] = []
        terminal, _ = self.host.resolve(self.endpoint, "t2", crew_labels=labels)
        self.saved.update(pane=None, tab=None, host=hosts.binding(self.host, terminal))
        first = replace(self.terminal, terminal_id="captain-a")
        second = replace(self.terminal, terminal_id="captain-b")
        self.current.meta["host"] = hosts.binding(self.host, first)
        store.write_json(self.current.meta_path, self.current.meta)
        ref = lifetime.prepare(self.current, self.saved, ["native"], {}, self.project)
        lifetime.bind(self.current, ref, self.saved)
        original = lifetime.read(self.current, ref)["pane"]
        binding = hosts.binding(self.host, second)
        launch._publish_launch(
            self.current,
            {"host": binding, "generation": "replacement"},
            app_pane={"workspace_id": "space", "host": binding},
        )
        resumed = sessions.read_session(self.project, self.current.meta["id"])
        self.assertEqual(resumed.meta["host"]["terminal_id"], "captain-b")
        result = panel_data.terminal(resumed, "jack", self.saved["incarnation_id"])
        self.assertEqual(result["terminal"]["placement"], "paneless")
        self.assertEqual(result["terminal"]["crew_labels"], labels)
        self.assertEqual(result["terminal"]["incarnation"], terminal.incarnation)
        self.assertEqual(lifetime.read(self.current, ref)["pane"], original)
        self.assertEqual(self.record["labels"]["captain.parent"], "captain-a")
        self.record["created_ms"] += 1
        with self.assertRaisesRegex(panel_data.RequestError, "incarnation changed"):
            panel_data.terminal(resumed, "jack", self.saved["incarnation_id"])

    def test_saved_live_writer_is_reused_without_launch(self):
        self.assertEqual(self.crew.current_state().state, "working")
        self.crew.pane.send_text("hello")
        self.assertTrue(all(call.args == () for call in self.app.call_args_list))
        self.assertEqual(self.saved["host"]["incarnation"], {"pid": 1234, "created_ms": 1000})

    def test_authoritatively_absent_core_completes_lifetime_closure_without_app(self):
        self.rpc.side_effect = None
        self.rpc.return_value = self.absent_reply()
        self.app.side_effect = CaptainError("app endpoint unreachable")
        verdict, state = self.close_lifetime()
        self.assertTrue(verdict.ok)
        self.assertEqual(state, "closed")
        self.assertTrue(all(call.args == () for call in self.app.call_args_list))

    def test_lost_owner_requires_core_absence_and_no_carrier(self):
        record = {
            "group": None,
            "incarnation_id": self.saved["incarnation_id"],
            "pane": {"pane_id": "pane", "terminal_id": "t2", "host": self.saved["host"]},
        }
        with patch.object(lifetime, "_carried", return_value=False) as carried:
            self.assertFalse(lifetime._lost_owner(record, "group").ok)
            self.rpc.side_effect = CaptainError("unreachable")
            self.assertFalse(lifetime._lost_owner(record, "group").ok)
            self.rpc.side_effect = None
            self.rpc.return_value = self.absent_reply()
            self.assertTrue(lifetime._lost_owner(record, "group").ok)
            carried.return_value = True
            self.assertFalse(lifetime._lost_owner(record, "group").ok)
        self.app.assert_not_called()

    def test_app_prune_uses_saved_core_and_keeps_unknown_or_unresolved(self):
        self.current.meta["host"] = self.saved["host"]
        store.write_json(self.current.meta_path, self.current.meta)
        store.write_json(self.current.directory / "captain.json", self.saved)
        with (
            patch.object(retention, "newest_mtime", return_value=time.time() - 30 * 86400),
            patch.object(retention, "live_agents") as tui,
        ):
            self.assertEqual(retention.prune_sessions(self.project), [])
            self.rpc.side_effect = CaptainError("unreachable")
            self.assertEqual(retention.prune_sessions(self.project), [])
            self.rpc.side_effect = None
            self.rpc.return_value = self.absent_reply()
            with patch.object(retention.native_history, "pending", return_value=True):
                self.assertEqual(retention.prune_sessions(self.project), [])
            self.assertEqual(retention.prune_sessions(self.project), [self.current.directory])
        tui.assert_not_called()
        self.app.assert_not_called()

    def test_protocol_viewer_closes_only_stopped_matching_identity(self):
        self.saved["execution"] = "protocol"
        with patch.object(retirement, "gone", return_value=False) as gone:
            self.assertFalse(retirement.close_viewer(self.crew).ok)
            self.app.assert_not_called()
            gone.return_value = True
            with patch.dict(self.record, pid=5678):
                self.assertFalse(retirement.close_viewer(self.crew).ok)
            self.assertTrue(all(call.args == () for call in self.app.call_args_list))
            self.assertTrue(retirement.close_viewer(self.crew).ok)
        self.app.assert_called_with("pane.close", pane="pane")

    def test_inventory_miss_never_proves_core_absence(self):
        self.inventory["spaces"] = []
        verdict, state = self.close_lifetime()
        self.assertFalse(verdict.ok)
        self.assertEqual(state, "failed")

    def test_unreachable_core_retains_cleanup(self):
        self.rpc.side_effect = CaptainError("Core endpoint unreachable")
        verdict, state = self.close_lifetime()
        self.assertFalse(verdict.ok)
        self.assertEqual(state, "failed")
        self.assertTrue(all(call.args == () for call in self.app.call_args_list))

    def test_only_typed_matching_rpc_absence_is_authoritative(self):
        self.rpc.side_effect = None
        replies = [
            {**self.absent_reply(), "id": 2},
            {**self.absent_reply(), "jsonrpc": "1.0"},
            {**self.absent_reply(), "error": "not_found"},
            {**self.absent_reply(), "error": {"code": -32603, "data": {"kind": "not_found"}}},
            {**self.absent_reply(), "error": {"code": -32000, "data": {"kind": "unavailable"}}},
        ]
        for reply in replies:
            with self.subTest(reply=reply):
                self.rpc.return_value = reply
                with self.assertRaises(CaptainError) as error:
                    self.host.terminal_absent(self.terminal)
                self.assertNotIsInstance(error.exception, TerminalAbsent)
        self.app.assert_not_called()

    def test_status_explains_finished_changed_moved_and_unreachable(self):
        for change, expected in (
            ({"state": "finished"}, "finished"),
            ({"pid": 5678}, "incarnation changed"),
        ):
            with self.subTest(expected=expected), patch.dict(self.record, change):
                state = self.crew.current_state()
                self.assertEqual(state.state, "unknown")
                self.assertIn(expected, state.detail)
                self.assertIn("cannot reattach", state.detail)
        self.inventory["spaces"][0]["tabs"][0]["terminals"][0]["pane"] = "moved"
        self.assertEqual(self.crew.current_state().state, "working")
        self.app.side_effect = CaptainError("app endpoint unreachable")
        self.assertIn("unreachable", self.crew.current_state().detail)

    def test_missing_saved_incarnation_is_not_rebound(self):
        del self.saved["host"]["incarnation"]
        self.assertIn("incarnation evidence", self.crew.current_state().detail)
        with self.assertRaises(CaptainError):
            self.crew.pane.send_text("not sent")
        self.app.assert_not_called()
