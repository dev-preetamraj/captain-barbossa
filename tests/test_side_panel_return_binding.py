"""Return setup is confirmed, prefix-relative, and scoped to an active panel view."""

import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from captain_barbossa import cli
from captain_barbossa.foundation.runtime import CaptainError
from captain_barbossa.workspace import panel_binding as binding


class ReturnBindingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root / "config.toml"
        self.original = b'# keep this\n[keys]\nprefix = "ctrl+a"\n[theme]\nname = "catppuccin"\n'
        self.path.write_bytes(self.original)
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "HERDR_CONFIG_PATH": str(self.path),
                    "HERDR_SOCKET_PATH": "/private/test.sock",
                    "XDG_STATE_HOME": str(self.root),
                },
            )
        )
        self.herdr = self.enterContext(patch.object(binding.runtime, "herdr"))

    def test_decline_never_changes_config_or_reloads(self):
        confirm = Mock(return_value=False)
        self.assertFalse(binding.install(confirm))
        self.assertIn(binding.stanza(), confirm.call_args.args[0])
        self.assertEqual(self.path.read_bytes(), self.original)
        self.herdr.assert_not_called()

    def test_confirm_appends_once_and_preserves_content(self):
        self.assertTrue(binding.install(lambda _: True))
        self.assertEqual(self.path.read_bytes(), self.original + binding.stanza().encode())
        self.assertTrue(binding.installed())
        confirm = Mock()
        self.assertTrue(binding.install(confirm))
        confirm.assert_not_called()
        self.herdr.assert_called_once_with("server", "reload-config")

    def test_interpreter_alias_does_not_require_reconfirmation(self):
        bin_dir = self.root / "tool bin"
        bin_dir.mkdir()
        python = bin_dir / "python"
        python.touch()
        python3 = bin_dir / "python3"
        python3.symlink_to(python.name)
        with patch.object(sys, "executable", str(python)):
            before = self.legacy_config(binding.command())
        self.path.write_bytes(before)

        confirm = Mock()
        with patch.object(sys, "executable", str(python3)):
            self.assertTrue(binding.installed())
            self.assertTrue(binding.install(confirm))
        confirm.assert_not_called()
        self.assertEqual(self.path.read_bytes(), before)
        self.herdr.assert_not_called()

    def test_different_interpreter_or_arguments_still_require_confirmation(self):
        python = self.root / "python"
        python.touch()
        python3 = self.root / "python3"
        python3.touch()
        with patch.object(sys, "executable", str(python3)):
            old = binding.command()
        with patch.object(sys, "executable", str(python)):
            for command in (old, binding.command().replace(" -I ", " ")):
                with self.subTest(command=command):
                    before = self.legacy_config(command)
                    self.path.write_bytes(before)
                    confirm = Mock(return_value=False)
                    self.assertFalse(binding.installed())
                    self.assertFalse(binding.install(confirm))
                    self.assertIn("Update existing", confirm.call_args.args[0])
                    self.assertEqual(self.path.read_bytes(), before)
        self.herdr.assert_not_called()

    def test_command_uses_isolated_python_and_stable_root_entry_point(self):
        argv = shlex.split(binding.command())
        self.assertEqual(
            argv,
            [sys.executable, "-I", "-m", "captain_barbossa", "panel", "return"]
            + ["$HERDR_ACTIVE_PANE_ID"],
        )
        (self.root / "json.py").write_text('raise AssertionError("shadowed stdlib")\n')
        result = subprocess.run(
            [*argv[:-1], "w1:p2"], cwd=self.root, capture_output=True, text=True, timeout=10
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_root_return_dispatch_needs_no_project_or_session(self):
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(binding, "return_to_list") as back,
            patch.object(cli, "active_project", side_effect=AssertionError("project lookup")),
            patch.object(cli, "current_pane", side_effect=AssertionError("pane lookup")),
        ):
            self.assertEqual(cli.main(["panel", "return", "w1:p2"]), 0)
        back.assert_called_once_with("w1:p2")

    def legacy_config(self, command):
        value = json.dumps(command).encode()
        return self.original + (
            b'\n[[keys.command]] # keep table comment\nkey = "prefix+backspace"\n'
            b'type = "shell"\ncommand = ' + value + b" # keep field comment\n"
            b'\n[[keys.command]]\nkey = "prefix+z"\ntype = "shell"\ncommand = "echo keep"\n'
        )

    def test_legacy_command_upgrade_is_confirmed_and_preserves_other_bytes(self):
        old = '"/old path/python3" -m captain_barbossa.workspace.panel_binding "$HERDR_ACTIVE_PANE_ID"'
        before = self.legacy_config(old)
        self.path.write_bytes(before)
        confirm = Mock(return_value=True)
        self.assertTrue(binding.install(confirm))
        self.assertIn("Re-confirm the installed binding", confirm.call_args.args[0])
        expected = before.replace(json.dumps(old).encode(), json.dumps(binding.command()).encode())
        self.assertEqual(self.path.read_bytes(), expected)
        self.herdr.assert_called_once_with("server", "reload-config")

    def test_declined_upgrade_preserves_legacy_binding(self):
        old = 'python3 -m captain_barbossa.workspace.panel_binding "$HERDR_ACTIVE_PANE_ID"'
        before = self.legacy_config(old)
        self.path.write_bytes(before)
        self.assertFalse(binding.install(lambda _: False))
        self.assertEqual(self.path.read_bytes(), before)
        self.herdr.assert_not_called()

    def test_older_root_command_interpreter_can_be_updated_through_symlink(self):
        before = self.legacy_config(
            'python3 -m captain_barbossa panel return "$HERDR_ACTIVE_PANE_ID"'
        )
        self.path.write_bytes(before)
        link = self.root / "upgrade-link.toml"
        link.symlink_to(self.path)
        confirm = Mock(return_value=True)
        with patch.dict(os.environ, {"HERDR_CONFIG_PATH": str(link)}):
            self.assertFalse(binding.installed())
            self.assertTrue(binding.install(confirm))
        self.assertIn("Re-confirm the installed binding", confirm.call_args.args[0])
        self.assertTrue(link.is_symlink())
        self.assertTrue(binding.installed())
        self.assertIn(b"# keep field comment", self.path.read_bytes())

    def test_unrelated_command_is_not_claimed_as_ours(self):
        for command in (
            "echo captain_barbossa",
            'python3 -m captain_barbossa.workspace.panel_binding "$HERDR_ACTIVE_PANE_ID"; echo extra',
        ):
            with self.subTest(command=command):
                before = self.legacy_config(command)
                self.path.write_bytes(before)
                with self.assertRaisesRegex(CaptainError, "already bound"):
                    binding.install(lambda _: self.fail("unexpected confirmation"))
                self.assertEqual(self.path.read_bytes(), before)
        self.herdr.assert_not_called()

    def test_config_must_be_a_regular_file_within_the_byte_limit(self):
        with patch.dict(os.environ, {"HERDR_CONFIG_PATH": str(self.root)}):
            with self.assertRaisesRegex(CaptainError, "regular file"):
                binding.settings()
        self.path.write_bytes(b"#" * (binding.CONFIG_LIMIT + 1))
        with self.assertRaisesRegex(CaptainError, "exceeds"):
            binding.settings()

    def test_malformed_config_is_refused_without_prompt(self):
        for body in (
            b"keys = false",
            b"[keys]\nprefix = 1",
            b"[keys.command]\nkey = 'prefix+backspace'",
            b"[keys]\ncommand = [1]",
            b"[[keys.command]]\nkey = 'prefix+backspace'\ntype = 'shell'\ncommand = false",
            b"[keys",
            b"\xff",
        ):
            with self.subTest(body=body):
                self.path.write_bytes(body)
                with self.assertRaises(CaptainError):
                    binding.install(lambda _: self.fail("unexpected confirmation"))
        self.herdr.assert_not_called()

    def test_conflict_refused_without_prompt(self):
        self.path.write_text('[keys]\nhelp = "prefix+backspace"\n')
        confirm = Mock()
        with self.assertRaisesRegex(CaptainError, "already bound"):
            binding.install(confirm)
        confirm.assert_not_called()
        self.herdr.assert_not_called()

    def test_changed_config_during_confirmation_is_preserved(self):
        def confirm(_):
            self.path.write_bytes(self.original + b"# concurrent edit\n")
            return True

        with self.assertRaisesRegex(CaptainError, "changed during confirmation"):
            binding.install(confirm)
        self.assertEqual(self.path.read_bytes(), self.original + b"# concurrent edit\n")
        self.herdr.assert_not_called()

    def test_symlink_target_is_appended_without_replacing_link(self):
        link = self.root / "linked.toml"
        link.symlink_to(self.path)
        with patch.dict(os.environ, {"HERDR_CONFIG_PATH": str(link)}):
            binding.install(lambda _: True)
        self.assertTrue(link.is_symlink())
        self.assertEqual(self.path.read_bytes(), self.original + binding.stanza().encode())

    def test_return_without_live_receipt_is_noop(self):
        binding.return_to_list("p1")
        self.herdr.assert_not_called()

    def test_return_targets_only_matching_panel_terminal_and_cleans_receipt(self):
        pane = {"pane_id": "p1", "terminal_id": "panel-term"}
        self.herdr.return_value = {"pane": pane}
        with patch.object(binding.runtime, "current_pane", return_value=pane):
            with binding.attached():
                binding.return_to_list("p1")
                self.herdr.assert_called_with(
                    "pane", "send-keys", "p1", "ctrl+b", "q", expect_output=False
                )
            self.assertFalse(binding._receipt("p1").exists())

    def test_replaced_terminal_is_not_sent_keys(self):
        pane = {"pane_id": "p1", "terminal_id": "panel-term"}
        self.herdr.return_value = {"pane": {"terminal_id": "replacement"}}
        with patch.object(binding.runtime, "current_pane", return_value=pane):
            with binding.attached():
                binding.return_to_list("p1")
        self.herdr.assert_called_once_with("pane", "get", "p1")

    def test_dead_panel_pid_is_not_sent_keys(self):
        pane = {"pane_id": "p1", "terminal_id": "panel-term"}
        with patch.object(binding.runtime, "current_pane", return_value=pane):
            with (
                binding.attached(),
                patch.object(binding.os, "kill", side_effect=ProcessLookupError),
            ):
                binding.return_to_list("p1")
        self.herdr.assert_not_called()
