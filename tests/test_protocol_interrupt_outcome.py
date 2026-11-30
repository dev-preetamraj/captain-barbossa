"""An interrupt the native never confirms is reported unknown after the owner's deadline,
never as success; one the adapter cannot act on is rejected without ending the owner."""

from unittest.mock import patch

import fake_protocol
from home_isolation import SessionCase

from captain_barbossa.coordination import protocol_owner
from captain_barbossa.foundation import sessions, store
from captain_barbossa.transport import protocol_state


class InterruptOutcomeTests(SessionCase):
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

    def launch(self, *modes, **overrides):
        base = fake_protocol.prepare(self.session, self.crew, *modes)
        owner = fake_protocol.spawn(base, self.log, **overrides)
        self.addCleanup(fake_protocol.stop, base, owner)
        self.assertTrue(fake_protocol.until(lambda: protocol_state.status(base) == "ready"))
        return base, protocol_state.read_launch(base)["epoch"]

    def test_unconfirmed_interrupt_is_reported_unknown(self):
        base, epoch = self.launch("mute", INTERRUPT_WAIT=0.2)
        command = protocol_state.publish(base, "interrupt", epoch=epoch)
        found = protocol_state.outcome(base, command, 10)
        self.assertEqual(found["kind"], "rejected")
        self.assertTrue(found["data"]["unknown"])
        self.assertIn("interrupt-unknown", found["data"]["reason"])

    def test_refused_interrupt_keeps_the_owner_serving(self):
        base, epoch = self.launch("idle")
        interrupt = protocol_state.publish(base, "interrupt", epoch=epoch)
        self.assertEqual(protocol_state.outcome(base, interrupt, 10)["kind"], "rejected")
        submit = protocol_state.publish(base, "submit", epoch=epoch, data={"text": "hi"})
        self.assertEqual(protocol_state.outcome(base, submit, 10)["kind"], "consumed")
        self.assertEqual(protocol_state.status(base), "ready")
