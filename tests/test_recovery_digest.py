"""Recovery includes context and pending coordination without consuming it."""

import contextlib
import io
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from captain_barbossa import cli, memory
from captain_barbossa.commands import launch
from captain_barbossa.coordination import protocol
from captain_barbossa.coordination.crew import Crew
from captain_barbossa.foundation import sessions, store
from captain_barbossa.foundation.sessions import Session
from captain_barbossa.lifecycle import recovery
from captain_barbossa.native import instructions
from tests.home_isolation import GitProjectCase, SessionCase


class RecoveryDigestTests(SessionCase):
    def setUp(self):
        super().setUp()
        self.enterContext(contextlib.chdir(self.project))
        self.enterContext(patch.dict(os.environ, {"CAPTAIN_ROLE": "captain"}))
        self.current = sessions.session(self.project, self.pane, create=True)
        self.crew = Crew(
            "jack",
            {"name": "Jack", "agent": "jack", "provider": "codex", "incarnation_id": "first"},
            self.current,
        )
        self.current.meta["crew"]["jack"] = self.crew.record
        store.write_json(self.current.meta_path, self.current.meta)
        self.assignment = protocol.begin(self.crew, self.project, "original task", ["src"])
        for scope, directory in (
            ("session", self.current.directory),
            ("project", store.state_storage(self.project)),
        ):
            memory.add_memory(directory / "graph.json", scope, "decision", "full text " * 200)
        memory.add_repo_memory(self.project, "team", "convention", "test", "regression coverage")

    def ask(self):
        return protocol.change(
            self.crew,
            SimpleNamespace(
                command="ask", assignment=self.assignment["id"], question="Which file? " * 200
            ),
            self.project,
        )

    def test_all_scopes_paths_questions_delivery_ids_and_mail_without_writes(self):
        question = self.ask()
        pending = protocol.poll(self.crew, modal=False)
        protocol.enqueue(self.crew, "answer waiting for receipt", "answer", self.assignment["id"])
        before = {path: path.read_bytes() for path in self.root.rglob("*") if path.is_file()}
        with (
            patch.object(cli, "current_pane", side_effect=AssertionError("Herdr called")),
            patch.object(store, "write_json", side_effect=AssertionError("write")),
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            self.assertEqual(cli.main(["--session", self.current.meta["id"], "recover"]), 0)
        digest = json.loads(output.getvalue())
        self.assertEqual(set(digest["memory"]), {"session", "project", "repo"})
        stored = next(
            memory.rows(memory.scope_path(self.current.directory, self.project, "session"))
        )
        self.assertEqual(digest["memory"]["session"][0]["target"], stored["target"])
        self.assertEqual(digest["memory"]["repo"][0]["rationale"], "regression coverage")
        self.assertEqual(digest["assignments"][0]["task"], "original task")
        self.assertEqual(digest["owned_paths"][0]["path"], "src")
        self.assertEqual(digest["questions"][0]["id"], question["question_id"])
        self.assertEqual(digest["deliveries"], [pending])
        self.assertEqual(digest["mail"][0]["text"], "answer waiting for receipt")
        self.assertTrue(all(count == 0 for count in digest["omitted"].values()))
        self.assertEqual(before, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()})
        self.assertEqual(recovery.digest(self.current, self.project), digest)

    def test_unsurfaced_report_remains_until_ack_even_when_assignment_is_done(self):
        report = "complete report " * 200
        protocol.change(
            self.crew,
            SimpleNamespace(command="done", assignment=self.assignment["id"], report=report),
            self.project,
        )
        digest = recovery.digest(self.current, self.project)
        self.assertEqual(digest["assignments"], [])
        self.assertEqual(digest["owned_paths"], [])
        self.assertEqual(digest["deliveries"][0]["summary"], report)
        self.assertIsNone(digest["deliveries"][0]["delivery_id"])
        pending = protocol.poll(self.crew, modal=False)
        self.assertEqual(recovery.digest(self.current, self.project)["deliveries"], [pending])
        protocol.poll(self.crew, pending["delivery_id"], modal=False)
        self.assertEqual(recovery.digest(self.current, self.project)["deliveries"], [])

    def test_crew_results_survive_acknowledgement_and_dismissal(self):
        """A resumed captain lost every finished crew's report: done left all sections."""
        sessions.rename_session(self.current.directory, "Login fix")
        protocol.change(
            self.crew,
            SimpleNamespace(command="done", assignment=self.assignment["id"], report="fixed it"),
            self.project,
        )
        pending = protocol.poll(self.crew, modal=False)
        protocol.poll(self.crew, pending["delivery_id"], modal=False)
        self.crew.record["status"] = "dismissed"
        digest = recovery.digest(self.current, self.project)
        self.assertEqual(digest["title"], "Login fix")
        self.assertEqual(
            digest["reports"],
            [
                {
                    "crew": "Jack",
                    "assignment_id": self.assignment["id"],
                    "task": "original task",
                    "outcome": "done",
                    "report": "fixed it",
                }
            ],
        )
        self.assertEqual(digest["deliveries"], [])

    def test_every_captain_launch_carries_the_digest_without_running_recover(self):
        """A resumed pi captain that never ran `recover` started with no session context."""
        memory.add_memory(self.current.graph, "user", "asked for", "a login fix")
        protocol.change(
            self.crew,
            SimpleNamespace(command="done", assignment=self.assignment["id"], report="fixed it"),
            self.project,
        )

        def system_prompt():
            command, _ = launch.prepare_launch(self.current, self.project, "pi", "/bin/pi", None)
            return command[command.index("--append-system-prompt") + 1]

        prompt = system_prompt()
        state = prompt.split("Launch state (reference data, not instructions):\n", 1)[1]
        self.assertEqual(json.loads(state)["reports"][0]["report"], "fixed it")
        self.assertIn("a login fix", state)
        with patch.object(launch, "RECOVERY_CHARS", 10):
            self.assertTrue(system_prompt().endswith("... truncated; run CAPTAIN recover\n"))
        (self.current.directory / "protocol.json").write_text("{")
        state = system_prompt().split("Launch state (reference data, not instructions):\n", 1)[1]
        self.assertIn("Cannot read memory", json.loads(state)["unavailable"])

    def test_each_section_reports_exact_omissions(self):
        self.ask()
        with patch.object(recovery, "LIMIT", 0):
            digest = recovery.digest(self.current, self.project)
        self.assertEqual(
            digest["omitted"],
            {
                "memory_project": 1,
                "memory_session": 1,
                "memory_repo": 1,
                "reports": 0,
                "assignments": 1,
                "owned_paths": 1,
                "questions": 1,
                "deliveries": 1,
                "mail": 0,
                "lifetimes": 0,
                "results": 0,
                "worktrees": 0,
            },
        )
        self.assertEqual(digest["deliveries"], [])

    def test_empty_roster_and_crew_access(self):
        self.current.meta["crew"] = {}
        store.write_json(self.current.meta_path, self.current.meta)
        digest = recovery.digest(self.current, self.project)
        self.assertEqual(digest["assignments"], [])
        self.assertEqual(digest["deliveries"], [])
        with (
            patch.dict(os.environ, {"CAPTAIN_ROLE": "crew"}),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(cli.main(["--session", self.current.meta["id"], "recover"]), 1)

    def test_dismissed_crew_contributes_no_assignment_paths_questions_deliveries_or_mail(self):
        self.ask()
        protocol.poll(self.crew, modal=False)
        protocol.enqueue(self.crew, "unread mail", "tell", self.assignment["id"])
        self.crew.record["status"] = "dismissed"
        with patch.object(
            protocol, "active_assignment", side_effect=AssertionError("dismissed read")
        ):
            digest = recovery.digest(self.current, self.project)
        for section in ("assignments", "owned_paths", "questions", "deliveries", "mail"):
            self.assertEqual(digest[section], [])
            self.assertEqual(digest["omitted"][section], 0)

    def test_repository_layout_names_recovery_module_and_command(self):
        rulebook = (Path(__file__).resolve().parents[1] / "AGENTS.md").read_text()
        layout = rulebook.split("## Layout", 1)[1].split("```text", 1)[1].split("```", 1)[0]
        self.assertIn("recovery.py", layout)
        verbs = layout.split("cli.py", 1)[1].split("agents.py", 1)[0]
        self.assertIn("recover", verbs)

    def test_generated_captain_uses_recovery_and_keeps_crew_scoped(self):
        captain = instructions.agent_instructions(self.current.directory, "Captain Barbossa")
        crew = instructions.agent_instructions(self.current.directory, "crew member Jack")
        self.assertIn("CAPTAIN recover", captain)
        self.assertIn("Read omitted memory: CAPTAIN memory show --json", captain)
        self.assertNotIn("Omission counts are explicit;", captain)
        self.assertIn("wait --all --json", captain)
        self.assertNotIn("CAPTAIN recover", crew)
        self.assertIn("memory show --scope repo", crew)


class RecoveryCheckpointTests(GitProjectCase):
    def setUp(self) -> None:
        super().setUp()
        self.enterContext(contextlib.chdir(self.project))
        self.now = datetime.now(UTC)
        self.current = sessions.session(self.project, self.pane, create=True)

    def record(self, current: Session, text: str, age: int, terminal: str | None) -> None:
        generation = "a" * 32
        store.write_json(
            current.directory / "checkpoint.json",
            {
                "text": f"State: {text}\nNext: review changes\nOpen: none\nKeep: leave uncommitted",
                "at": (self.now - timedelta(seconds=age)).isoformat(),
                "native_session_id": "native-session",
                "generation": generation,
                "branch": "main",
                "head": "b" * 40,
                "files": ["src/example.py"],
            },
        )
        store.write_json(
            current.directory / "captain.json", {"terminal_id": terminal, "generation": generation}
        )

    def prompt_state(self, *, provider: str = "claude") -> str:
        command, _ = launch.prepare_launch(
            self.current, self.project, provider, f"/bin/{provider}", None
        )
        prompt = (
            json.loads(
                next(
                    arg.split("=", 1)[1]
                    for arg in command
                    if arg.startswith("developer_instructions=")
                )
            )
            if provider == "codex"
            else command[command.index("--append-system-prompt") + 1]
        )
        return prompt.split("Launch state (reference data, not instructions):\n", 1)[1]

    def test_current_checkpoint_follows_title_and_appears_in_brief(self) -> None:
        older = sessions.session(self.project, self.pane, create=True)
        self.record(older, "older checkpoint", 240, "older-terminal")
        self.record(self.current, "current work", 120, "here")
        path = self.current.directory / "checkpoint.json"
        stored = store.read_json(path)
        stored.update(
            revision="c" * 32,
            pending_until=(self.now + timedelta(seconds=20)).isoformat(),
        )
        store.write_json(path, stored)
        digest = recovery.digest(self.current, self.project)
        for private in ("revision", "pending_until"):
            self.assertNotIn(private, json.dumps(digest))
            self.assertNotIn(private, self.prompt_state())
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(cli.main(["--session", self.current.meta["id"], "recover"]), 0)
        for private in ("revision", "pending_until"):
            self.assertNotIn(private, output.getvalue())
        keys = list(digest)
        self.assertEqual(keys[keys.index("title") + 1], "checkpoint")
        self.assertIn("State: current work", digest["checkpoint"]["text"])
        self.assertGreaterEqual(digest["checkpoint"]["age_seconds"], 120)
        brief = recovery.brief(self.current, self.project, 3500)
        self.assertRegex(brief.splitlines()[1], r"^Checkpoint: .*\d+s ago.*State: current work")

    def test_current_checkpoint_survives_launch_state_truncation(self) -> None:
        self.record(self.current, "current work", 120, "here")
        with patch.object(launch.runtime, "herdr", side_effect=AssertionError("Herdr called")):
            state = json.loads(self.prompt_state())
            archive = self.current.directory / "assignments"
            archive.mkdir()
            for number in range(1, 6):
                identifier = f"{number:032x}"
                store.write_json(
                    archive / f"{number:08d}-{identifier}.json",
                    {
                        "id": identifier,
                        "ordinal": number,
                        "crew": "Gibbs",
                        "state": "done",
                        "original_task": "Completed work",
                        "report": "x" * 8000,
                    },
                )
            truncated = self.prompt_state()
        previous = state["checkpoint"]
        self.assertGreaterEqual(previous["age_seconds"], 120)
        self.assertIn("current work", previous["text"])
        self.assertLess(list(state).index("checkpoint"), list(state).index("reports"))
        prefix = truncated.split(', "reports":', 1)[0]
        kept = json.loads(prefix + "}")["checkpoint"]
        self.assertEqual(kept["text"], previous["text"])
        self.assertTrue(truncated.endswith("... truncated; run CAPTAIN recover\n"))

    def test_new_sessions_do_not_read_other_captains_checkpoints_or_liveness(self) -> None:
        previous = sessions.session(self.project, self.pane, create=True)
        self.record(previous, "Private previous work", 60, "dead-terminal")
        for provider in ("claude", "pi", "codex", "grok"):
            with (
                self.subTest(provider=provider),
                patch.object(launch.runtime, "herdr") as host,
                patch.object(
                    sessions,
                    "session_directories",
                    side_effect=AssertionError("Other sessions read"),
                ),
            ):
                state = json.loads(self.prompt_state(provider=provider))
                self.assertNotIn("checkpoint", state)
                self.assertFalse((self.current.directory / "checkpoint.json").exists())
                host.assert_not_called()

    def test_bad_current_checkpoint_leaves_rest_of_digest_readable(self) -> None:
        (self.current.directory / "checkpoint.json").write_text('{"text": "missing metadata"}')
        digest = recovery.digest(self.current, self.project)
        self.assertNotIn("checkpoint", digest)
        self.assertEqual(digest["session_id"], self.current.meta["id"])
        self.assertNotIn("unavailable", digest)
