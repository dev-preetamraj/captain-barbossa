import unittest

from captain_barbossa.coordination import protocol
from captain_barbossa.coordination.crew import Crew
from captain_barbossa.foundation import sessions, store
from captain_barbossa.workspace import panel_state, viewer
from tests.home_isolation import SessionCase


class ViewerAndPanelReadLargeProtocolStateTests(SessionCase):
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

    def test_viewer_reads_large_live_protocol(self):
        report = "r" * (5 * 1024 * 1024)
        with protocol.checkpoint(self.directory) as state:
            state["assignments"][self.assignment["id"]]["report"] = report
        self.assertEqual(viewer.report(self.session, "Jack"), report)

    def test_panel_reads_large_live_protocol(self):
        report = "r" * (5 * 1024 * 1024)
        with protocol.checkpoint(self.directory) as state:
            state["assignments"][self.assignment["id"]]["report"] = report
        self.assertGreater(self.path.stat().st_size, 2 * 1024 * 1024)
        snap = panel_state.snapshot(self.session)
        self.assertEqual([(row.name, row.text) for row in snap.crew], [("Jack", "original")])


if __name__ == "__main__":
    unittest.main()
