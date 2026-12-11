import unittest
from types import SimpleNamespace
from unittest.mock import patch

from captain_barbossa.checkout import results, worktrees
from captain_barbossa.coordination import protocol
from captain_barbossa.coordination.crew import Crew
from captain_barbossa.foundation import sessions, store
from captain_barbossa.foundation.runtime import CaptainError
from captain_barbossa.lifecycle import retirement
from tests.home_isolation import SessionCase


class ResultCollectFindsArchivedAssignmentsTests(SessionCase):
    def setUp(self):
        super().setUp()
        self.session = sessions.session(self.project, self.pane, create=True)
        self.directory = self.session.directory
        self.path = self.directory / "protocol.json"
        self.crew = Crew(
            "jack",
            {"name": "Jack", "agent": "jack", "provider": "codex", "incarnation_id": "first"},
            self.session,
        )
        self.session.meta["crew"]["jack"] = self.crew.record
        store.write_json(self.session.meta_path, self.session.meta)
        self.assignment = protocol.begin(self.crew, self.project, "original", ["src"], ["edit"])

    def test_result_collect_reads_large_archived_assignment(self):
        report = "r" * (5 * 1024 * 1024)
        state = store.read_json(self.path)
        assignment = state["assignments"][self.assignment["id"]]
        assignment.update(
            state="done",
            report=report,
            notices=[{"status": "done"}],
            ack_seq=1,
        )
        state["active"].clear()
        store.write_json(self.path, state)
        self.crew.record["status"] = "dismissed"
        store.write_json(self.session.meta_path, self.session.meta)
        with protocol.checkpoint(self.directory):
            pass
        self.assertEqual(store.read_json(self.path)["assignments"], {})
        record = {
            "id": "worktree",
            "assignment_id": self.assignment["id"],
            "incarnation_id": "first",
        }
        args = SimpleNamespace(command="result", result_command="collect", worktree_id="worktree")
        with (
            patch.object(worktrees, "read", return_value=record),
            patch.object(results, "collect") as collect,
        ):
            retirement.artifact_command(args, self.session)
        collect.assert_called_once_with(self.session, "worktree", ["src"], report)

    def test_result_collect_names_missing_assignment(self):
        assignment_id = "f" * 32
        args = SimpleNamespace(command="result", result_command="collect", worktree_id="worktree")
        record = {"assignment_id": assignment_id, "incarnation_id": "first"}
        with patch.object(worktrees, "read", return_value=record):
            with self.assertRaisesRegex(CaptainError, assignment_id):
                retirement.artifact_command(args, self.session)


if __name__ == "__main__":
    unittest.main()
