"""Host detection and endpoint-qualified desktop terminal operations."""

import os
import shlex
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from captain_barbossa.foundation import hosts
from captain_barbossa.foundation.herdr_app import HerdrApp, request
from captain_barbossa.foundation.herdr_tui import HerdrTui
from captain_barbossa.foundation.host import TerminalIdentity, TerminalState
from captain_barbossa.foundation.runtime import CaptainError
from captain_barbossa.native.pane import Pane
from captain_barbossa.workspace import host_ui


class HostTerminalRoutingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.host = HerdrApp(self.root / "app.sock")
        self.terminal = TerminalIdentity(
            "herdr-app",
            str(self.root / "core.sock"),
            "t1",
            "space1",
            "tab1",
            "pane1",
            incarnation={"pid": 123, "created_ms": 1000},
        )
        self.inventory = {
            "spaces": [
                {
                    "id": "space1",
                    "machine": None,
                    "active": False,
                    "tabs": [{"id": "tab1", "terminals": [{"terminal": "t1", "pane": "pane1"}]}],
                }
            ]
        }
        self.metadata = {
            "address": "t1",
            "pid": 123,
            "created_ms": 1000,
            "state": "live",
            "status": {"state": "idle"},
            "labels": {"herdr.space": "space1", "herdr.tab": "tab1"},
            "parent": None,
            "notify": True,
        }
        self.app = mock.patch.object(self.host, "app", return_value=self.inventory).start()
        self.core = mock.patch.object(self.host, "core", return_value=self.metadata).start()
        self.addCleanup(mock.patch.stopall)

    def test_detection_selects_one_strategy_without_contacting_servers(self):
        self.assertIsNone(hosts.detect({}))
        self.assertEqual(hosts.detect({"HC_TERMINAL_ID": "t1"}).name, "herdr-app")
        self.assertEqual(hosts.detect({"HERDR_PANE_ID": "p1"}).name, "herdr-tui")
        with self.assertRaisesRegex(CaptainError, "Conflicting"):
            hosts.detect({"HERDR_PANE_ID": "p1", "HC_TERMINAL_ID": "t1"})

    def test_current_identity_does_not_follow_focused_space(self):
        with mock.patch.dict(
            os.environ,
            {
                "HC_TERMINAL_ID": "t1",
                "HC_TERMINAL_SOCKET": self.terminal.endpoint,
            },
            clear=True,
        ):
            self.assertEqual(self.host.current_terminal(), self.terminal)
        self.core.assert_called_once_with(self.terminal.endpoint, "terminal.get", terminal="t1")

    def test_wrong_endpoint_labels_missing_labels_and_remote_spaces_fail_closed(self):
        for labels in ({}, {"herdr.space": "other", "herdr.tab": "tab1"}):
            with self.subTest(labels=labels):
                self.metadata["labels"] = labels
                with self.assertRaisesRegex(CaptainError, "endpoint"):
                    self.host.send_text(self.terminal, "never sent")
        self.inventory["spaces"][0]["machine"] = "remote"
        with self.assertRaisesRegex(CaptainError, "Remote"):
            self.host.focus(self.terminal)
        self.assertTrue(all(call.args[1] == "terminal.get" for call in self.core.call_args_list))

    def test_ambiguous_or_missing_model_membership_is_not_liveness(self):
        self.inventory["spaces"].append(self.inventory["spaces"][0])
        with self.assertRaisesRegex(CaptainError, "exactly one"):
            self.host.terminal_state(self.terminal)
        self.inventory["spaces"].clear()
        with self.assertRaisesRegex(CaptainError, "exactly one"):
            self.host.close(self.terminal)
        self.core.assert_not_called()

    def test_finished_terminal_cannot_receive_input_but_retains_readable_screen(self):
        self.metadata["state"] = "finished"
        with self.assertRaisesRegex(CaptainError, "not live"):
            self.host.send_keys(self.terminal, ("escape",))
        self.assertFalse(self.host.terminal_state(self.terminal).live)

    def test_reads_and_input_use_saved_core_socket(self):
        def core(endpoint, method, **params):
            self.assertEqual(endpoint, self.terminal.endpoint)
            return {"text": "screen"} if method == "terminal.read" else self.metadata

        self.core.side_effect = core
        self.assertEqual(self.host.read_screen(self.terminal, visible=True), "screen")
        self.core.assert_any_call(self.terminal.endpoint, "terminal.read", terminal="t1", lines=0)
        self.host.send_text(self.terminal, "a message")
        self.host.send_keys(self.terminal, ("escape", "enter"))
        self.core.assert_any_call(
            self.terminal.endpoint, "terminal.send", terminal="t1", text="a message"
        )
        self.core.assert_any_call(
            self.terminal.endpoint, "terminal.keys", terminal="t1", keys=["esc", "enter"]
        )

    def test_focus_and_close_resolve_only_the_bound_terminal(self):
        self.host.focus(self.terminal)
        self.app.assert_called_with("pane.focus", pane="pane1")
        self.host.close(self.terminal)
        self.app.assert_called_with("pane.close", pane="pane1")
        with self.assertRaisesRegex(CaptainError, "another"):
            self.host.close(replace(self.terminal, host="herdr-tui"))

    def test_rename_uses_verified_app_tab(self):
        self.host.rename_tab(self.terminal, "Captain Barbossa")
        self.app.assert_called_with("tab.rename", id="tab1", name="Captain Barbossa")
        self.core.assert_called_once_with(self.terminal.endpoint, "terminal.get", terminal="t1")

    def test_tui_rename_preserves_command_and_endpoint_routing(self):
        host = HerdrTui()
        with mock.patch("captain_barbossa.foundation.runtime.herdr") as tui:
            host.rename_tab(replace(self.terminal, host="herdr-tui", endpoint=None), "Captain")
            tui.assert_called_once_with("tab", "rename", "tab1", "Captain")
            tui.reset_mock()
            host.rename_tab(replace(self.terminal, host="herdr-tui"), "Captain")
            tui.assert_called_once_with(
                "tab", "rename", "tab1", "Captain", endpoint=self.terminal.endpoint
            )

    def test_reported_status_and_provider_are_exposed_without_registration(self):
        for status in ("idle", "working", "done", "blocked"):
            for reported, provider in (("claude-code", "claude"), ("pi", "pi"), ("codex", "codex")):
                with self.subTest(status=status, reported=reported):
                    self.metadata["status"] = {"state": status, "app": reported}
                    self.assertEqual(
                        self.host.terminal_state(self.terminal),
                        TerminalState(True, status, provider),
                    )
        self.assertTrue(all(call.args == () for call in self.app.call_args_list))
        self.assertTrue(all(call.args[1] == "terminal.get" for call in self.core.call_args_list))

    def test_missing_or_invalid_report_never_invents_provider(self):
        self.metadata["argv"] = ["claude"]
        for report, status in (
            (None, None),
            ("idle", "idle"),
            ({"state": "idle"}, "idle"),
            ({"state": [], "app": {}}, None),
        ):
            with self.subTest(report=report):
                self.metadata["status"] = report
                self.assertEqual(
                    self.host.terminal_state(self.terminal), TerminalState(True, status, None)
                )

    def test_line_counts_trim_only_screen_without_history_reads(self):
        text = "first\nsecond\nthird\n"
        self.core.side_effect = lambda endpoint, method, **params: (
            {"text": text} if method == "terminal.read" else self.metadata
        )
        for lines, expected in ((1, "third\n"), (2, "second\nthird\n"), (0, text), (80, text)):
            with self.subTest(lines=lines):
                self.assertEqual(self.host.read_screen(self.terminal, lines=lines), expected)
                self.core.assert_called_with(
                    self.terminal.endpoint, "terminal.read", terminal="t1", lines=0
                )

    def test_moved_terminal_rebinds_only_placement_and_routes_operations(self):
        space = self.inventory["spaces"][0]
        space["id"] = "space2"
        space["tabs"][0]["id"] = "tab2"
        space["tabs"][0]["terminals"][0]["pane"] = "pane2"
        self.metadata["labels"] = {"herdr.space": "space2", "herdr.tab": "tab2"}
        actual, _ = self.host.checked(self.terminal)
        self.assertEqual(actual, replace(self.terminal, space="space2", tab="tab2", pane="pane2"))
        self.host.focus(self.terminal)
        self.app.assert_called_with("pane.focus", pane="pane2")
        self.host.rename_tab(self.terminal, "Captain")
        self.app.assert_called_with("tab.rename", id="tab2", name="Captain")
        self.host.send_keys(self.terminal, ("enter",))
        self.core.assert_called_with(
            self.terminal.endpoint, "terminal.keys", terminal="t1", keys=["enter"]
        )
        self.host.close(self.terminal)
        self.app.assert_called_with("pane.close", pane="pane2")
        self.assertEqual(self.terminal.space, "space1")

    def test_new_tabs_are_unfocused_and_env_is_shell_quoted(self):
        child = replace(self.terminal, terminal_id="t2", tab="tab2", pane="pane2")
        with mock.patch.object(self.host, "resolve", return_value=(child, self.metadata)):
            with mock.patch.object(
                self.host, "checked", return_value=(self.terminal, self.metadata)
            ):
                self.app.return_value = {"space": "space1", "tab": "tab2", "terminal": "t2"}
                result = self.host.open_terminal(
                    self.terminal,
                    argv=["/bin/sh"],
                    cwd=self.root,
                    env={"MARKER": "space; $(touch nope)"},
                    name="Jack",
                )
        self.assertEqual(result, child)
        self.assertEqual(self.app.call_args.args, ("tab.new",))
        options = self.app.call_args.kwargs
        self.assertIs(options["focus"], False)
        self.assertEqual(options["space"], "space1")
        self.assertEqual(options["folder"], str(self.root))
        self.assertEqual(
            shlex.split(options["argv"][-1]),
            ["exec", "env", "MARKER=space; $(touch nope)", "/bin/sh"],
        )

    def test_binding_restores_app_endpoint_not_current_environment(self):
        record = {"host": hosts.binding(self.host, self.terminal)}
        with mock.patch.dict(os.environ, {"HERDR_APP_HOME": "/wrong"}):
            restored, terminal = hosts.restore(record)
        self.assertEqual(restored.app_socket, self.host.app_socket)
        self.assertEqual(terminal, self.terminal)
        legacy, _ = hosts.restore({"pane": "w1:p1"})
        self.assertEqual(legacy.name, "herdr-tui")
        del record["host"]["app_socket"]
        with self.assertRaisesRegex(CaptainError, "refusing default fallback"):
            hosts.restore(record)

    def test_native_pane_uses_host_operations_not_tui_commands(self):
        record = {"host": hosts.binding(self.host, self.terminal)}
        with mock.patch.object(hosts, "restore", return_value=(self.host, self.terminal)):
            pane = Pane("crew-name", record=record)
        with (
            mock.patch.object(self.host, "read_screen", return_value="ready"),
            mock.patch("captain_barbossa.foundation.runtime.herdr") as tui,
        ):
            self.assertEqual(pane.lines(), ["ready"])
            pane.send_text("message")
            pane.send_keys("escape")
            tui.assert_not_called()

    def test_app_presentation_is_replaceable_not_a_permanent_capability(self):
        self.assertIsNone(host_ui.for_host("herdr-app").panel)
        self.assertIsNotNone(host_ui.for_host("herdr-app").dashboard)
        self.assertIsNotNone(host_ui.for_host("herdr-tui").panel)
        self.assertIsNotNone(host_ui.for_host("herdr-tui").dashboard)
        self.assertFalse(self.host.capabilities.splits)
        self.assertFalse(self.host.capabilities.viewer)
        self.assertFalse(self.host.capabilities.relayout)

    def test_unknown_liveness_refuses_mutations(self):
        self.metadata["state"] = "unknown"
        with self.assertRaisesRegex(CaptainError, "unknown"):
            self.host.close(self.terminal)
        self.assertTrue(all(call.args == () for call in self.app.call_args_list))

    def test_partial_creation_reports_the_owned_tab_without_closing_anything(self):
        child = replace(self.terminal, terminal_id="t2", tab="tab2", pane="pane2")
        self.metadata["parent"] = "t1"
        self.app.return_value = {"space": "space1", "tab": "tab2", "terminal": "t2"}
        with (
            mock.patch.object(self.host, "checked", return_value=(self.terminal, self.metadata)),
            mock.patch.object(self.host, "resolve", return_value=(child, self.metadata)),
            self.assertRaisesRegex(CaptainError, "t2 in tab tab2.*Preserved"),
        ):
            self.host.open_terminal(
                self.terminal, argv=["/bin/sh"], cwd=self.root, env={}, name="Jack"
            )
        self.assertEqual([call.args for call in self.app.call_args_list], [("tab.new",)])

    def test_unreachable_socket_never_autostarts_core(self):
        with mock.patch("subprocess.run") as process:
            with self.assertRaisesRegex(CaptainError, "Cannot read Herdr endpoint"):
                request(self.root / "absent.sock", {"ls": True})
        process.assert_not_called()
