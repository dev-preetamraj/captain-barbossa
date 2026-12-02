"""A body the doorbell typed into a non-hook crew's pane counts as delivered."""

import contextlib
import io
import os
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from captain_barbossa.commands import agents
from captain_barbossa.coordination import protocol
from captain_barbossa.coordination.crew import Crew
from captain_barbossa.foundation import sessions, store
from captain_barbossa.foundation.runtime import CaptainError
from captain_barbossa.native.pane import Pane
from tests.home_isolation import SessionCase


class LandedRingDeliveryTests(SessionCase):
    def setUp(self):
        super().setUp()
        self.enterContext(contextlib.chdir(self.project))
        self.current = sessions.session(self.project, self.pane, create=True)
        self.directory = self.current.directory
        self.crew = Crew(
            "jack",
            {
                "name": "Jack",
                "agent": "jack",
                "provider": "codex",
                "incarnation_id": "first",
                "pane": "w1:p2",
            },
            self.current,
        )
        self.current.meta["crew"]["jack"] = self.crew.record
        store.write_json(self.current.meta_path, self.current.meta)
        self.enterContext(patch.dict(os.environ, {"CAPTAIN_ROLE": "captain"}))
        self.enterContext(patch.object(Pane, "nudge_block", return_value=None))
        self.enterContext(patch.object(Pane, "nudge"))
        self.assignment = protocol.begin(self.crew, self.project, "original", ["src"], ["edit"])
        # The ring lands with the body; the crew works straight from it, never running inbox.
        self.message = protocol.deliver(self.crew, "original", initial=True)

    def test_dismiss_still_requires_a_report_after_the_body_landed(self):
        args = SimpleNamespace(session=self.current.meta["id"], name="Jack")
        with (
            patch.object(agents.runtime, "herdr", return_value={}),
            contextlib.redirect_stdout(io.StringIO()),
            self.assertRaisesRegex(CaptainError, "no done report"),
        ):
            agents.dismiss_crew(args, self.pane, self.project)

    def test_a_later_held_ring_keeps_the_earlier_landing(self):
        # A tell to a busy crew is held; the landed task must still count as delivered.
        with patch.object(Pane, "nudge_block", return_value="agent not idle"):
            protocol.deliver(self.crew, "follow-up")
        self.assertFalse(protocol.last_ring(self.crew)["landed"])
        self.assertFalse(agents.never_read(self.crew, protocol.active_assignment(self.crew)))

    def test_done_is_not_refused_with_the_task_the_ring_already_landed(self):
        args = SimpleNamespace(
            command="done",
            assignment=self.assignment["id"],
            incarnation="first",
            report="src/a.py changed; tests pass; nothing left",
        )
        self.assertEqual(protocol.change(self.crew, args, self.project)["status"], "done")
        self.assertEqual(protocol.unread(self.crew), [])

    def done(self):
        args = SimpleNamespace(
            command="done",
            assignment=self.assignment["id"],
            incarnation="first",
            report="src/a.py changed; tests pass; nothing left",
        )
        return protocol.change(self.crew, args, self.project)["status"]

    def test_a_ring_racing_another_keeps_both_landings(self):
        """A held retry and a new tell rang together: each read the stamp before the other
        wrote it, so one landing was lost and done served that body again."""
        with patch.object(Pane, "nudge_block", return_value="agent not idle"):
            held = protocol.deliver(self.crew, "follow-up", message_id="held")
        rival = threading.Thread(target=protocol.deliver, args=(self.crew, "another"))

        def nudge(crew, text):
            if not rival.is_alive() and not rival.ident:
                rival.start()
                rival.join(0.5)  # without serialization the rival lands inside this ring

        with patch.object(Pane, "nudge", side_effect=nudge):
            protocol.ring(self.crew, held)
            rival.join()
        self.assertEqual(len(protocol.last_ring(self.crew)["bodies"]), 3)
        self.assertEqual(self.done(), "done")

    def test_done_trusts_the_assignment_landing_over_a_stale_stamp(self):
        protocol.drain_stamp(self.crew).unlink()
        self.assertEqual(self.done(), "done")


if __name__ == "__main__":
    unittest.main()
