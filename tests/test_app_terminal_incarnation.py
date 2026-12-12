"""Kept app terminal addresses cannot authorize input to a replacement program."""

import json
import os
from dataclasses import replace
from unittest.mock import patch

from captain_barbossa import lifetime
from captain_barbossa.foundation import hosts, sessions, store
from captain_barbossa.foundation.herdr_app import HerdrApp
from captain_barbossa.foundation.runtime import CaptainError
from tests.home_isolation import SessionCase


class AppTerminalIncarnationTests(SessionCase):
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
            "created_ms": 1700000000000,
            "state": "live",
            "status": {"state": "idle"},
            "labels": {"herdr.space": "space", "herdr.tab": "tab"},
            "parent": None,
        }
        self.app = self.enterContext(patch.object(self.host, "app", return_value=self.inventory))
        self.core = self.enterContext(patch.object(self.host, "core", return_value=self.record))
        self.terminal, _ = self.host.resolve(self.endpoint, "t2")
        self.app.reset_mock()
        self.core.reset_mock()

    def assert_no_mutation(self):
        self.assertTrue(all(call.args == () for call in self.app.call_args_list))
        self.assertTrue(all(call.args[1] == "terminal.get" for call in self.core.call_args_list))

    def test_current_terminal_captures_core_process_evidence(self):
        with patch.dict(
            os.environ,
            {"HC_TERMINAL_ID": "t2", "HC_TERMINAL_SOCKET": self.endpoint},
        ):
            terminal = self.host.current_terminal()
        self.assertEqual(terminal.incarnation, {"pid": 1234, "created_ms": 1700000000000})
        self.record["pid"] = 5678
        self.assertEqual(terminal.incarnation["pid"], 1234)

    def test_open_records_child_incarnation_not_parent_incarnation(self):
        parent = replace(
            self.terminal, terminal_id="t1", incarnation={"pid": 1111, "created_ms": 1000}
        )

        def app(command=None, **params):
            if command == "tab.new":
                return {"space": "space", "tab": "tab", "terminal": "t2"}
            return self.inventory

        self.app.side_effect = app
        with patch.object(self.host, "checked", return_value=(parent, {})):
            terminal = self.host.open_terminal(
                parent, argv=["/bin/sh"], cwd=self.project, env={}, name="Jack"
            )
        self.assertEqual(terminal.incarnation, {"pid": 1234, "created_ms": 1700000000000})
        self.assertNotEqual(terminal.incarnation, parent.incarnation)

    def test_replacement_under_same_address_and_labels_refuses_input_and_close(self):
        for operation in (
            lambda: self.host.send_text(self.terminal, "must not reach replacement"),
            lambda: self.host.send_keys(self.terminal, ("enter",)),
            lambda: self.host.close(self.terminal),
            lambda: self.host.rename_tab(self.terminal, "not renamed"),
        ):
            with self.subTest(operation=operation):
                self.record["pid"] = 5678
                with self.assertRaisesRegex(CaptainError, "incarnation changed"):
                    operation()
                self.assert_no_mutation()

    def test_moved_placement_does_not_weaken_incarnation_or_membership_checks(self):
        space = self.inventory["spaces"][0]
        space["id"] = "new-space"
        space["tabs"][0]["id"] = "new-tab"
        self.record["labels"] = {"herdr.space": "new-space", "herdr.tab": "new-tab"}
        self.record["pid"] += 1
        with self.assertRaisesRegex(CaptainError, "incarnation changed"):
            self.host.rename_tab(self.terminal, "not renamed")
        self.record["pid"] -= 1
        self.inventory["spaces"].append(space)
        with self.assertRaisesRegex(CaptainError, "exactly one"):
            self.host.close(self.terminal)
        self.assert_no_mutation()

    def test_same_pid_with_different_terminal_creation_is_refused(self):
        self.record["created_ms"] += 1
        with self.assertRaisesRegex(CaptainError, "incarnation changed"):
            self.host.close(self.terminal)
        self.assert_no_mutation()

    def test_missing_or_invalid_live_evidence_never_authorizes_mutation(self):
        original = dict(self.record)
        for key in ("pid", "created_ms"):
            for value in (None, False, True, 0, -1, "1234", 1234.0):
                with self.subTest(key=key, value=value):
                    self.record.update(original)
                    self.record[key] = value
                    with self.assertRaisesRegex(CaptainError, "incarnation evidence"):
                        self.host.send_text(self.terminal, "not sent")
                    self.assert_no_mutation()

    def test_legacy_or_invalid_saved_evidence_is_not_rebound_to_current_process(self):
        for evidence in (None, {}, {"pid": 1234}, {"pid": True, "created_ms": 1700000000000}):
            with self.subTest(evidence=evidence):
                terminal = replace(self.terminal, incarnation=evidence)
                with self.assertRaisesRegex(CaptainError, "incarnation evidence"):
                    self.host.close(terminal)
        self.app.assert_not_called()
        self.core.assert_not_called()

    def test_matching_incarnation_allows_input_and_close(self):
        self.host.send_text(self.terminal, "hello")
        self.host.send_keys(self.terminal, ("escape",))
        self.host.close(self.terminal)
        self.core.assert_any_call(self.endpoint, "terminal.send", terminal="t2", text="hello")
        self.core.assert_any_call(self.endpoint, "terminal.keys", terminal="t2", keys=["esc"])
        self.app.assert_called_with("pane.close", pane="pane")

    def test_persisted_binding_preserves_old_evidence_after_host_reconstruction(self):
        saved = json.loads(json.dumps({"host": hosts.binding(self.host, self.terminal)}))
        with patch.object(hosts, "for_name", return_value=self.host):
            host, terminal = hosts.restore(saved)
        self.record["pid"] = 5678
        with self.assertRaisesRegex(CaptainError, "incarnation changed"):
            host.send_text(terminal, "not sent")
        self.assertEqual(saved["host"]["incarnation"]["pid"], 1234)
        self.assert_no_mutation()

    def test_old_writer_shutdown_does_not_authorize_closing_replacement(self):
        current = sessions.session(
            self.project,
            {"workspace_id": "space", "tab_id": "captain-tab", "pane_id": "captain"},
            create=True,
        )
        crew = {
            "id": "jack",
            "incarnation_id": "b" * 32,
            "workspace": "space",
            "tab": "tab",
            "pane": "pane",
            "terminal_id": "t2",
            "host": hosts.binding(self.host, self.terminal),
        }
        current.meta["crew"]["jack"] = crew
        store.write_json(current.meta_path, current.meta)
        store.write_json(
            current.directory / "captain.json", {"pane": "captain", "terminal_id": "t1"}
        )
        ref = lifetime.prepare(current, crew, ["native"], {}, self.project)
        lifetime.bind(current, ref, crew)
        self.assertEqual(
            lifetime.read(current, ref)["pane"]["host"]["incarnation"],
            self.terminal.incarnation,
        )
        self.record["pid"] = 5678
        with (
            patch.object(lifetime, "check", return_value=lifetime.Verdict(True, "stopped")),
            patch.object(hosts, "for_name", return_value=self.host),
            patch.object(lifetime.runtime, "herdr") as tui,
        ):
            verdict = lifetime.close(current, ref)
        self.assertFalse(verdict.ok)
        self.assertEqual(verdict.reason, "close-unconfirmed")
        self.assertEqual(lifetime.read(current, ref)["close_state"], "failed")
        self.assert_no_mutation()
        tui.assert_not_called()
