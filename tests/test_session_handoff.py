"""Session-boundary checkpoints with a local fake in place of the model process."""

import io
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from captain_barbossa.commands import launch
from captain_barbossa.foundation import sessions
from captain_barbossa.foundation.runtime import CaptainError
from captain_barbossa.foundation.store import lock, read_json, write_json
from captain_barbossa.lifecycle import captain_hook, checkpoint, session_handoff
from captain_barbossa.native.instructions import hook_command
from tests.home_isolation import SessionCase


class SessionHandoffTests(SessionCase):
    def setUp(self) -> None:
        super().setUp()
        self.current = sessions.session(self.project, self.pane, create=True)
        self.directory = self.current.directory
        (self.directory / "events").mkdir()
        self.current.meta["captain_provider"] = "claude"
        write_json(self.directory / "session.json", self.current.meta)
        write_json(
            self.directory / "captain.json",
            {
                "provider": "claude",
                "generation": "launch-one",
                "terminal_id": "stopped-captain",
            },
        )
        self.transcript = self.root / "transcript.jsonl"
        self.transcript.touch()
        self.event: dict[str, object] = {
            "session_id": "native-one",
            "transcript_path": str(self.transcript),
        }
        self.now = datetime.now(timezone.utc)
        self.prompt = self.root / "model-input"
        self.answer = "State: Reviewed\nNext: Run tests\nOpen: Release?\nKeep: No push"
        self.release = self.root / "release"
        os.mkfifo(self.release)
        self.identity = self.root / "model-identity"
        self.addCleanup(self.wait_for_worker)
        self.child_code = ""
        self.model_script: str | None = None
        self.save_during_turn = False
        self.newer: checkpoint.Checkpoint | None = None
        self.fallback: checkpoint.Checkpoint | None = None
        self.processes: list[subprocess.Popen[bytes]] = []
        self.enterContext(patch.object(session_handoff, "_start", side_effect=self.refine))
        self.model = self.enterContext(
            patch("captain_barbossa.lifecycle.session_handoff.Popen", side_effect=self.spawn)
        )
        self.enterContext(
            patch(
                "captain_barbossa.lifecycle.handoff_provider.executable",
                return_value="/fake/claude",
            )
        )

    def refine(
        self,
        directory: Path,
        previous: checkpoint.Checkpoint | None,
        turns: list[session_handoff.Turn],
        fallback: checkpoint.Checkpoint,
        deadline: float,
        boundary: session_handoff.Boundary,
    ) -> None:
        self.fallback = fallback
        try:
            session_handoff._refine(directory, previous, turns, fallback, deadline, boundary)
        except (CaptainError, OSError, ValueError, subprocess.SubprocessError):
            pass  # Exercise the worker's failure boundary without detaching unit-test fakes.

    def wait_for(self, condition: Callable[[], bool], timeout: float = 5) -> None:
        deadline = time.monotonic() + timeout
        while not condition():
            if time.monotonic() >= deadline:
                self.fail("Timed out waiting for worker evidence")
            time.sleep(0.01)

    def wait_for_worker(self) -> None:
        if self.identity.exists():
            worker = json.loads(self.identity.read_text())["parent"]
            self.wait_for(lambda: self.process_gone(worker), timeout=21)

    def process_gone(self, pid: int) -> bool:
        result = subprocess.run(
            ["ps", "-p", str(pid), "-o", "stat="], capture_output=True, text=True, timeout=2
        )
        return not result.stdout.strip() or result.stdout.strip().startswith("Z")

    def summary_landed(self) -> bool:
        saved = checkpoint.load(self.directory)
        return saved is not None and saved["text"] == self.answer

    def release_model(self) -> None:
        self.wait_for(self.identity.exists)
        with self.release.open("w") as stream:
            stream.write("go")

    def spawn(
        self,
        command: list[str],
        *,
        cwd: str,
        stdin: int,
        stdout: int,
        stderr: int,
        env: dict[str, str],
        start_new_session: bool,
    ) -> subprocess.Popen[bytes]:
        if self.save_during_turn:
            self.newer = checkpoint.save(self.current, "Newer state", "Newer next")
        output = json.dumps(
            {"type": "result", "subtype": "success", "is_error": False, "result": self.answer}
        )
        code = (
            "import sys, time; from pathlib import Path; "
            f"Path({str(self.prompt)!r}).write_text(sys.stdin.read()); "
            + (self.child_code or f"print({output!r})")
        )
        process = subprocess.Popen(
            [sys.executable, "-c", code],
            cwd=cwd,
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
            env=env,
            start_new_session=start_new_session,
        )
        self.processes.append(process)
        return process

    def message(self, role: str, content: object, **extra: object) -> None:
        row = {
            "type": role,
            "sessionId": "native-one",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "message": {"role": role, "content": content},
            **extra,
        }
        with self.transcript.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row) + "\n")

    def native_hook(
        self,
        name: str,
        *,
        crew_id: str = "captain",
        hang: bool = False,
        slow: bool = False,
        blocked: bool = False,
        generation: str = "launch-one",
        **fields: object,
    ) -> subprocess.CompletedProcess[str]:
        binary = self.root / "bin" / "claude"
        binary.parent.mkdir(exist_ok=True)
        output = json.dumps(
            {"type": "result", "subtype": "success", "is_error": False, "result": self.answer}
        )
        binary.write_text(
            self.model_script
            or (
                f"#!{sys.executable}\n"
                "import json, os, signal, subprocess, sys, time\nfrom pathlib import Path\n"
                "child = None\n"
                "if os.environ.get('HANDOFF_TEST_HANG'):\n"
                "    signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                "    child = subprocess.Popen([sys.executable, '-c', "
                "'import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)']).pid\n"
                f"Path({str(self.prompt)!r}).write_text(sys.stdin.read())\n"
                f"Path({str(self.identity)!r}).write_text(json.dumps({{'pid': os.getpid(), "
                "'group': os.getpgrp(), 'parent': os.getppid(), 'session': os.getsid(0), 'child': child, "
                "'argv': sys.argv, 'env': dict(os.environ)}))\n"
                f"if os.environ.get('HANDOFF_TEST_BLOCK'):\n    Path({str(self.release)!r}).read_text()\n"
                "if os.environ.get('HANDOFF_TEST_HANG'):\n    time.sleep(60)\n"
                "if os.environ.get('HANDOFF_TEST_SLOW'):\n    time.sleep(3)\n"
                f"print({output!r})\n"
            )
        )
        binary.chmod(0o700)
        result = subprocess.run(
            hook_command(self.current.events(crew_id)),
            input=json.dumps({**self.event, "hook_event_name": name, **fields}),
            env={
                **os.environ,
                "PATH": f"{binary.parent}{os.pathsep}{os.environ.get('PATH', '')}",
                "HANDOFF_TEST_HANG": "1" if hang else "",
                "HANDOFF_TEST_SLOW": "1" if slow else "",
                "HANDOFF_TEST_BLOCK": "1" if blocked else "",
                "CAPTAIN_LAUNCH_GENERATION": generation,
            },
            cwd=self.root,
            capture_output=True,
            text=True,
            timeout=25,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def test_slow_model_never_delays_the_real_end_hook(self) -> None:
        self.message("user", "Review changes")
        started = time.monotonic()
        result = self.native_hook("SessionEnd", reason="clear", slow=True)
        elapsed = time.monotonic() - started
        print(f"SessionEnd wall time: {elapsed:.3f}s", flush=True)
        self.assertEqual(result.stdout, "")
        self.assertLess(elapsed, 1.0)
        self.assertIn("Last user: Review changes", checkpoint.load(self.directory)["text"])
        self.wait_for(self.summary_landed)

    def test_worker_refuses_to_signal_a_group_it_does_not_own(self) -> None:
        command = [
            sys.executable,
            "-m",
            "captain_barbossa.lifecycle.session_handoff",
            str(self.directory),
            str(time.monotonic() + 5),
        ]
        code = (
            "import subprocess; "
            f"result=subprocess.run({command!r}, input='[]', text=True, capture_output=True); "
            "print(result.returncode)"
        )
        parent = subprocess.run(
            [sys.executable, "-c", code],
            start_new_session=True,
            capture_output=True,
            text=True,
            timeout=6,
        )
        self.assertEqual(parent.returncode, 0)
        self.assertEqual(parent.stdout.strip(), "1")

    def test_worker_survives_native_cli_exit_and_controlling_terminal_close(self) -> None:
        self.message("user", "Review changes")
        self.native_hook("Notification")
        finished = self.root / "hook-finished"
        payload = json.dumps({**self.event, "hook_event_name": "SessionEnd", "reason": "clear"})
        code = (
            "import fcntl,signal,subprocess,termios; from pathlib import Path; "
            "fcntl.ioctl(0, termios.TIOCSCTTY, 0); "
            f"result=subprocess.run({hook_command(self.current.events('captain'))!r}, "
            f"input={payload!r}, text=True); "
            f"Path({str(finished)!r}).write_text(str(result.returncode)); signal.pause()"
        )
        master, slave = os.openpty()
        parent = subprocess.Popen(
            [sys.executable, "-c", code],
            stdin=slave,
            stdout=slave,
            stderr=slave,
            start_new_session=True,
            env={
                **os.environ,
                "HANDOFF_TEST_BLOCK": "1",
                "CAPTAIN_LAUNCH_GENERATION": "launch-one",
                "PATH": f"{self.root / 'bin'}{os.pathsep}{os.environ.get('PATH', '')}",
            },
        )
        os.close(slave)
        try:
            self.wait_for(finished.exists)
            self.assertEqual(finished.read_text(), "0")
            self.wait_for(self.identity.exists)
            identity = json.loads(self.identity.read_text())
            self.assertNotEqual(identity["session"], parent.pid)
        finally:
            os.close(master)
        self.assertEqual(parent.wait(timeout=3), -signal.SIGHUP)
        self.assertFalse(self.process_gone(identity["parent"]))
        self.release_model()
        self.wait_for(self.summary_landed)

    def test_compaction_saves_quietly_and_delivers_the_summary_once(self) -> None:
        for trigger, ready in (("manual", True), ("auto", False)):
            with self.subTest(trigger=trigger, ready=ready):
                self.message("user", "Review before " + trigger + " compaction")
                self.answer = (
                    f"State: {trigger} reviewed\nNext: Test\nOpen: Release?\nKeep: No push"
                )
                started = time.monotonic()
                result = self.native_hook("PreCompact", trigger=trigger, blocked=True)
                self.assertEqual(result.stdout, "")
                self.assertLess(time.monotonic() - started, 1.0)
                fallback = checkpoint.load(self.directory)
                self.assertIsNotNone(fallback)
                self.assertIn("Review before " + trigger, fallback["text"])
                self.wait_for(self.identity.exists)
                if ready:
                    self.release_model()
                    self.wait_for(self.summary_landed)
                reply = json.loads(self.native_hook("SessionStart", source="compact").stdout)
                brief = reply["hookSpecificOutput"]["additionalContext"]
                expected = self.answer if ready else fallback["text"]
                self.assertIn(expected.replace("\n", " | "), brief)
                self.assertNotIn("Previous chat transcript", brief)
                if not ready:
                    self.assertEqual(self.native_hook("UserPromptSubmit").stdout, "")
                    self.release_model()
                    self.wait_for(self.summary_landed)
                    reply = json.loads(self.native_hook("UserPromptSubmit").stdout)
                    self.assertIn(self.answer, reply["hookSpecificOutput"]["additionalContext"])
                self.assertEqual(self.native_hook("UserPromptSubmit").stdout, "")
                self.wait_for_worker()
                self.identity.unlink()

    def test_real_clear_hook_saves_then_reload_shows_the_fresh_checkpoint(self) -> None:
        self.message("user", "Run tests without pushing")
        detail = "The exact label is Release Canary."
        self.message("assistant", "Reviewed the diff. " * 50 + detail)
        self.message("user", [{"type": "tool_result", "content": "hidden tool output"}])
        self.assertEqual(self.native_hook("SessionEnd", reason="clear", blocked=True).stdout, "")
        self.wait_for(self.identity.exists)
        fallback = checkpoint.load(self.directory)
        self.assertIn("Last user: Run tests without pushing", fallback["text"])
        self.assertNotIn("hidden tool output", self.prompt.read_text())
        self.event.update(session_id="native-two", transcript_path=str(self.root / "next.jsonl"))
        reloaded = json.loads(self.native_hook("SessionStart", source="clear").stdout)
        brief = reloaded["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Last user: Run tests without pushing", brief)
        started = time.monotonic()
        self.assertEqual(self.native_hook("UserPromptSubmit").stdout, "")
        print(f"UserPromptSubmit pending: {time.monotonic() - started:.3f}s", flush=True)
        self.release_model()
        self.wait_for(self.summary_landed)
        saved = checkpoint.load(self.directory)
        self.assertEqual(saved["native_session_id"], "native-one")
        self.assertEqual(saved["revision"], fallback["revision"])
        self.assertNotIn("refines", saved)
        self.assertNotIn("pending_until", saved)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [
                pool.submit(
                    subprocess.run,
                    hook_command(self.current.events("captain")),
                    input=json.dumps({**self.event, "hook_event_name": "UserPromptSubmit"}),
                    capture_output=True,
                    text=True,
                    timeout=3,
                    env={**os.environ, "CAPTAIN_LAUNCH_GENERATION": "launch-one"},
                )
                for _ in range(2)
            ]
            delivered = [future.result().stdout for future in results]
        self.assertEqual(sum(bool(body) for body in delivered), 1)
        body = json.loads(next(body for body in delivered if body))
        self.assertIn(self.answer, body["hookSpecificOutput"]["additionalContext"])
        self.assertFalse((self.directory / "checkpoint-reader.json").exists())
        started = time.monotonic()
        self.assertEqual(self.native_hook("UserPromptSubmit").stdout, "")
        print(f"UserPromptSubmit no pending: {time.monotonic() - started:.3f}s", flush=True)
        self.assertNotIn(detail, brief)
        self.assertNotIn(detail, body["hookSpecificOutput"]["additionalContext"])
        lines = brief.splitlines()
        self.assertTrue(lines[1].startswith("Checkpoint: "))
        self.assertEqual(
            lines[2],
            f"Previous chat transcript (JSONL): {self.transcript}. "
            "If a detail is missing here, check its last messages before saying you do not know.",
        )
        pointer = self.directory / "checkpoint-transcript.json"
        self.assertEqual(read_json(pointer), str(self.transcript))
        self.assertEqual(pointer.stat().st_mode & 0o777, 0o600)

    def test_clear_keeps_the_last_real_transcript_without_a_checkpoint(self) -> None:
        self.message("assistant", "Brief greeting, not enough for a summary.")
        self.assertEqual(self.native_hook("SessionEnd", reason="clear").stdout, "")
        self.assertIsNone(checkpoint.load(self.directory))
        previous = self.transcript
        self.transcript = self.root / "tool-only.jsonl"
        self.event.update(session_id="native-two", transcript_path=str(self.transcript))
        self.message("user", [{"type": "tool_result"}], sessionId="native-two")
        self.message("user", "Not conversation", sessionId="native-two", isMeta=True)
        label = "Previous chat transcript (JSONL)"
        with self.subTest(boundary="short chat"):
            reloaded = self.native_hook("SessionStart", source="clear").stdout
            self.assertIn(f"{label}: {previous}.", reloaded)
        self.assertEqual(self.native_hook("SessionEnd", reason="clear").stdout, "")
        self.event.update(session_id="native-three", transcript_path=str(self.root / "new.jsonl"))
        with self.subTest(boundary="tool-only chat"):
            reloaded = self.native_hook("SessionStart", source="clear").stdout
            self.assertIn(f"{label}: {previous}.", reloaded)
        for source in ("startup", "resume", "compact"):
            with self.subTest(source=source):
                self.assertNotIn(label, self.native_hook("SessionStart", source=source).stdout)
        previous.unlink()
        self.assertNotIn(label, self.native_hook("SessionStart", source="clear").stdout)

    def test_clipped_tool_tail_remembers_this_transcript_instead_of_an_older_chat(self) -> None:
        write_json(self.directory / checkpoint.TRANSCRIPT_POINTER, str(self.transcript))
        self.transcript = self.root / "clipped.jsonl"
        self.event["transcript_path"] = str(self.transcript)
        self.message("user", "Conversation before the bounded tail")
        self.message(
            "user",
            [{"type": "tool_result", "content": "x" * session_handoff.TRANSCRIPT_BYTES}],
        )
        self.message("assistant", [{"type": "tool_use", "name": "Read"}])
        self.assertFalse(session_handoff.update(self.directory, self.event, 5))
        self.assertEqual(checkpoint.previous_transcript(self.directory), str(self.transcript))
        self.assertIsNone(checkpoint.load(self.directory))
        self.model.assert_not_called()

    def test_clear_remembers_conversation_already_covered_by_a_checkpoint(self) -> None:
        self.message("user", "Review the diff")
        saved = checkpoint.save(self.current, "Reviewed", "Report findings")
        self.assertEqual(self.native_hook("SessionEnd", reason="clear").stdout, "")
        self.assertEqual(checkpoint.load(self.directory), saved)
        reloaded = self.native_hook("SessionStart", source="clear", session_id="native-two").stdout
        self.assertIn(f"Previous chat transcript (JSONL): {self.transcript}.", reloaded)

    def test_clear_remembers_the_transcript_if_the_save_is_refused_or_fails(self) -> None:
        for case, text in (("secret", "password=not-a-real-secret"), ("failure", "Review changes")):
            with self.subTest(case=case):
                self.transcript = self.root / f"{case}.jsonl"
                self.event["transcript_path"] = str(self.transcript)
                self.message("user", text)
                event = {**self.event, "hook_event_name": "SessionEnd", "reason": "clear"}
                with (
                    patch.dict(os.environ, {"CAPTAIN_LAUNCH_GENERATION": "launch-one"}),
                    patch.object(checkpoint, "save", side_effect=OSError("disk error")) as save,
                ):
                    captain_hook.run([str(self.current.events("captain")), json.dumps(event)])
                self.assertEqual(save.call_count, int(case == "failure"))
                self.assertIsNone(checkpoint.load(self.directory))
                reloaded = self.native_hook(
                    "SessionStart", source="clear", session_id="native-two"
                ).stdout
                self.assertIn(f"Previous chat transcript (JSONL): {self.transcript}.", reloaded)
                self.assertNotIn("not-a-real-secret", reloaded)

    def test_real_exit_hook_times_out_and_saves_fallback(self) -> None:
        self.message("user", "Review changes")
        self.message("assistant", "Ready for review")
        start = time.monotonic()
        result = self.native_hook("SessionEnd", reason="prompt_input_exit", hang=True)
        self.assertLess(time.monotonic() - start, 1)
        self.assertEqual(result.stdout, "")
        self.wait_for(self.identity.exists)
        saved = checkpoint.load(self.directory)
        self.assertIn("Last user: Review changes", saved["text"])
        self.assertIn("Last reply: Ready for review", saved["text"])
        identity = json.loads(self.identity.read_text())
        self.assertEqual(identity["group"], identity["parent"])
        self.assertEqual(identity["session"], identity["group"])
        self.assertNotEqual(identity["session"], os.getsid(0))
        for pid in (identity["pid"], identity["child"], identity["parent"]):
            self.wait_for(lambda: self.process_gone(pid), timeout=21)
        self.assertLess(time.monotonic() - start, 21)
        self.assertEqual(checkpoint.load(self.directory), saved)

    def test_real_newer_save_wins_and_is_not_delivered_as_a_late_summary(self) -> None:
        previous = checkpoint.save(self.current, "Original", "Review", "Release?", "No push")
        self.message("user", "Review changes")
        self.native_hook("SessionEnd", reason="clear", blocked=True)
        self.wait_for(self.identity.exists)
        prompt = json.loads(self.prompt.read_text().split("DATA:\n", 1)[1])
        self.assertEqual(prompt["previous"], previous["text"])
        identity = json.loads(self.identity.read_text())
        self.assertNotIn("Review changes", json.dumps(identity))
        self.event["session_id"] = "native-two"
        self.native_hook("SessionStart", source="clear")
        newer = checkpoint.save(self.current, "New chat state", "Different next step")
        self.release_model()
        self.wait_for(lambda: self.process_gone(identity["parent"]))
        self.assertEqual(checkpoint.load(self.directory), newer)
        self.assertEqual(list(self.directory.glob("checkpoint-handoff-*.json")), [])
        self.assertEqual(self.native_hook("UserPromptSubmit").stdout, "")

    def test_summary_loaded_at_start_is_not_repeated_or_delivered_to_another_chat(self) -> None:
        self.message("user", "Review changes")
        self.native_hook("SessionEnd", reason="clear", blocked=True)
        self.release_model()
        self.wait_for(self.summary_landed)
        self.event["session_id"] = "native-two"
        loaded = self.native_hook("SessionStart", source="clear")
        self.assertIn("State: Reviewed", loaded.stdout)
        self.assertEqual(self.native_hook("UserPromptSubmit").stdout, "")
        self.assertEqual(self.native_hook("UserPromptSubmit", session_id="unrelated").stdout, "")

    def test_resumed_session_delivers_its_pending_exit_summary_once(self) -> None:
        self.message("user", "Review changes")
        self.native_hook("SessionEnd", reason="prompt_input_exit", blocked=True)
        self.wait_for(self.identity.exists)
        fallback = checkpoint.load(self.directory)
        command, _ = launch.prepare_launch(
            self.current,
            self.project,
            "claude",
            "/bin/claude",
            None,
            generation="restart",
        )
        bound = checkpoint.reader(self.directory)
        self.assertEqual(checkpoint.load(self.directory), fallback)
        self.assertEqual(bound["revision"], fallback["revision"])
        self.assertIn("Last user: Review changes", " ".join(command))
        self.event["session_id"] = "native-restart"
        # A failed/unpublished launch cannot bind its native chat.
        self.assertEqual(
            self.native_hook("SessionStart", source="startup", generation="restart").stdout, ""
        )
        self.assertEqual(checkpoint.reader(self.directory)["native_session_id"], "")
        write_json(
            self.directory / "captain.json",
            {"provider": "claude", "generation": "restart", "terminal_id": "stopped-captain"},
        )
        self.native_hook("SessionStart", source="startup", generation="restart")
        self.release_model()
        self.wait_for(self.summary_landed)
        self.assertEqual(
            self.native_hook("UserPromptSubmit", generation="restart", session_id="other").stdout,
            "",
        )
        self.assertEqual(self.native_hook("UserPromptSubmit", generation="stale").stdout, "")
        delivered = self.native_hook("UserPromptSubmit", generation="restart")
        self.assertIn(
            self.answer, json.loads(delivered.stdout)["hookSpecificOutput"]["additionalContext"]
        )
        self.assertIsNone(checkpoint.reader(self.directory))
        self.assertEqual(self.native_hook("UserPromptSubmit", generation="restart").stdout, "")
        checkpoint.save(self.current, "Newer work", "Do not deliver this")
        self.assertEqual(self.native_hook("UserPromptSubmit", generation="restart").stdout, "")

    def test_same_session_keeps_questions_and_constraints_after_clear_model_failure(self) -> None:
        original = checkpoint.save(self.current, "Reviewed A", "Review", "Release?", "No push")
        compact = self.native_hook("SessionStart", source="compact")
        self.assertIn("Open: Release?", compact.stdout)
        self.assertIn("Keep: No push", compact.stdout)
        self.message("user", "Check B changes")
        self.child_code = "sys.exit(1)"
        self.assertTrue(session_handoff.update(self.directory, self.event, 20))
        prompt = json.loads(self.prompt.read_text().split("DATA:\n", 1)[1])
        self.assertEqual(prompt["previous"], original["text"])
        fallback = checkpoint.load(self.directory)
        self.assertIn("Open: Release?", fallback["text"])
        self.assertIn("Keep: No push", fallback["text"])
        command, _ = launch.prepare_launch(
            self.current, self.project, "claude", "/bin/claude", None
        )
        self.assertIn("Open: Release?", " ".join(command))
        self.assertIn("Keep: No push", " ".join(command))
        self.assertIn("Check B changes", " ".join(command))

    def test_compact_flush_crossing_the_deadline_delivers_the_refinement_once(self) -> None:
        self.message("user", "Review changes")
        self.native_hook("SessionEnd", reason="prompt_input_exit", blocked=True)
        self.wait_for(self.identity.exists)
        deadline = datetime.fromisoformat(checkpoint.load(self.directory)["pending_until"])
        events = str(self.current.events("captain"))
        output = io.StringIO()
        with (
            patch.dict(os.environ, {"CAPTAIN_LAUNCH_GENERATION": "launch-one"}),
            patch.object(checkpoint, "datetime", wraps=datetime) as clock,
        ):
            clock.now.return_value = deadline - timedelta(seconds=1)

            def finish_during_flush() -> None:
                self.release_model()
                clock.now.return_value = deadline + timedelta(seconds=1)

            with (
                patch.object(output, "flush", side_effect=finish_during_flush),
                patch("sys.stdout", output),
            ):
                captain_hook.run(
                    [
                        events,
                        json.dumps(
                            {**self.event, "hook_event_name": "SessionStart", "source": "compact"}
                        ),
                    ]
                )
            self.assertIn("Last user: Review changes", output.getvalue())
            self.assertNotIn("State: Reviewed", output.getvalue())
            self.wait_for(self.summary_landed)
            prompt = json.dumps({**self.event, "hook_event_name": "UserPromptSubmit"})
            with patch("sys.stdout", io.StringIO()) as delivered:
                captain_hook.run([events, prompt])
            self.assertIn("State: Reviewed", delivered.getvalue())
            with patch("sys.stdout", io.StringIO()) as repeated:
                captain_hook.run([events, prompt])
            self.assertEqual(repeated.getvalue(), "")

    def test_failed_context_flush_keeps_the_binding_for_retry(self) -> None:
        self.message("user", "Review changes")
        self.native_hook("SessionEnd", reason="clear", blocked=True)
        self.wait_for(self.identity.exists)
        self.event["session_id"] = "reader"
        self.native_hook("SessionStart", source="clear")
        self.release_model()
        self.wait_for(self.summary_landed)
        bound = checkpoint.reader(self.directory)
        for kind in ("SessionStart", "UserPromptSubmit"):
            output = io.StringIO()
            with (
                self.subTest(kind=kind),
                patch.object(output, "flush", side_effect=OSError("closed output")),
                patch("sys.stdout", output),
            ):
                captain_hook.run(
                    [
                        str(self.current.events("captain")),
                        json.dumps({**self.event, "hook_event_name": kind, "source": "compact"}),
                    ]
                )
                self.assertIn("State: Reviewed", output.getvalue())
                self.assertEqual(checkpoint.reader(self.directory), bound)
        self.assertIn("State: Reviewed", self.native_hook("UserPromptSubmit").stdout)
        self.assertFalse((self.directory / "checkpoint-reader.json").exists())
        self.assertEqual(self.native_hook("UserPromptSubmit").stdout, "")

    def test_deleted_session_is_not_recreated_when_the_model_finishes(self) -> None:
        self.message("user", "Review changes")
        self.native_hook("SessionEnd", reason="clear", blocked=True)
        self.wait_for(self.identity.exists)
        worker = json.loads(self.identity.read_text())["parent"]
        shutil.rmtree(self.directory)
        self.release_model()
        self.wait_for(lambda: self.process_gone(worker))
        self.assertFalse(self.directory.exists())

    def test_worker_stamps_git_before_the_model_without_delaying_the_hook(self) -> None:
        for args in (
            ("init", "-b", "handoff"),
            (
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.test",
                "commit",
                "--allow-empty",
                "-m",
                "base",
            ),
        ):
            subprocess.run(["git", "-C", str(self.project), *args], check=True, capture_output=True)
        (self.project / "untracked.txt").write_text("pending work")
        head = subprocess.run(
            ["git", "-C", str(self.project), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        self.message("user", "Review changes")
        self.native_hook("SessionEnd", reason="clear", blocked=True)
        self.wait_for(self.identity.exists)
        self.assertEqual(checkpoint.load(self.directory)["branch"], "")
        (self.project / "after-model.txt").write_text("later work")
        self.release_model()
        self.wait_for(self.summary_landed)
        saved = checkpoint.load(self.directory)
        self.assertEqual(saved["branch"], "handoff")
        self.assertEqual(saved["head"], head)
        self.assertEqual(saved["files"], ["untracked.txt"])
        prompt = self.prompt.read_text()
        data = json.loads(prompt.split("DATA:\n", 1)[1])
        self.assertEqual(data["checkout"], {"branch": "handoff", "changed_file_count": 1})
        self.assertIn("never your own directory or environment", prompt)

    def test_hung_git_is_reaped_and_the_model_summary_still_saves(self) -> None:
        subprocess.run(["git", "-C", str(self.project), "init"], check=True, capture_output=True)
        identities = self.root / "git-processes"
        binary = self.root / "fake-git"
        binary.write_text(
            f"#!{sys.executable}\nimport json,os,subprocess,sys,time\n"
            "child=subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
            f"with open({str(identities)!r}, 'a') as stream:\n"
            "    stream.write(json.dumps([os.getpid(),child.pid])+'\\n')\n"
            "time.sleep(60)\n"
        )
        binary.chmod(0o700)
        self.native_hook("Notification")
        fallback = checkpoint.save(self.current, "Fallback", "Review", boundary=self.event)
        boundary = {
            "at": fallback["at"],
            "native_session_id": "native-one",
            "generation": "launch-one",
        }
        deadline = time.monotonic() + 20
        code = (
            "from pathlib import Path; from captain_barbossa.lifecycle import checkpoint,session_handoff; "
            f"checkpoint.GIT=Path({str(binary)!r}); "
            f"session_handoff._worker(Path({str(self.directory)!r}), {deadline!r})"
        )
        process = subprocess.Popen(
            [sys.executable, "-c", code],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            start_new_session=True,
            text=True,
            env={
                **os.environ,
                "PATH": f"{self.root / 'bin'}{os.pathsep}{os.environ.get('PATH', '')}",
            },
        )
        _, error = process.communicate(
            json.dumps(
                [
                    None,
                    [{"role": "user", "text": "Review changes"}],
                    fallback,
                    boundary,
                ]
            ),
            timeout=21,
        )
        self.assertEqual(error, "")
        self.assertEqual(checkpoint.load(self.directory)["text"], self.answer)
        recorded = [json.loads(line) for line in identities.read_text().splitlines()]
        self.assertEqual(len(recorded), 3)
        for pair in recorded:
            for pid in pair:
                self.assertTrue(self.process_gone(pid))
        self.assertLess(time.monotonic(), deadline)

    def test_expired_reader_is_removed_but_a_completed_refinement_is_delivered_first(self) -> None:
        self.message("user", "Review changes")
        self.native_hook("SessionEnd", reason="clear", blocked=True)
        self.wait_for(self.identity.exists)
        self.native_hook("SessionStart", source="clear", session_id="reader")
        path = self.directory / "checkpoint-reader.json"
        bound = checkpoint.reader(self.directory)
        self.assertNotIn("pending_until", read_json(path))
        write_json(path, {**bound, "pending_until": (self.now - timedelta(seconds=1)).isoformat()})
        self.assertEqual(checkpoint.reader(self.directory), bound)
        deadline = datetime.fromisoformat(checkpoint.load(self.directory)["pending_until"])
        prompt = json.dumps(
            {**self.event, "hook_event_name": "UserPromptSubmit", "session_id": "reader"}
        )
        with (
            patch.dict(os.environ, {"CAPTAIN_LAUNCH_GENERATION": "launch-one"}),
            patch.object(checkpoint, "datetime", wraps=datetime) as clock,
        ):
            clock.now.return_value = deadline - timedelta(seconds=1)
            with patch("sys.stdout", io.StringIO()) as output:
                captain_hook.run([str(self.current.events("captain")), prompt])
            self.assertEqual(output.getvalue(), "")
            self.assertEqual(checkpoint.reader(self.directory), bound)
            clock.now.return_value = deadline + timedelta(seconds=1)
            with patch("sys.stdout", io.StringIO()) as output:
                captain_hook.run([str(self.current.events("captain")), prompt])
            self.assertEqual(output.getvalue(), "")
            self.assertFalse(path.exists())
            self.native_hook("SessionStart", source="clear", session_id="reader")
            self.release_model()
            self.wait_for(self.summary_landed)
            with patch("sys.stdout", io.StringIO()) as output:
                captain_hook.run([str(self.current.events("captain")), prompt])
            self.assertIn("State: Reviewed", output.getvalue())
            self.assertFalse(path.exists())

    def test_finished_summary_waits_for_a_concurrent_brief_within_the_deadline(self) -> None:
        self.message("user", "Review changes")
        self.native_hook("SessionEnd", reason="clear", blocked=True)
        self.wait_for(self.identity.exists)
        with lock(self.directory / "checkpoint.lock"):
            self.release_model()
            model = json.loads(self.identity.read_text())["pid"]
            self.wait_for(lambda: self.process_gone(model))
            held_until = time.monotonic() + 0.7
            self.wait_for(lambda: time.monotonic() >= held_until)
        self.wait_for(self.summary_landed)

    def test_failed_handoff_cannot_deliver_a_later_refinement_of_a_full_checkpoint(self) -> None:
        keep = "k" * (checkpoint.TEXT_LIMIT - len(checkpoint._text("Full", "Review", "?", "")))
        checkpoint.save(self.current, "Full", "Review", "?", keep)
        self.message("user", "Request A")
        self.child_code = "sys.exit(1)"
        self.assertTrue(session_handoff.update(self.directory, self.event, 5))
        first = checkpoint.load(self.directory)
        self.native_hook("SessionStart", source="clear", session_id="reader-A")
        self.message("user", "Request B", sessionId="resumed-elsewhere")
        self.child_code = ""
        self.assertTrue(
            session_handoff.update(
                self.directory,
                {**self.event, "session_id": "resumed-elsewhere"},
                5,
            )
        )
        self.assertNotEqual(checkpoint.load(self.directory)["revision"], first["revision"])
        self.assertEqual(self.native_hook("UserPromptSubmit", session_id="reader-A").stdout, "")
        self.assertFalse((self.directory / "checkpoint-reader.json").exists())

    def test_consumed_binding_never_follows_a_second_refinement(self) -> None:
        self.answer = checkpoint._text(
            "Full",
            "Review",
            "?",
            "k" * (checkpoint.TEXT_LIMIT - len(checkpoint._text("Full", "Review", "?", ""))),
        )
        self.message("user", "Request A")
        self.native_hook("SessionEnd", reason="clear", blocked=True)
        self.wait_for(self.identity.exists)
        self.native_hook("SessionStart", source="clear", session_id="reader-A")
        self.release_model()
        self.wait_for(self.summary_landed)
        self.assertIn(
            "State: Full", self.native_hook("UserPromptSubmit", session_id="reader-A").stdout
        )
        self.assertFalse((self.directory / "checkpoint-reader.json").exists())
        self.message("user", "Request B", sessionId="resumed-elsewhere")
        self.answer = "State: New work\nNext: Review B\nOpen: \nKeep: "
        self.assertTrue(
            session_handoff.update(
                self.directory,
                {**self.event, "session_id": "resumed-elsewhere"},
                5,
            )
        )
        self.assertEqual(self.native_hook("UserPromptSubmit", session_id="reader-A").stdout, "")

    def test_real_resume_and_crew_end_hooks_do_not_summarize(self) -> None:
        self.message("user", "Review changes")
        self.current.meta["crew"]["jack"] = {
            "name": "Jack",
            "provider": "claude",
            "incarnation_id": "first",
        }
        write_json(self.current.meta_path, self.current.meta)
        for crew_id, reason in (("captain", "resume"), ("jack-first", "clear")):
            with self.subTest(crew_id=crew_id, reason=reason):
                result = self.native_hook("SessionEnd", crew_id=crew_id, reason=reason)
                self.assertEqual(result.stdout, "")
                self.assertFalse(self.prompt.exists())
                self.assertIsNone(checkpoint.load(self.directory))
                self.assertTrue(self.current.events(crew_id).exists())

    def test_pi_boundary_summarizes_only_active_text_with_the_private_cheap_command(self) -> None:
        self.current.meta["captain_provider"] = "pi"
        write_json(self.current.meta_path, self.current.meta)
        self.event.update(provider="pi", leaf_id="reply")
        rows = [
            {
                "type": "message",
                "id": "user",
                "parentId": None,
                "message": {"role": "user", "content": "Review the pi changes"},
            },
            {
                "type": "message",
                "id": "abandoned",
                "parentId": "user",
                "message": {"role": "user", "content": "password=abandoned"},
            },
            {
                "type": "custom_message",
                "id": "injected",
                "parentId": "user",
                "content": "password=injected",
            },
            {
                "type": "message",
                "id": "tool",
                "parentId": "injected",
                "message": {"role": "toolResult", "content": "password=tool"},
            },
            {
                "type": "message",
                "id": "reply",
                "parentId": "tool",
                "message": {
                    "role": "assistant",
                    "content": [
                        {"type": "thinking", "thinking": "private reasoning"},
                        {"type": "toolCall", "arguments": {"private": "tool input"}},
                        {"type": "text", "text": "The diff is reviewed"},
                    ],
                },
            },
        ]
        self.transcript.write_text(
            "".join(
                json.dumps({**row, "timestamp": datetime.now(timezone.utc).isoformat()}) + "\n"
                for row in rows
            )
        )
        output = json.dumps(
            {
                "type": "turn_end",
                "message": {
                    "stopReason": "stop",
                    "content": [{"type": "text", "text": self.answer}],
                },
            }
        )
        self.child_code = f"print({output!r})"
        with patch(
            "captain_barbossa.lifecycle.handoff_provider.resolve_model", return_value="cheap-pi"
        ):
            self.assertTrue(session_handoff.update(self.directory, self.event, 5))
        self.assertEqual(checkpoint.load(self.directory)["text"], self.answer)
        payload = json.loads(self.prompt.read_text().split("DATA:\n", 1)[1])
        self.assertEqual(
            payload["conversation"],
            [
                {"role": "user", "text": "Review the pi changes"},
                {"role": "assistant", "text": "The diff is reviewed"},
            ],
        )
        args, kwargs = self.model.call_args
        command = args[0]
        for flag in (
            "--no-session",
            "--no-context-files",
            "--no-extensions",
            "--no-mcp",
            "--no-skills",
            "--no-prompt-templates",
        ):
            self.assertIn(flag, command)
        self.assertEqual(command[command.index("--model") + 1], "cheap-pi")
        self.assertEqual(command[command.index("--thinking") + 1], "off")
        self.assertEqual(command[command.index("--tools") + 1], "")
        self.assertFalse(any(key.startswith("CAPTAIN_") for key in kwargs["env"]))
        self.assertNotIn("Review the pi changes", " ".join(command))

    def test_no_new_conversation_never_calls_model(self) -> None:
        with patch("captain_barbossa.lifecycle.session_handoff.Popen") as model:
            self.assertFalse(session_handoff.update(self.directory, self.event, 5))
            saved = checkpoint.save(self.current, "Reviewed", "Run tests", "Release?", "No push")
            self.assertIsNotNone(saved)
            self.message(
                "user", "Already saved", timestamp=(self.now - timedelta(days=1)).isoformat()
            )
            self.message("assistant", [{"type": "tool_use", "name": "Read"}])
            self.message("user", [{"type": "tool_result", "content": "private tool output"}])
            self.message("user", "hook only", isMeta=True)
            self.message("assistant", "sidechain only", isSidechain=True)
            self.assertFalse(session_handoff.update(self.directory, self.event, 5))
            self.assertEqual(checkpoint.load(self.directory), saved)
            model.assert_not_called()

    def test_only_new_conversation_goes_to_one_toolless_private_turn(self) -> None:
        previous = checkpoint.save(self.current, "Reviewing", "Read diff", "Release?", "No push")
        self.message("user", "old request", timestamp=self.now.isoformat())
        self.message("user", "Run tests\n<system-reminder>private reminder</system-reminder>")
        self.message(
            "assistant",
            [
                {"type": "thinking", "thinking": "private reasoning"},
                {"type": "tool_use", "name": "Read", "input": {"secret": "private tool"}},
                {"type": "text", "text": "Reviewed\x00 the diff"},
            ],
        )
        self.message("user", "<local-command-stdout>private output</local-command-stdout>")
        self.message("user", "<session-start-hook>private hook</session-start-hook>")
        self.message("assistant", "private sidechain", isSidechain=True)
        self.message("user", "private other session", sessionId="another")
        self.message("user", "private meta", isMeta=True)
        self.message("user", [{"type": "tool_result", "content": "private tool result"}])
        self.message("assistant", "private unclocked", timestamp=None)
        with patch.dict(os.environ, {"CAPTAIN_SECRET_FOR_TEST": "must not propagate"}):
            self.assertTrue(session_handoff.update(self.directory, self.event, 5))
        self.model.assert_called_once()
        args, options = self.model.call_args
        command = args[0]
        for flag in ("--no-session-persistence", "--strict-mcp-config", "--disable-slash-commands"):
            self.assertIn(flag, command)
        self.assertEqual(command[command.index("--tools") + 1], "")
        self.assertTrue(json.loads(command[command.index("--settings") + 1])["disableAllHooks"])
        self.assertEqual(command[command.index("--max-turns") + 1], "1")
        self.assertEqual(command[command.index("--setting-sources") + 1], "")
        self.assertEqual(options["stdin"], subprocess.PIPE)
        self.assertEqual(options["stderr"], subprocess.DEVNULL)
        self.assertFalse(options["start_new_session"])  # The detached worker owns the group.
        self.assertFalse(any(name.startswith("CAPTAIN_") for name in options["env"]))
        self.assertNotEqual(options["cwd"], str(self.project))
        prompt = self.prompt.read_text()
        self.assertIn(previous["text"], json.loads(prompt.split("DATA:\n", 1)[1])["previous"])
        self.assertIn("Run tests", prompt)
        self.assertIn("Reviewed the diff", prompt)
        self.assertIn(
            "Each line at most 30 words, telegraphic: State has branch and what is uncommitted, "
            "tested or released; Next the one or two next actions; Open only unanswered "
            "questions; Keep only decisions and limits still in force. Leave out history, "
            "file lists and test counts.",
            prompt,
        )
        for instruction in (
            "Keep exact names, labels and values the next chat needs.",
            "Never say something was tested or confirmed unless the conversation says so.",
        ):
            with self.subTest(instruction=instruction):
                self.assertIn(instruction, prompt.split("DATA:\n", 1)[0])
        self.assertNotIn("At most 1000 characters total.", prompt)
        self.assertNotIn("private", prompt)
        self.assertNotIn("old request", prompt)
        self.assertNotIn("Run tests", " ".join(command))
        saved = checkpoint.load(self.directory)
        self.assertIsNotNone(saved)
        self.assertEqual(saved["text"], self.answer)
        self.assertFalse(session_handoff.update(self.directory, self.event, 5))
        self.model.assert_called_once()

    def test_large_crew_metadata_still_saves_and_refines_the_handoff(self) -> None:
        self.current.meta["crew"] = {str(index): {"task": "x" * 8000} for index in range(17)}
        write_json(self.current.meta_path, self.current.meta)
        self.assertGreater(self.current.meta_path.stat().st_size, 128 * 1024)
        self.message("user", "Review changes")
        self.assertTrue(session_handoff.update(self.directory, self.event, 5))
        self.assertIn("Review changes", self.fallback["text"])
        self.assertEqual(checkpoint.load(self.directory)["text"], self.answer)
        self.model.assert_called_once()

    def test_worker_payload_fits_bounded_unicode_text_and_checkpoint_paths(self) -> None:
        keep = "k" * (checkpoint.TEXT_LIMIT - len(checkpoint._text("Full", "Review", "?", "")))
        previous = checkpoint.save(self.current, "Full", "Review", "?", keep)
        previous["files"] = [f"{number}/" + "😀" * 180 for number in range(checkpoint.FILE_LIMIT)]
        write_json(self.directory / "checkpoint.json", previous)
        self.assertEqual(checkpoint.load(self.directory), previous)
        for role in ("user", "assistant", "assistant"):
            self.message(role, "😀" * session_handoff.TURN_CHARS)
        self.native_hook("SessionEnd", reason="clear", blocked=True)
        self.wait_for(self.identity.exists)
        self.assertEqual(
            len(json.loads(self.prompt.read_text().split("DATA:\n", 1)[1])["conversation"]), 3
        )
        self.release_model()
        self.wait_for(self.summary_landed)

    def test_bounded_input_always_retains_last_user_and_newest_reply(self) -> None:
        self.message("user", "older request " * 1000)
        self.message("user", "most recent user request")
        for number in range(30):
            self.message("assistant", f"reply {number}: " + "detail " * 1000)
        self.message("assistant", "newest reply")
        self.assertTrue(session_handoff.update(self.directory, self.event, 5))
        turns = json.loads(self.prompt.read_text().split("DATA:\n", 1)[1])["conversation"]
        self.assertEqual(turns[0], {"role": "user", "text": "most recent user request"})
        self.assertEqual(turns[-1], {"role": "assistant", "text": "newest reply"})
        self.assertLessEqual(sum(len(turn["text"]) for turn in turns), session_handoff.TEXT_CHARS)
        self.assertLessEqual(len(turns), session_handoff.TURNS)

    def test_long_model_summary_shortens_keep_then_state_without_losing_next_or_open(self) -> None:
        for state in ("Reviewed on main", "Reviewed on main " + "tested " * 180):
            with self.subTest(state_words=len(state.split())):
                keep = "No pushing without approval " * 100
                self.answer = f"State: {state}\nNext: Review the diff\nOpen: Release?\nKeep: {keep}"
                self.message("user", "Review without publishing")
                self.assertTrue(session_handoff.update(self.directory, self.event, 5))
                text = checkpoint.load(self.directory)["text"]
                self.assertLessEqual(len(text), checkpoint.TEXT_LIMIT)
                state_line, next_line, open_line, keep_line = text.splitlines()
                self.assertEqual(next_line, "Next: Review the diff")
                self.assertEqual(open_line, "Open: Release?")
                shortened = state_line.removeprefix("State: ")
                self.assertTrue(state == shortened or state.startswith(shortened + " "))
                kept = keep_line.removeprefix("Keep: ")
                self.assertTrue(not kept or keep.startswith(kept + " "))
                if len(state) < checkpoint.TEXT_LIMIT:
                    self.assertEqual(shortened, state)
                    self.assertTrue(kept)
                else:
                    self.assertEqual(kept, "")
                    self.assertTrue(shortened)

    def test_failed_or_invalid_turn_saves_code_fallback(self) -> None:
        for code in (
            "sys.exit(1)",
            "print('not JSON')",
            "print('{}')",
            "print('x' * 1000000)",
            'print(\'{"type":"result","subtype":"success","is_error":false,"result":"not four fields"}\')',
        ):
            with self.subTest(code=code), patch("os.killpg", wraps=os.killpg) as kill:
                checkpoint.save(self.current, "Reviewing", "Read diff", "Release?", "No push")
                self.message("user", "Run tests\nwithout pushing")
                self.message("assistant", "The diff\x00is ready")
                self.child_code = code
                self.assertTrue(session_handoff.update(self.directory, self.event, 5))
                saved = checkpoint.load(self.directory)
                self.assertIsNotNone(saved)
                self.assertIn("State: Reviewing\n", saved["text"])
                self.assertIn("Keep: No push", saved["text"])
                self.assertIn("Release?", saved["text"])
                self.assertIn("Run tests without pushing", saved["text"])
                self.assertIn("The diff is ready", saved["text"])
                self.assertLessEqual(len(saved["text"]), checkpoint.TEXT_LIMIT)
                self.assertIsNotNone(self.processes[-1].returncode)
                kill.assert_not_called()  # Never signal the reaped model's old process group.

    def test_full_prior_checkpoint_changes_only_handoff_identity_until_refined(self) -> None:
        for fails in (False, True):
            with self.subTest(fails=fails):
                keep = "k" * (
                    checkpoint.TEXT_LIMIT - len(checkpoint._text("Full", "Review", "?", ""))
                )
                previous = checkpoint.save(self.current, "Full", "Review", "?", keep)
                self.message("user", "Run tests")
                self.child_code = "sys.exit(1)" if fails else ""
                self.assertTrue(session_handoff.update(self.directory, self.event, 5))
                fallback = self.fallback
                self.assertNotEqual(fallback["revision"], previous["revision"])
                self.assertIn("pending_until", fallback)
                self.assertEqual(
                    {
                        key: value
                        for key, value in fallback.items()
                        if key not in ("revision", "pending_until")
                    },
                    {key: value for key, value in previous.items() if key != "revision"},
                )
                if fails:
                    self.assertEqual(checkpoint.load(self.directory), fallback)
                else:
                    saved = checkpoint.load(self.directory)
                    self.assertEqual(saved["text"], self.answer)
                    self.assertEqual(saved["revision"], fallback["revision"])
                    self.assertNotIn("pending_until", saved)
                    self.assertGreater(saved["at"], previous["at"])

    def test_unsafe_new_turn_is_refused_before_slicing_or_selection(self) -> None:
        keep = "k" * (checkpoint.TEXT_LIMIT - len(checkpoint._text("Full", "Review", "?", "")))
        path = self.directory / "checkpoint.json"
        for role, padding in (("user", 0), ("user", 3995), ("assistant", 3995), ("user", 12000)):
            with self.subTest(role=role, padding=padding):
                checkpoint.save(self.current, "Full", "Review", "?", keep)
                original = path.read_bytes()
                self.message(role, "password=FAKE " + "x" * padding)
                if padding == 12000:
                    self.message("user", "Safe later request")
                    for _ in range(3):
                        self.message("assistant", "x" * 4000)
                self.assertFalse(session_handoff.update(self.directory, self.event, 5))
                self.assertEqual(path.read_bytes(), original)
                self.assertEqual(
                    checkpoint.previous_transcript(self.directory), str(self.transcript)
                )
                self.model.assert_not_called()

    def test_missing_executable_still_saves_fallback(self) -> None:
        self.message("user", "Review changes")
        self.message("assistant", "Ready to review")
        self.model.side_effect = FileNotFoundError("missing CLI")
        self.assertTrue(session_handoff.update(self.directory, self.event, 5))
        saved = checkpoint.load(self.directory)
        self.assertIsNotNone(saved)
        self.assertIn("Review changes", saved["text"])
        self.assertIn("Ready to review", saved["text"])

    def test_short_acknowledgment_is_not_new_work_but_long_report_is(self) -> None:
        previous = checkpoint.save(self.current, "Reviewed", "Run tests")
        self.message("assistant", "Checkpoint saved.")
        self.assertFalse(session_handoff.update(self.directory, self.event, 5))
        self.model.assert_not_called()
        self.assertEqual(checkpoint.load(self.directory), previous)
        self.message("assistant", "Crew report: " + "Tests passed; review still pending. " * 10)
        self.assertTrue(session_handoff.update(self.directory, self.event, 5))
        self.model.assert_called_once()

    def test_three_quick_chats_chain_summaries_without_losing_the_first(self) -> None:
        self.model_script = (
            f"#!{sys.executable}\nimport json,os,sys,time\nfrom pathlib import Path\n"
            "data=json.loads(sys.stdin.read().split('DATA:\\n',1)[1])\n"
            "label=data['conversation'][-1]['text']\n"
            f"Path({str(self.root)!r}, 'input-'+label).write_text(json.dumps(data))\n"
            f"Path({str(self.identity)!r}).write_text(json.dumps({{'parent':os.getppid()}}))\n"
            f"if label=='A': Path({str(self.release)!r}).read_text()\n"
            "time.sleep(0.15)\n"
            "prior=data['previous'].split('\\n')[0].removeprefix('State: ') if data['previous'] else ''\n"
            "answer='State: '+(prior+' '+label).strip()+'\\nNext: Review\\nOpen: \\nKeep: '\n"
            "print(json.dumps({'type':'result','subtype':'success','is_error':False,'result':answer}))\n"
        )
        snapshots = []
        for label in ("A", "B", "C"):
            self.message("user", label, sessionId=label)
            self.native_hook("SessionEnd", reason="clear", session_id=label)
            snapshots.append(checkpoint.load(self.directory))
            if label == "A":
                self.wait_for(self.identity.exists)
                first_worker = json.loads(self.identity.read_text())["parent"]
        self.release_model()
        self.wait_for(lambda: "pending_until" not in checkpoint.load(self.directory))
        self.wait_for(lambda: self.process_gone(first_worker))
        for previous, following in zip(snapshots, snapshots[1:]):
            self.assertGreaterEqual(
                datetime.fromisoformat(following["pending_until"])
                - datetime.fromisoformat(previous["pending_until"]),
                timedelta(seconds=20),
            )
        final_prompt = json.loads((self.root / "input-C").read_text())
        self.assertIn("State: A B", final_prompt["previous"])
        self.assertIn("State: A B C", checkpoint.load(self.directory)["text"])
        self.assertEqual(list(self.directory.glob("checkpoint-handoff-*.json")), [])

    def test_failed_predecessor_uses_its_fallback_after_the_bounded_wait(self) -> None:
        self.message("user", "A")
        self.child_code = "sys.exit(1)"
        self.assertTrue(session_handoff.update(self.directory, self.event, 5))
        first = checkpoint.load(self.directory)
        self.child_code = ""
        self.message("user", "B", sessionId="B")
        started = time.monotonic()
        self.assertTrue(
            session_handoff.update(self.directory, {**self.event, "session_id": "B"}, 5)
        )
        self.assertLess(time.monotonic() - started, 7)
        self.assertGreaterEqual(
            datetime.now(timezone.utc), datetime.fromisoformat(first["pending_until"])
        )
        self.assertEqual(checkpoint.load(self.directory)["text"], self.answer)
        data = json.loads(self.prompt.read_text().split("DATA:\n", 1)[1])
        self.assertEqual(data["previous"], first["text"])

    def test_old_worker_cannot_overwrite_a_new_chain_after_a_manual_save(self) -> None:
        until = (datetime.now(timezone.utc) + timedelta(seconds=20)).isoformat()
        a = checkpoint.save(
            self.current, "Pending A", "Review", boundary=self.event, pending_until=until
        )
        write_json(
            self.directory / ("checkpoint-handoff-" + "0" * 32 + ".json"), {"text": self.answer}
        )
        manual = checkpoint.save(self.current, "Manual", "New work")
        self.assertEqual(list(self.directory.glob("checkpoint-handoff-*.json")), [])
        d = checkpoint.save(
            self.current, "Pending D", "Review", boundary=self.event, pending_until=until
        )
        e = checkpoint.save(
            self.current, "Pending E", "Review", boundary=self.event, pending_until=until
        )
        boundary = {"at": e["at"], "native_session_id": "E", "generation": "launch-one"}
        deadline = time.monotonic() + 5
        self.answer = "State: D summary\nNext: Review D\nOpen: \nKeep: "
        answer_d = self.answer
        self.assertTrue(session_handoff._refine(self.directory, manual, [], d, deadline, boundary))
        path_d = self.directory / f"checkpoint-handoff-{d['revision']}.json"
        bytes_d = path_d.read_bytes()
        self.assertEqual(read_json(path_d), {"text": answer_d})
        self.answer = "State: A summary\nNext: Review A\nOpen: \nKeep: "
        self.assertTrue(session_handoff._refine(self.directory, None, [], a, deadline, boundary))
        self.assertEqual(path_d.read_bytes(), bytes_d)
        self.answer = "State: E summary\nNext: Review E\nOpen: \nKeep: "
        self.assertTrue(session_handoff._refine(self.directory, d, [], e, deadline, boundary))
        data = json.loads(self.prompt.read_text().split("DATA:\n", 1)[1])
        self.assertEqual(data["previous"], answer_d)
        self.assertEqual(checkpoint.load(self.directory)["text"], self.answer)
        self.assertEqual(list(self.directory.glob("checkpoint-handoff-*.json")), [])

    def test_invalid_predecessor_summary_never_reaches_the_model(self) -> None:
        until = (datetime.now(timezone.utc) + timedelta(seconds=20)).isoformat()
        a = checkpoint.save(self.current, "A", "Review", boundary=self.event, pending_until=until)
        b = checkpoint.save(self.current, "B", "Review", boundary=self.event, pending_until=until)
        write_json(
            self.directory / f"checkpoint-handoff-{a['revision']}.json",
            {
                "refines": a["revision"],
                "text": "State: Unsafe\nNext: password=secret\nOpen: \nKeep: ",
            },
        )
        with self.assertRaises((CaptainError, ValueError)):
            session_handoff._refine(
                self.directory,
                a,
                [],
                b,
                time.monotonic() + 5,
                {
                    "at": b["at"],
                    "native_session_id": "B",
                    "generation": "launch-one",
                },
            )
        self.model.assert_not_called()
        self.assertEqual(checkpoint.load(self.directory), b)

    def test_predecessor_is_checked_once_more_at_its_deadline(self) -> None:
        until = (datetime.now(timezone.utc) + timedelta(seconds=5)).isoformat()
        previous = checkpoint.save(
            self.current, "Fallback", "Review", boundary=self.event, pending_until=until
        )
        calls = 0

        def clock() -> float:
            nonlocal calls
            calls += 1
            if calls == 2:
                write_json(
                    self.directory / f"checkpoint-handoff-{previous['revision']}.json",
                    {
                        "refines": previous["revision"],
                        "text": self.answer,
                    },
                )
            return 0.0 if calls == 1 else 100.0

        with patch("time.monotonic", side_effect=clock):
            result = session_handoff._predecessor(self.directory, previous, 100.0)
        self.assertEqual(result["text"], self.answer)
        self.assertEqual(list(self.directory.glob("checkpoint-handoff-*.json")), [])

    def test_summary_arriving_during_boundary_save_is_rebased_once(self) -> None:
        for full in (False, True):
            with self.subTest(full=full):
                keep = (
                    "k" * (checkpoint.TEXT_LIMIT - len(checkpoint._text("F", "Review", "?", "")))
                    if full
                    else ""
                )
                fallback = checkpoint.save(
                    self.current,
                    "F",
                    "Review",
                    "?",
                    keep,
                    boundary=self.event,
                    pending_until=(datetime.now(timezone.utc) + timedelta(seconds=10)).isoformat(),
                )
                answer_a = checkpoint._text("A", "Review", "?", keep)
                self.answer = answer_a
                self.message("user", "B asks", sessionId="B")
                original_open = os.open
                fired = False

                def open_transcript(
                    path: str | bytes | os.PathLike[str] | os.PathLike[bytes],
                    flags: int,
                    mode: int = 0o777,
                    *,
                    dir_fd: int | None = None,
                ) -> int:
                    nonlocal fired
                    if not fired and os.fspath(path) == str(self.transcript):
                        fired = True
                        self.assertTrue(
                            session_handoff._refine(
                                self.directory,
                                None,
                                [{"role": "user", "text": "A asks"}],
                                fallback,
                                time.monotonic() + 5,
                                {
                                    "at": fallback["at"],
                                    "native_session_id": "native-one",
                                    "generation": "launch-one",
                                },
                            )
                        )
                        self.answer = "State: B\nNext: Act on B\nOpen: \nKeep: "
                    return original_open(path, flags, mode, dir_fd=dir_fd)

                calls = self.model.call_count
                with patch("os.open", side_effect=open_transcript):
                    self.assertTrue(
                        session_handoff.update(
                            self.directory,
                            {**self.event, "session_id": "B"},
                            5,
                        )
                    )
                self.assertTrue(fired)
                self.assertEqual(self.model.call_count - calls, 2)
                self.assertEqual(checkpoint.load(self.directory)["text"], self.answer)
                prompt = json.loads(self.prompt.read_text().split("DATA:\n", 1)[1])
                self.assertEqual(prompt["previous"], answer_a)
                self.assertIn("B asks", json.dumps(prompt["conversation"]))

    def test_newer_checkpoint_wins_over_model_and_fallback(self) -> None:
        for code in ("", "sys.exit(1)"):
            with self.subTest(code=code):
                checkpoint.save(self.current, "Old state", "Old next")
                self.message("user", "Review changes")
                self.child_code = code
                self.save_during_turn = True
                self.assertTrue(session_handoff.update(self.directory, self.event, 5))
                self.assertIsNotNone(self.newer)
                self.assertEqual(checkpoint.load(self.directory), self.newer)

    def test_late_worker_skips_git_and_still_saves_the_model_summary(self) -> None:
        self.message("user", "Review changes")
        with patch.object(
            checkpoint.panel_changes, "run", side_effect=AssertionError("late Git")
        ) as git:
            self.assertTrue(session_handoff.update(self.directory, self.event, 5))
        git.assert_not_called()
        self.assertEqual(checkpoint.load(self.directory)["text"], self.answer)
        data = json.loads(self.prompt.read_text().split("DATA:\n", 1)[1])
        self.assertEqual(data["checkout"], {"branch": "unknown", "changed_file_count": None})

    def test_short_budget_saves_fallback_without_starting_a_model(self) -> None:
        self.message("user", "Review changes")
        self.assertTrue(session_handoff.update(self.directory, self.event, 1))
        self.model.assert_not_called()
        self.assertIn("Review changes", checkpoint.load(self.directory)["text"])

    def test_unreadable_or_untrusted_inputs_never_raise_or_spawn(self) -> None:
        self.message("user", "Review changes")
        for event in (
            {},
            {"session_id": "native-one", "transcript_path": str(self.root / "missing")},
            {"session_id": "wrong-session", "transcript_path": str(self.transcript)},
        ):
            with self.subTest(event=event):
                self.assertFalse(session_handoff.update(self.directory, event, 5))
        link = self.root / "linked-transcript"
        link.symlink_to(self.transcript)
        self.assertFalse(
            session_handoff.update(self.directory, {**self.event, "transcript_path": str(link)}, 5)
        )
        for provider in ("pi", "codex", "grok", None):
            self.current.meta["captain_provider"] = provider
            write_json(self.directory / "session.json", self.current.meta)
            self.assertFalse(session_handoff.update(self.directory, self.event, 5))
        self.model.assert_not_called()
