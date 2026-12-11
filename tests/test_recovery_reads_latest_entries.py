import sys
from unittest import mock

from captain_barbossa import memory
from captain_barbossa.foundation import sessions, store
from captain_barbossa.foundation.runtime import CaptainError
from captain_barbossa.lifecycle import recovery
from tests.home_isolation import SessionCase


class RecoveryLatestEntriesTests(SessionCase):
    def setUp(self):
        super().setUp()
        self.current = sessions.session(self.project, self.pane, create=True)
        store.write_json(
            self.current.directory / "protocol.json",
            {"active": {}, "assignments": {}},
        )

    def assignment(self, ordinal, *, report=None):
        assignment_id = f"{ordinal:032x}"
        return {
            "crew": "Jack",
            "id": assignment_id,
            "ordinal": ordinal,
            "original_task": f"task {ordinal}",
            "outcome": "done",
            "report": report or f"report {ordinal}",
            "state": "done",
        }

    def archive(self, assignment):
        path = (
            self.current.directory
            / "assignments"
            / f"{assignment['ordinal']:08d}-{assignment['id']}.json"
        )
        path.parent.mkdir(exist_ok=True)
        store.write_json(path, assignment)
        return path

    def test_reports_merge_live_and_archive_with_exact_omitted_count(self):
        assignments = [self.assignment(ordinal) for ordinal in range(1, 31)]
        for assignment in assignments:
            self.archive(assignment)
        live = {**assignments[-1], "report": "live copy"}
        store.write_json(
            self.current.directory / "protocol.json",
            {"active": {}, "assignments": {live["id"]: live}},
        )

        digest = recovery.session_digest(self.current, self.project)

        self.assertEqual(
            [report["assignment_id"] for report in digest["reports"]],
            [assignment["id"] for assignment in reversed(assignments[-recovery.LIMIT :])],
        )
        self.assertEqual(digest["reports"][0]["report"], "live copy")
        self.assertEqual(digest["omitted"]["reports"], 5)

    def test_reports_rank_by_creation_when_first_assignment_settles_last(self):
        first = self.assignment(1)
        second = self.assignment(2)
        self.archive(second)
        self.archive(first)

        reports = recovery.session_digest(self.current, self.project)["reports"]

        self.assertEqual(
            [report["assignment_id"] for report in reports],
            [second["id"], first["id"]],
        )

    def test_memory_combines_logs_with_legacy_graphs_and_counts_omissions(self):
        legacy_paths = {
            "project": store.state_storage(self.project) / "graph.json",
            "session": self.current.graph,
        }
        log_counts = {"project": 24, "session": 25}
        for scope, path in legacy_paths.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            store.write_json(
                path,
                {
                    "nodes": [
                        {"id": "legacy-source", "label": "legacy source"},
                        {"id": "legacy-target", "label": f"legacy {scope}"},
                    ],
                    "links": [
                        {
                            "source": "legacy-source",
                            "target": "legacy-target",
                            "relation": "legacy relation",
                        }
                    ],
                },
            )
            for index in range(log_counts[scope]):
                memory.add_memory(path, scope, "relation", f"{scope} target {index}")

        repo_path = self.project / ".captain" / "graph.json"
        repo_path.parent.mkdir(parents=True, exist_ok=True)
        store.write_json(
            repo_path,
            {
                "nodes": [
                    {"id": "repo-source", "label": "repo source"},
                    *[
                        {"id": f"repo-target-{index}", "label": f"repo target {index}"}
                        for index in range(26)
                    ],
                ],
                "links": [
                    {
                        "source": "repo-source",
                        "target": f"repo-target-{index}",
                        "relation": "convention",
                    }
                    for index in range(26)
                ],
            },
        )

        digest = recovery.session_digest(self.current, self.project)

        self.assertEqual(
            [row["target"] for row in digest["memory"]["project"]],
            [f"project target {index}" for index in reversed(range(24))] + ["legacy project"],
        )
        self.assertEqual(digest["omitted"]["memory_project"], 0)
        self.assertEqual(
            [row["target"] for row in digest["memory"]["session"]],
            [f"session target {index}" for index in reversed(range(25))],
        )
        self.assertEqual(digest["omitted"]["memory_session"], 1)
        self.assertEqual(
            [row["target"] for row in digest["memory"]["repo"]],
            [f"repo target {index}" for index in reversed(range(1, 26))],
        )
        self.assertEqual(digest["omitted"]["memory_repo"], 1)

    def test_repo_memory_omitted_counts_every_older_row(self):
        repo_path = self.project / ".captain" / "graph.json"
        repo_path.parent.mkdir(parents=True, exist_ok=True)
        count = recovery.LIMIT + 3
        store.write_json(
            repo_path,
            {
                "nodes": [
                    {"id": "repo-source", "label": "repo source"},
                    *[
                        {"id": f"repo-target-{index}", "label": f"repo target {index}"}
                        for index in range(count)
                    ],
                ],
                "links": [
                    {
                        "source": "repo-source",
                        "target": f"repo-target-{index}",
                        "relation": "convention",
                    }
                    for index in range(count)
                ],
            },
        )

        digest = recovery.session_digest(self.current, self.project)

        self.assertEqual(len(digest["memory"]["repo"]), recovery.LIMIT)
        self.assertEqual(digest["omitted"]["memory_repo"], 3)

    def test_unparseable_newest_archive_is_named_unavailable(self):
        first = self.assignment(1)
        second = self.assignment(2)
        self.archive(first)
        path = self.archive(second)
        path.write_text("{")

        digest = recovery.digest(self.current, self.project)

        self.assertNotIn("unavailable", digest)
        self.assertEqual(digest["reports"][0]["assignment_id"], second["id"])
        self.assertIn(str(path), digest["reports"][0]["unavailable"])
        self.assertEqual(digest["reports"][1]["assignment_id"], first["id"])

    def test_nested_json_archive_is_emitted_as_unavailable_report(self):
        first = self.assignment(1)
        second = self.assignment(2)
        self.archive(first)
        path = self.archive(second)
        depth = max(12000, sys.getrecursionlimit() * 12)
        path.write_text("[" * depth + "]" * depth)

        digest = recovery.digest(self.current, self.project)

        self.assertNotIn("unavailable", digest)
        self.assertEqual(digest["reports"][0]["assignment_id"], second["id"])
        unavailable = digest["reports"][0]["unavailable"]
        self.assertIn(str(path), unavailable)
        self.assertIn("recursion", unavailable.lower())
        self.assertEqual(digest["reports"][1]["assignment_id"], first["id"])

    def test_archive_with_superscript_digit_is_skipped(self):
        valid = self.assignment(1)
        self.archive(valid)
        superscript_id = f"{2:032x}"
        bad_path = self.current.directory / "assignments" / f"0000000²-{superscript_id}.json"
        bad_path.write_text("{")

        digest = recovery.digest(self.current, self.project)

        self.assertNotIn("unavailable", digest)
        self.assertEqual([report["assignment_id"] for report in digest["reports"]], [valid["id"]])

    def test_protocol_state_with_non_dict_assignments_names_protocol_json(self):
        protocol_path = self.current.directory / "protocol.json"
        store.write_json(protocol_path, {"assignments": []})

        with self.assertRaises(CaptainError) as ctx:
            recovery.session_digest(self.current, self.project)
        self.assertIn(str(protocol_path), str(ctx.exception))

        digest = recovery.digest(self.current, self.project)
        self.assertIn(str(protocol_path), digest["unavailable"])

    def test_malformed_live_report_names_protocol_json_without_hiding_other_reports(self):
        valid = self.assignment(1)
        malformed_id = f"{2:032x}"
        protocol_path = self.current.directory / "protocol.json"
        store.write_json(
            protocol_path,
            {
                "assignments": {
                    valid["id"]: valid,
                    malformed_id: {"id": malformed_id, "state": "done"},
                }
            },
        )

        reports = recovery.session_digest(self.current, self.project)["reports"]

        self.assertEqual(reports[0]["assignment_id"], malformed_id)
        self.assertIn(str(protocol_path), reports[0]["unavailable"])
        self.assertEqual(reports[1]["assignment_id"], valid["id"])

    def test_unnumbered_live_report_ranks_above_archived_ones(self):
        first = self.assignment(1)
        second = self.assignment(2)
        self.archive(first)
        self.archive(second)
        live_archived = {k: v for k, v in first.items() if k != "ordinal"}
        live_archived["report"] = "live archived copy"
        live_one = {k: v for k, v in self.assignment(10).items() if k != "ordinal"}
        live_two = {k: v for k, v in self.assignment(11).items() if k != "ordinal"}
        store.write_json(
            self.current.directory / "protocol.json",
            {
                "active": {},
                "assignments": {
                    live_archived["id"]: live_archived,
                    live_one["id"]: live_one,
                    live_two["id"]: live_two,
                },
            },
        )

        reports = recovery.session_digest(self.current, self.project)["reports"]

        self.assertEqual(
            [report["assignment_id"] for report in reports],
            [live_two["id"], live_one["id"], second["id"], first["id"]],
        )
        self.assertEqual(reports[-1]["report"], "live archived copy")

    def test_unreadable_memory_scope_oserror_keeps_other_scopes(self):
        project_path = memory.scope_path(self.current.directory, self.project, "project")
        session_path = memory.scope_path(self.current.directory, self.project, "session")
        session_path.parent.mkdir(parents=True, exist_ok=True)
        store.write_json(
            session_path,
            {
                "nodes": [
                    {"id": "source", "label": "source"},
                    {"id": "target", "label": "target"},
                ],
                "links": [{"source": "source", "target": "target", "relation": "uses"}],
            },
        )
        real_rows = memory.rows

        def fake_rows(path):
            if path == project_path:
                raise OSError("permission denied")
            return real_rows(path)

        with mock.patch("captain_barbossa.memory.rows", side_effect=fake_rows):
            digest = recovery.session_digest(self.current, self.project)

        self.assertTrue(digest["memory"]["project"].startswith("unavailable: "))
        self.assertIn("permission denied", digest["memory"]["project"])
        self.assertEqual(len(digest["memory"]["session"]), 1)
        self.assertEqual(digest["memory"]["repo"], [])
