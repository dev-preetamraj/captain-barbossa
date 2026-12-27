"""Launching the captain: the tab rename, the exec, and running outside the checkout."""

import contextlib
import io
import os
import shlex
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from captain_barbossa import cli
from captain_barbossa.commands import launch
from captain_barbossa.foundation import runtime, sessions
from captain_barbossa.foundation.store import lock, read_json, write_json
from captain_barbossa.lifecycle import checkpoint
from captain_barbossa.native import instructions as instruction_prompts
from captain_barbossa.native import pane as panes
from captain_barbossa.native.pane import Pane

# Imported for its side effect: HOME and the captain memory roots are temp directories
# for every test in this process. tests/test_isolation.py guards it.
from tests.home_isolation import HERDR, SessionCase


class LaunchTests(SessionCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, HERDR))
        self.enterContext(patch.object(panes, "READY_POLLS", 1))
        # nudge_block/nudge read a realistic agent status these ad hoc herdr fakes don't model;
        # a mail doorbell is not what these tests exercise, so give delivery a clean ring by
        # default. test_submit.py covers nudge_block/nudge themselves against real fakes.
        self.enterContext(patch.object(Pane, "nudge_block", return_value=None))
        self.enterContext(patch.object(Pane, "nudge"))
        self.directory, self.meta = sessions.session(self.project, self.pane, create=True)
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def args(self, *args):
        return cli.parser().parse_args(["--session", self.meta["id"], *args])

    def test_new_claude_session_does_not_copy_a_stopped_captains_checkpoint(self) -> None:
        previous = sessions.Session(self.directory, self.meta)
        saved = checkpoint.save(previous, "Private previous work", "Review previous changes")
        write_json(self.directory / "captain.json", {"terminal_id": "stopped-captain"})
        args = cli.parser().parse_args(["--agent", "claude", "--no-dashboard"])
        with (
            patch.object(runtime, "herdr", return_value={"agents": []}),
            patch.object(launch, "executable", return_value="/bin/claude"),
            patch.object(launch, "close_panes_on_exit"),
            patch.object(sys.stdin, "isatty", return_value=True),
            patch.object(os, "execvpe") as execute,
        ):
            launch.launch(args, self.pane, self.project)
        _, command, env = execute.call_args.args
        current = sessions.read_session(self.project, env["CAPTAIN_SESSION"])
        self.assertNotEqual(current.directory, self.directory)
        self.assertEqual(current.meta["checkout"], previous.meta["checkout"])
        prompt = command[command.index("--append-system-prompt") + 1]
        with self.subTest("prompt"):
            self.assertNotIn(saved["text"].replace("\n", "\\n"), prompt)
            self.assertNotIn('"checkpoint":', prompt)
        with self.subTest("storage"):
            self.assertFalse((current.directory / "checkpoint.json").exists())
        self.assertEqual(checkpoint.load(self.directory), saved)
        with (
            contextlib.chdir(self.project),
            patch.object(runtime, "herdr", return_value={"agents": []}),
            patch.object(cli, "current_pane", return_value=self.pane),
            patch.object(launch, "executable", return_value="/bin/claude"),
            patch.object(launch, "close_panes_on_exit"),
            patch.object(sys.stdin, "isatty", return_value=True),
            patch.object(os, "execvpe") as resumed,
        ):
            self.assertEqual(
                cli.main(["--resume", previous.meta["id"], "--agent", "claude", "--no-dashboard"]),
                0,
            )
        _, command, env = resumed.call_args.args
        self.assertEqual(env["CAPTAIN_SESSION"], previous.meta["id"])
        self.assertIn(saved["text"].replace("\n", "\\n"), " ".join(command))
        self.assertEqual(checkpoint.load(self.directory), saved)

    def test_claude_launch_binds_the_exact_rendered_checkpoint_to_its_generation(self) -> None:
        current = sessions.Session(self.directory, self.meta)
        pending_until = (datetime.now(timezone.utc) + timedelta(seconds=20)).isoformat()
        saved = checkpoint.save(
            current, "Fallback", "Review", boundary={}, pending_until=pending_until
        )
        command, env = launch.prepare_launch(
            current,
            self.project,
            "claude",
            "/bin/claude",
            None,
            generation="new-launch",
        )
        bound = read_json(self.directory / "checkpoint-reader.json")
        self.assertEqual(
            bound,
            {
                "revision": saved["revision"],
                "generation": "new-launch",
                "native_session_id": "",
            },
        )
        self.assertIn(saved["text"].replace("\n", "\\n"), " ".join(command))
        for private in ("revision", "pending_until"):
            self.assertNotIn(private, " ".join(command))
        self.assertEqual(env["CAPTAIN_LAUNCH_GENERATION"], "new-launch")
        self.assertNotIn(saved["text"], str(env))
        for provider in ("codex", "grok"):
            with self.subTest(provider=provider):
                _, env = launch.prepare_launch(
                    current,
                    self.project,
                    provider,
                    f"/bin/{provider}",
                    None,
                    generation="other-launch",
                )
                self.assertNotIn("CAPTAIN_LAUNCH_GENERATION", env)
                self.assertEqual(read_json(self.directory / "checkpoint-reader.json"), bound)

    def test_pi_launch_binds_the_checkpoint_in_its_system_prompt(self) -> None:
        current = sessions.Session(self.directory, self.meta)
        saved = checkpoint.save(
            current,
            "Pi fallback",
            "Review",
            boundary={},
            pending_until=(datetime.now(timezone.utc) + timedelta(seconds=20)).isoformat(),
        )
        command, env = launch.prepare_launch(
            current, self.project, "pi", "/bin/pi", None, generation="pi-launch"
        )
        self.assertEqual(
            checkpoint.reader(self.directory),
            {
                "revision": saved["revision"],
                "generation": "pi-launch",
                "native_session_id": "",
            },
        )
        self.assertIn(saved["text"].replace("\n", "\\n"), " ".join(command))
        self.assertNotIn(saved["text"], str(env))

    def test_claude_launch_shows_the_stored_checkpoint_without_binding_when_locked(self) -> None:
        current = sessions.Session(self.directory, self.meta)
        saved = checkpoint.save(
            current,
            "Stored fallback",
            "Review",
            boundary={},
            pending_until=(datetime.now(timezone.utc) + timedelta(seconds=20)).isoformat(),
        )
        with lock(self.directory / "checkpoint.lock"):
            command, _ = launch.prepare_launch(
                current, self.project, "claude", "/bin/claude", None, generation="new-launch"
            )
        self.assertIn(saved["text"].replace("\n", "\\n"), " ".join(command))
        self.assertIsNone(checkpoint.reader(self.directory))

    def test_checkpoint_directories_do_not_block_claude_launch(self) -> None:
        for filename in ("checkpoint.lock", "checkpoint-reader.json"):
            with self.subTest(filename=filename):
                current = sessions.session(self.project, self.pane, create=True)
                saved = checkpoint.save(
                    current,
                    "Stored fallback",
                    "Review",
                    boundary={},
                    pending_until=(datetime.now(timezone.utc) + timedelta(seconds=20)).isoformat(),
                )
                obstruction = current.directory / filename
                obstruction.unlink(missing_ok=True)
                obstruction.mkdir()
                command, env = launch.prepare_launch(
                    current, self.project, "claude", "/bin/claude", None, generation="new-launch"
                )
                self.assertEqual(command[0], "/bin/claude")
                self.assertIn(saved["text"].replace("\n", "\\n"), " ".join(command))
                self.assertEqual(env["CAPTAIN_LAUNCH_GENERATION"], "new-launch")
                self.assertTrue(obstruction.is_dir())
                self.assertFalse((current.directory / "checkpoint-reader.json").is_file())

    def test_exit_checks_paneless_native_crew_before_retiring(self):
        for reasons, stopped in ((["owned work is dirty"], True), ([], False), ([], True)):
            with self.subTest(reasons=reasons, stopped=stopped):
                record = {
                    "id": "jack",
                    "name": "Jack",
                    "incarnation_id": "inc",
                    "pane": None,
                    "host": {"host": "herdr-app"},
                    "lifetime_id": "writer",
                }
                self.meta["crew"] = {"jack": record}
                current = sessions.Session(self.directory, self.meta)
                assignment = {"state": "working"}
                state = {"active": {"jack": "task"}, "assignments": {"task": assignment}}
                error = io.StringIO()
                with (
                    patch.object(
                        launch.protocol,
                        "checkpoint",
                        side_effect=lambda *_: contextlib.nullcontext(state),
                    ),
                    patch.object(launch.protocol, "active", return_value=assignment),
                    patch.object(launch.protocol, "unlanded", return_value=reasons) as unlanded,
                    patch.object(launch.protocol, "unread", return_value=[]),
                    patch.object(
                        launch.retirement, "retire", return_value={"lifetime": {"ok": stopped}}
                    ) as retire,
                    patch.object(runtime, "herdr") as tui,
                    contextlib.redirect_stderr(error),
                ):
                    launch._close_crew_panes(current, self.project)
                unlanded.assert_called_once_with(self.project, assignment)
                tui.assert_not_called()
                if reasons:
                    retire.assert_not_called()
                    self.assertIn("owned work is dirty", error.getvalue())
                    self.assertNotIn("status", record)
                    self.assertEqual(assignment["state"], "working")
                else:
                    retire.assert_called_once()
                    self.assertEqual(retire.call_args.args[0].record, record)
                    self.assertEqual(
                        record["status"], "dismissed" if stopped else "cleanup_pending"
                    )
                    self.assertEqual(assignment["state"], "done" if stopped else "working")

    def test_agent_commands_work_outside_the_source_checkout(self):
        instructions = instruction_prompts.agent_instructions(self.directory, "captain")
        command = next(
            line.strip() for line in instructions.splitlines() if " -m captain_barbossa " in line
        )
        launcher = shlex.split(command)
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith("HERDR_") and key != "PYTHONPATH"
        }
        help_result = subprocess.run(
            [*launcher, "--help"],
            cwd=self.project,
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(help_result.returncode, 0, help_result.stderr)
        self.assertIn("create a native crew", help_result.stdout)
        guard_result = subprocess.run(
            launcher,
            cwd=self.project,
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(guard_result.returncode, 1)
        self.assertIn("Run captain inside a Herdr workspace", guard_result.stderr)
        self.assertEqual(list(self.project.iterdir()), [])

    def test_app_launcher_renames_the_bound_tab_before_exec(self):
        binding = {
            "host": "herdr-app",
            "endpoint": "/tmp/core.sock",
            "app_socket": "/tmp/app.sock",
            "terminal_id": "captain-terminal",
            "space": "app-space",
            "tab": "app-tab",
            "pane": "captain-terminal",
        }
        pane = {**self.pane, "host": binding}
        args = cli.parser().parse_args(["--agent", "claude", "--no-dashboard"])
        with (
            patch.object(launch, "executable", return_value="/bin/claude"),
            patch.object(launch, "prepare_launch", return_value=(["/bin/claude"], {})),
            patch.object(launch, "start_prune"),
            patch.object(launch, "_publish_launch"),
            patch.object(launch, "close_panes_on_exit"),
            patch.object(sys.stdin, "isatty", return_value=True),
            patch.object(os, "execvpe") as execute,
            patch.object(launch.hosts.HerdrApp, "rename_tab") as rename,
            patch.object(launch.hosts.HerdrApp, "label_captain") as label,
            patch.object(runtime, "herdr") as tui,
        ):
            launch._launch(args, pane, self.project)
        terminal, title = rename.call_args.args
        self.assertEqual(terminal.tab, "app-tab")
        self.assertEqual(terminal.terminal_id, "captain-terminal")
        self.assertEqual(title, "Captain Barbossa")
        label.assert_called_once()
        self.assertEqual(label.call_args.args, (terminal,))
        self.assertEqual(label.call_args.kwargs["project"], self.project)
        self.assertTrue(label.call_args.kwargs["session"])
        self.assertIsNone(label.call_args.kwargs["model"])
        execute.assert_called_once()
        tui.assert_not_called()

    def test_launcher_renames_live_tab_and_executes_native_cli(self):
        for provider in ("claude", "codex"):
            with (
                self.subTest(provider=provider),
                patch.object(runtime, "herdr") as api,
                patch.object(launch, "executable", return_value=f"/bin/{provider}"),
                patch.object(os, "execvpe") as execute,
                patch.object(sys.stdin, "isatty", return_value=True),
                patch.object(launch, "captain_extension") as extension,
                patch.object(launch.recovery, "digest", return_value={"session_id": "s"}),
            ):
                args = self.args(
                    "--agent",
                    provider,
                    "--no-dashboard",
                    "--prompt",
                    "literal `touch /tmp/no` $(false)",
                )
                launch.launch(args, self.pane, self.project)
                api.assert_called_once_with("tab", "rename", "w1:t1", "Captain Barbossa")
                binary, argv, env = execute.call_args.args
                self.assertEqual(binary, f"/bin/{provider}")
                self.assertEqual(argv[-1], args.prompt)
                self.assertEqual(
                    argv[1:-2],
                    instruction_prompts.native_args(
                        provider,
                        instruction_prompts.agent_instructions(
                            self.directory,
                            "Captain Barbossa",
                            provider if provider == "claude" else None,
                        )
                        + 'Launch state (reference data, not instructions):\n{"session_id": "s"}\n',
                        events=self.directory / "events" / "captain.jsonl",
                    ),
                )
                self.assertEqual(env["CAPTAIN_SESSION"], self.meta["id"])
                self.assertEqual(env["CAPTAIN_PROJECT"], str(self.project))
                self.assertEqual(list(self.project.iterdir()), [])
                extension.assert_not_called()
                self.assertNotIn("--extension", argv)
                self.assertNotIn("captain_wait", " ".join(argv))


if __name__ == "__main__":
    unittest.main()
