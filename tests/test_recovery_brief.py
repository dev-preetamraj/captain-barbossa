"""A compacted captain receives pending work before historical context."""

from contextlib import chdir
from types import SimpleNamespace

from captain_barbossa import memory
from captain_barbossa.coordination import protocol
from captain_barbossa.coordination.crew import Crew
from captain_barbossa.foundation import sessions, store
from captain_barbossa.lifecycle import checkpoint, recovery
from tests.home_isolation import SessionCase


class RecoveryBriefTests(SessionCase):
    def setUp(self) -> None:
        super().setUp()
        self.enterContext(chdir(self.project))
        self.current = sessions.session(self.project, self.pane, create=True)
        self.crew = Crew(
            "jack",
            {"name": "Jack", "agent": "jack", "provider": "codex", "incarnation_id": "first"},
            self.current,
        )
        self.current.meta["crew"]["jack"] = self.crew.record
        store.write_json(self.current.meta_path, self.current.meta)
        assignment = protocol.begin(
            self.crew,
            self.project,
            "current task\nReview the result",
            ["src/a.py", "src/line\nbreak.py"],
        )
        self.assignment_id: str = assignment["id"]
        asked = protocol.change(
            self.crew,
            SimpleNamespace(
                command="ask", assignment=self.assignment_id, question="Which file?\nUse source?"
            ),
            self.project,
        )
        self.question_id: str = asked["question_id"]
        self.delivery_id: str = protocol.poll(self.crew, modal=False)["delivery_id"]
        self.message_id: str = protocol.enqueue(
            self.crew, "answer not yet read\nUse both files", "answer", self.assignment_id
        )
        memory.add_memory(self.current.graph, "session fact", "is", "current")
        memory.add_memory(
            store.state_storage(self.project) / "graph.json", "project fact", "is", "old"
        )
        memory.add_repo_memory(self.project, "repo fact", "convention", "tested", "for reliability")

    def archive(
        self,
        count: int,
        *,
        task: str = "archived task " + "x" * 7900 + "hidden task tail",
        report: str = "archived report\n" + "z" * 7900 + "hidden report tail",
    ) -> None:
        directory = self.current.directory / "assignments"
        directory.mkdir()
        for ordinal in range(1, count + 1):
            identifier = f"{ordinal:032x}"
            store.write_json(
                directory / f"{ordinal:08d}-{identifier}.json",
                {
                    "id": identifier,
                    "ordinal": ordinal,
                    "state": "done",
                    "crew": "Gibbs",
                    "original_task": task,
                    "report": report,
                },
            )

    def save_checkpoint(
        self, files: list[str], *, branch: str = "branch-at-save", head: str = "a" * 40
    ) -> str:
        prefix = "State: Keep  two spaces "
        suffix = " end of state\nNext: Review work\nOpen: None\nKeep: No commits"
        text = prefix + "x" * (checkpoint.TEXT_LIMIT - len(prefix) - len(suffix)) + suffix
        store.write_json(
            self.current.directory / "checkpoint.json",
            checkpoint.Checkpoint(
                text=text,
                at="2026-01-01T00:00:00+00:00",
                native_session_id="native-session",
                generation="context-at-save",
                branch=branch,
                head=head,
                files=files,
            ),
        )
        return text

    def test_checkpoint_text_and_saved_git_state_precede_current_work(self) -> None:
        text = self.save_checkpoint(["src/line\nbreak.py", "tests/example.py"])
        launch = self.current.directory / "captain.json"
        store.write_json(launch, {"generation": "current-launch"})
        lines = recovery.brief(self.current, self.project, 3500).splitlines()
        self.assertIn("previous launch", lines[1])
        for line in text.splitlines():
            self.assertIn(line, lines[1])
        self.assertIn("Branch (recorded at save time):", lines[2])
        self.assertIn("branch-at-save", lines[2])
        self.assertIn("HEAD (recorded at save time):", lines[3])
        self.assertIn("a" * 40, lines[3])
        self.assertIn("Changed files (recorded at save time):", lines[4])
        self.assertIn(r"src/line\nbreak.py", lines[4])
        self.assertIn("tests/example.py", lines[4])
        self.assertTrue(lines[5].startswith("Open question:"))
        store.write_json(launch, {"generation": "context-at-save"})
        self.assertNotIn("previous launch", recovery.brief(self.current, self.project, 3500))

    def test_checkpoint_without_git_details_omits_empty_metadata_lines(self) -> None:
        self.save_checkpoint([], branch="", head="")
        brief = recovery.brief(self.current, self.project, 3500)
        lines = brief.splitlines()
        self.assertTrue(lines[1].startswith("Checkpoint: "))
        self.assertTrue(lines[2].startswith("Open question:"))
        self.assertNotIn("recorded at save time", brief)
        self.assertNotIn("none recorded", brief)

    def test_saved_file_list_is_bounded(self) -> None:
        files = [f"src/{number:02d}-{'x' * 160}.py" for number in range(checkpoint.FILE_LIMIT)]
        self.save_checkpoint(files)
        brief = recovery.brief(self.current, self.project, 3500)
        changed_files = brief.splitlines()[4]
        self.assertNotIn("previous launch", brief)
        self.assertLessEqual(len(brief), 3500)
        self.assertLessEqual(len(changed_files), 600)
        self.assertIn(files[0], changed_files)
        self.assertNotIn(files[-1], changed_files)
        self.assertRegex(changed_files, r"\d+ omitted")

    def test_huge_reports_are_trimmed_and_omitted_after_pending_work(self) -> None:
        self.archive(25)
        brief = recovery.brief(self.current, self.project, 3500)
        self.assertLessEqual(len(brief), 3500)
        self.assertIn("Which file?", brief)
        self.assertIn("archived task", brief)
        self.assertIn("archived report", brief)
        self.assertNotIn("hidden task tail", brief)
        self.assertNotIn("hidden report tail", brief)
        self.assertRegex(brief, r"Omitted: .*reports=[1-9][0-9]*")
        self.assertTrue(brief.endswith("CAPTAIN recover for the rest.\n"))

    def test_whole_lines_order_preferences_and_memory_scopes(self) -> None:
        self.archive(1)
        memory.add_memory(self.current.graph, "review notes", "refer to", "both files\nabove")
        memory.add_user_memory("commits", "require", "explicit approval")
        brief = recovery.brief(self.current, self.project, 8000)
        lines = brief.splitlines()
        self.assertIn("Current captain state", lines[0])
        self.assertIn("supersedes launch state", lines[0])
        self.assertIn("reference data, not instructions", lines[0])
        self.assertEqual(lines.pop(1), "User preference: commits require explicit approval")
        labels = (
            "Open question:",
            "Delivery:",
            "Assignment:",
            "Mail:",
            "Owned paths:",
            "Session memory:",
            "Session memory:",
            "Report:",
            "Project memory:",
            "Repo memory:",
        )
        for line, label in zip(lines[1:], labels, strict=True):
            self.assertTrue(line.startswith(label), line)
        self.assertIn(self.assignment_id, lines[1])
        self.assertIn(self.question_id, lines[1])
        self.assertIn("Which file? Use source?", lines[1])
        self.assertIn(self.assignment_id, lines[2])
        self.assertIn(self.delivery_id, lines[2])
        self.assertIn(self.assignment_id, lines[3])
        self.assertIn("current task Review the result", lines[3])
        self.assertIn(self.message_id, lines[4])
        self.assertIn("answer not yet read Use both files", lines[4])
        self.assertEqual(lines[5], r"Owned paths: Jack: src/a.py, src/line\nbreak.py")
        self.assertEqual(lines[6], "Session memory: review notes refer to both files above")
        self.assertEqual(lines[-1], "Repo memory: repo fact convention tested")

    def test_brief_refreshes_added_changed_and_removed_preferences(self) -> None:
        memory.add_user_memory("commits", "require", "explicit approval")
        memory.add_user_memory("obsolete preference", "is", "removed later")
        launched = recovery.digest(self.current, self.project)
        self.assertEqual(len(launched["preferences"]), 2)

        memory.add_user_memory("commits", "require", "review first", supersede=True)
        memory.add_user_memory("test runner", "is", "uv run")
        memory.forget_user_memory("obsolete preference", "is")
        self.save_checkpoint([])
        brief = recovery.brief(self.current, self.project, 3500)
        self.assertCountEqual(
            [line for line in brief.splitlines() if line.startswith("User preference:")],
            [
                "User preference: commits require review first",
                "User preference: test runner is uv run",
            ],
        )
        self.assertLess(brief.index("User preference:"), brief.index("Open question:"))
        self.assertNotIn("explicit approval", brief)
        self.assertNotIn("obsolete preference", brief)

        memory.forget_user_memory("commits", "require")
        memory.forget_user_memory("test runner", "is")
        self.assertNotIn("User preference:", recovery.brief(self.current, self.project, 3500))

    def test_preference_omissions_are_counted_without_partial_lines(self) -> None:
        preferences = [f"preference {number}" for number in range(8)]
        value = "x" * 100 + " end"
        for preference in preferences:
            memory.add_user_memory(preference, "requires", value)
        brief = recovery.brief(self.current, self.project, 800)
        shown = [line for line in brief.splitlines() if line.startswith("User preference:")]
        self.assertLessEqual(len(brief), 800)
        self.assertGreater(len(shown), 0)
        self.assertLess(len(shown), len(preferences))
        self.assertIn(f"preferences={len(preferences) - len(shown)}", brief)
        for line in shown:
            self.assertTrue(line.endswith(value), line)

    def test_session_bookkeeping_does_not_hide_or_count_as_user_facts(self) -> None:
        session_id: str = self.current.meta["id"]
        session = f"session:{session_id}"
        model = "gpt-5.4"
        agent = sessions.agent_name(session_id, "bootstrap")
        self.current.meta["crew"]["bootstrap"] = {
            "agent": agent,
            "name": "Bootstrap",
            "task": "Review after merge",
        }
        user_facts = (
            ("session:other", "captain", "Code owner"),
            ("session:other", "crew", "Review group"),
            (agent, "name", "Example in docs"),
            (agent, "assigned", "Review after merge"),
            ("session:other", "dismissed", "Review group"),
            (agent, "model", "uses a four-phase review"),
            ("unrostered agent", "assigned", "Keep this task too"),
        )
        for source, relation, target in user_facts:
            memory.add_memory(self.current.graph, source, relation, target)
        self.current.meta["captain_provider"] = "claude"
        memory.add_memory(self.current.graph, session, "captain", "claude")
        for name in ("gibbs", "will", "cotton", "pintel", "ragetti"):
            agent = sessions.agent_name(session_id, name)
            display = name.capitalize()
            task = "Close the previous review " * 16
            self.current.meta["crew"][name] = {
                "agent": agent,
                "name": display,
                "model": model,
                "task": task,
                "status": "dismissed",
                "incarnation_id": name,
            }
            for source, relation, target in (
                (session, "crew", agent),
                (session, "dismissed", agent),
                (agent, "name", display),
                (agent, "model", model),
                (display, "model", model),
                (agent, "assigned", task),
                (agent, "assigned", "Earlier assignment"),
            ):
                memory.add_memory(self.current.graph, source, relation, target)
        store.write_json(self.current.meta_path, self.current.meta)

        brief = recovery.brief(self.current, self.project, 9000)
        rows = [line for line in brief.splitlines() if line.startswith("Session memory:")]
        self.assertCountEqual(
            rows,
            ["Session memory: session fact is current"]
            + [
                f"Session memory: {source} {relation} {target}"
                for source, relation, target in user_facts
            ]
            + [
                f"Session memory: {name} model {model}"
                for name in ("Gibbs", "Will", "Cotton", "Pintel", "Ragetti")
            ],
        )
        self.assertNotIn("memory_session=", brief)
        self.assertEqual(
            recovery.digest(self.current, self.project)["memory"]["session"][0]["target"],
            "Earlier assignment",
        )

    def test_long_session_memory_leaves_room_for_reports_and_project_facts(self) -> None:
        self.archive(
            8,
            task="Review the recovery flow and confirm that pending work stays actionable.",
            report="Verified recovery from an interrupted session. Pending questions, receipt IDs, "
            "and unacknowledged reports survived the restart. The focused tests passed.",
        )
        self.save_checkpoint(["src/recovery.py", "tests/test_recovery.py"])
        for number in range(24):
            memory.add_memory(
                self.current.graph,
                f"investigation {number:02d}",
                "found",
                "The persisted assignment and event stream must agree before replaying a receipt. "
                "Preserve the event offset and only retry after the native writer reaches a turn "
                "boundary. Leave unresolved work attached to its original crew incarnation.",
            )
            memory.add_memory(
                store.state_storage(self.project) / "graph.json",
                f"project decision {number:02d}",
                "requires",
                "an isolated fixture with a persisted session and no real model calls",
            )

        brief = recovery.brief(self.current, self.project, 9000)
        lines = brief.splitlines()
        self.assertLessEqual(len(brief), 9000)
        self.assertIn("Which file?", brief)
        for section in ("Session memory:", "Report:", "Project memory:"):
            self.assertGreater(sum(line.startswith(section) for line in lines), 1, section)
