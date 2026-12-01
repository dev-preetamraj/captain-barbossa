"""Protocol crew mail rides the owner: one submit per message, read only on the native's
consumed evidence, a refusal resubmitted then bounced, done refused while mail is in flight,
and a lost owner reported once without ever closing the assignment as done."""

import contextlib
import os
import time
from argparse import Namespace
from unittest.mock import patch

from home_isolation import SessionCase

from captain_barbossa.coordination import protocol
from captain_barbossa.coordination.crew import Crew
from captain_barbossa.foundation import sessions, store
from captain_barbossa.foundation.runtime import CaptainError
from captain_barbossa.transport import protocol_state


class ProtocolCrewMailTests(SessionCase):
    def setUp(self):
        super().setUp()
        self.enterContext(contextlib.chdir(self.project))
        self.enterContext(patch.dict(os.environ, {"CAPTAIN_ROLE": "captain"}))
        current = sessions.session(self.project, self.pane, session_id="a" * 32, create=True)
        record = {
            "id": "jack",
            "name": "Jack",
            "agent": "captain-jack",
            "incarnation_id": "b" * 32,
            "provider": "codex",
            "execution": "protocol",
            "status": "started",
        }
        current.meta["crew"]["jack"] = record
        store.write_json(current.meta_path, current.meta)
        self.crew = Crew("jack", record, current)
        self.assignment = protocol.begin(self.crew, self.project, "edit a", ["a.txt"], ["edit"])
        self.base = self.crew.protocol_base
        store.private_dir(self.base.parent)
        store.private_dir(self.base)
        protocol_state.write_launch(
            self.base,
            {
                "schema": protocol_state.SCHEMA,
                "session": "a" * 32,
                "crew": "jack",
                "incarnation": "b" * 32,
                "epoch": "e" * 32,
                "provider": "codex",
                "state": "ready",
            },
        )
        self.serial = 0

    def live(self):
        """Hold the owner lock as a live owner would."""
        return store.lock(protocol_state.paths(self.base)["owner_lock"])

    def evidence(self, kind, command):
        self.serial += 1
        line = protocol_state.encode({"n": self.serial, "kind": kind, "command": command})
        protocol_state.append(
            protocol_state.paths(self.base)["journal"], line, protocol_state.JOURNAL_LIMIT
        )

    def submits(self):
        return sorted(protocol_state.paths(self.base)["commands"].glob("*.json"))

    def mail(self, message_id):
        return store.read_json(
            protocol.mail_dir(self.crew.session.directory, "jack") / f"{message_id}.json"
        )

    def deliver(self, text="follow up"):
        return protocol.deliver(self.crew, text, assignment_id=self.assignment["id"])

    def test_each_message_is_submitted_once_and_read_on_consumed_evidence(self):
        with self.live():
            message = self.deliver()
            protocol.relay(self.crew)
            [path] = self.submits()
            command = store.read_json(path)
            self.assertEqual(command["kind"], "submit")
            self.assertIn("follow up", command["data"]["text"])
            self.assertIn("Crew name: Jack.", command["data"]["text"])
            self.evidence("accepted", command["id"])
            protocol.relay(self.crew)
            self.assertEqual(self.mail(message)["state"], "queued")
            self.evidence("consumed", command["id"])
            protocol.relay(self.crew)
        self.assertEqual(self.mail(message)["state"], "read")
        self.assertEqual(len(self.submits()), 1)

    def test_a_refusal_is_resubmitted_then_bounced(self):
        with self.live():
            message = self.deliver()
            for _ in range(protocol.RELAY_ATTEMPTS):
                self.evidence("rejected", self.mail(message)["command"])
                protocol.relay(self.crew)
        self.assertEqual(len(self.submits()), protocol.RELAY_ATTEMPTS)
        self.assertEqual(self.mail(message)["state"], "bounced")
        notices = protocol.active_assignment(self.crew)["notices"]
        self.assertEqual(notices[-1]["status"], "bounced")

    def done(self):
        args = Namespace(
            command="done", report="did it", assignment=self.assignment["id"], incarnation=None
        )
        return protocol.change(self.crew, args, self.project)

    def test_done_waits_for_mail_in_flight(self):
        with self.live():
            message = self.deliver()
            with self.assertRaisesRegex(CaptainError, "mail-pending"):
                self.done()
            self.evidence("consumed", self.mail(message)["command"])
            self.assertEqual(self.done()["status"], "done")

    def test_a_lost_owner_is_reported_once_and_never_closes_the_assignment(self):
        message = self.deliver()  # no owner lock held: the owner is lost
        self.assertEqual(self.mail(message)["state"], "bounced")
        response = protocol.wait(self.crew, 0)
        while response["status"] == "bounced":
            response = protocol.wait(self.crew, 0, response["delivery_id"])
        self.assertEqual(response["status"], "error")
        self.assertIn("[protocol-exit]", response["summary"])
        later = protocol.wait(self.crew, 0, response["delivery_id"])
        self.assertIsNone(later["delivery_id"])
        self.assertNotEqual(protocol.active_assignment(self.crew)["state"], "done")

    def test_unreadable_owner_state_leaves_mail_untouched_until_it_recovers(self):
        with self.live():
            message = self.deliver()
            protocol.relay(self.crew)
            self.evidence("consumed", self.mail(message)["command"])
            path = protocol.mail_dir(self.crew.session.directory, "jack") / f"{message}.json"
            before = path.read_bytes()
            with patch.object(protocol_state, "status", side_effect=CaptainError("unreadable")):
                protocol.relay(self.crew)
            self.assertEqual(path.read_bytes(), before)
            protocol.relay(self.crew)
        self.assertEqual(self.mail(message)["state"], "read")

    def test_wait_reads_no_herdr_for_a_protocol_crew(self):
        with self.live(), patch.object(protocol, "herdr_status") as herdr:
            started = time.monotonic()
            protocol.wait(self.crew, 0)
        herdr.assert_not_called()
        self.assertLess(time.monotonic() - started, 5)
