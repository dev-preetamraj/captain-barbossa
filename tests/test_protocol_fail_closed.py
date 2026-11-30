"""Malformed or oversized native output, and evidence for a command the owner never sent,
stop the crew's whole managed group and record a failure, never a quiet continue."""

from unittest.mock import patch

import fake_protocol
from home_isolation import SessionCase

from captain_barbossa.coordination import protocol_owner
from captain_barbossa.foundation import sessions, store
from captain_barbossa.transport import protocol_state


class FailClosedTests(SessionCase):
    def setUp(self):
        super().setUp()
        (self.project / ".captain").mkdir()
        store.write_text(self.project / ".captain" / "settings.toml", fake_protocol.SETTINGS)
        self.session = sessions.session(self.project, self.pane, session_id="a" * 32, create=True)
        self.crew = {"id": "will", "incarnation_id": "b" * 32}
        self.session.meta["crew"]["will"] = self.crew
        store.write_json(self.session.meta_path, self.session.meta)
        self.enterContext(patch.dict(protocol_owner.ADAPTERS, {"toy": fake_protocol.Adapter}))
        self.log = self.enterContext((self.root / "owner.err").open("ab"))

    def failure(self, mode):
        base = fake_protocol.prepare(self.session, self.crew, mode)
        owner = fake_protocol.spawn(base, self.log)
        self.addCleanup(fake_protocol.stop, base, owner)
        failed = fake_protocol.until(lambda: protocol_state.status(base) == "failed")
        self.assertTrue(failed, (self.root / "owner.err").read_text())
        exit = protocol_state.journal(base)[0][-1]
        self.assertEqual(exit["kind"], "exit")
        self.assertEqual((exit["data"]["requested"], exit["data"]["clean"]), (False, True))
        return exit["data"]["reason"]

    def test_malformed_frame(self):
        self.assertTrue(self.failure("garbage").startswith("[protocol-frame] the native wrote"))

    def test_oversized_frame(self):
        self.assertTrue(self.failure("huge").startswith("[protocol-frame] a native frame exceeded"))

    def test_evidence_for_an_unsent_command(self):
        self.assertTrue(self.failure("bogus").startswith("[protocol-event]"))
