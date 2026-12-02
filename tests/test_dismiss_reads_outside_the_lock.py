"""Dismissal and captain-exit cleanup read Git and Herdr only while the protocol lock is free."""

import contextlib
import io
import os
from types import SimpleNamespace
from unittest.mock import patch

from captain_barbossa.commands import agents, launch
from captain_barbossa.coordination import protocol
from captain_barbossa.coordination.crew import Crew
from captain_barbossa.foundation import runtime, sessions, store
from captain_barbossa.foundation.runtime import CaptainError
from tests.home_isolation import SessionCase


class ReadsOutsideTheLockTests(SessionCase):
    def setUp(self):
        super().setUp()
        self.enterContext(contextlib.chdir(self.project))
        self.enterContext(patch.dict(os.environ, {"CAPTAIN_ROLE": "captain"}))
        self.current = sessions.session(self.project, self.pane, create=True)
        self.crew = Crew(
            "jack",
            {
                "name": "Jack",
                "agent": "jack",
                "provider": "codex",
                "id": "jack",
                "incarnation_id": "first",
                "pane": "w1:p2",
            },
            self.current,
        )
        self.current.meta["crew"]["jack"] = self.crew.record
        store.write_json(self.current.meta_path, self.current.meta)
        self.assignment = protocol.begin(self.crew, self.project, "edit src", ["src"], ["edit"])
        with protocol.checkpoint(self.current.directory) as state:
            protocol.active(state, self.crew)["messages"] = [{"id": "m", "delivery": "read"}]
        self.enterContext(patch.object(agents, "relayout_session"))
        self.enterContext(patch.object(agents.Placement, "even_after_close", return_value=[]))
        self.locked = []

    def note_lock(self):
        try:
            with store.lock(self.current.directory / "protocol.lock", timeout=0):
                pass
        except CaptainError:
            self.locked.append(True)

    def unlanded(self, *args, **kwargs):
        self.note_lock()
        return []

    def herdr(self, *args, **kwargs):
        self.note_lock()
        if args[:2] == ("pane", "get"):
            raise CaptainError("pane_not_found")
        return {}

    def dismiss(self):
        args = SimpleNamespace(session=self.current.meta["id"], name="Jack")
        with (
            patch.object(runtime, "herdr", side_effect=self.herdr) as herdr,
            patch.object(protocol, "unlanded", side_effect=self.unlanded) as unlanded,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            agents.dismiss_crew(args, self.pane, self.project)
        return herdr, unlanded

    def test_a_gone_crew_is_judged_by_herdr_outside_the_lock(self):
        herdr, _ = self.dismiss()
        self.assertIn(("pane", "get", "w1:p2"), [call.args[:3] for call in herdr.call_args_list])
        self.assertEqual(protocol.active_assignment(self.crew)["outcome"], "lost")
        self.assertEqual(self.locked, [])

    def test_reported_work_is_checked_by_git_outside_the_lock(self):
        args = SimpleNamespace(
            command="done",
            assignment=self.assignment["id"],
            incarnation="first",
            report="src/a.py changed; checks pass; nothing left",
        )
        protocol.change(self.crew, args, self.project)
        protocol.poll(self.crew, protocol.poll(self.crew)["delivery_id"])
        _, unlanded = self.dismiss()
        unlanded.assert_called_once()
        self.assertEqual(self.locked, [])

    def test_captain_exit_checks_git_outside_the_lock(self):
        with (
            patch.object(runtime, "herdr", side_effect=self.herdr),
            patch.object(protocol, "unlanded", side_effect=self.unlanded) as unlanded,
        ):
            launch.close_session_panes(self.current.meta["id"], self.project)
        unlanded.assert_called_once()
        self.assertEqual(self.locked, [])
