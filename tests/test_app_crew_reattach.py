"""Saved app crew retain their exact writer and explain failed reattachment."""

import json
from unittest.mock import patch

from captain_barbossa import lifetime
from captain_barbossa.coordination.crew import Crew
from captain_barbossa.foundation import hosts, sessions, store
from captain_barbossa.foundation.herdr_app import HerdrApp, TerminalAbsent
from captain_barbossa.foundation.runtime import CaptainError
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
        self.assertIn("moved", self.crew.current_state().detail)
        self.app.side_effect = CaptainError("app endpoint unreachable")
        self.assertIn("unreachable", self.crew.current_state().detail)

    def test_missing_saved_incarnation_is_not_rebound(self):
        del self.saved["host"]["incarnation"]
        self.assertIn("incarnation evidence", self.crew.current_state().detail)
        with self.assertRaises(CaptainError):
            self.crew.pane.send_text("not sent")
        self.app.assert_not_called()
