"""Protocol mail advances received, sent, accepted, consumed only on native evidence; stale
or malformed commands never reach the native, and approval requests deny by default."""

import json
from unittest.mock import patch

import fake_protocol
from home_isolation import SessionCase

from captain_barbossa.coordination import protocol_owner
from captain_barbossa.foundation import sessions, store
from captain_barbossa.transport import protocol_state


class DeliveryStateTests(SessionCase):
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

    def launch(self, *modes):
        base = fake_protocol.prepare(self.session, self.crew, *modes)
        owner = fake_protocol.spawn(base, self.log)
        self.addCleanup(fake_protocol.stop, base, owner)
        return base, protocol_state.read_launch(base)["epoch"]

    def consumed(self, base, command):
        reached = fake_protocol.until(
            lambda: protocol_state.command_states(base).get(command) == "consumed"
        )
        self.assertTrue(reached, (self.root / "owner.err").read_text())

    def texts(self, base):
        return [r["data"]["text"] for r in fake_protocol.display(base) if r["kind"] == "text"]

    def test_mail_states_follow_native_evidence_in_order(self):
        base, epoch = self.launch()
        assignment = "c" * 32
        command = protocol_state.publish(
            base, "submit", epoch=epoch, assignment=assignment, data={"text": "hi"}
        )
        self.consumed(base, command)
        records = [r for r in protocol_state.journal(base)[0] if r["command"] == command]
        self.assertEqual([r["kind"] for r in records], ["received", "sent", "accepted", "consumed"])
        self.assertEqual({(r["what"], r["assignment"]) for r in records}, {("submit", assignment)})
        launch = protocol_state.read_launch(base)
        self.assertEqual((launch["state"], launch["native_id"]), ("ready", "toy-session"))
        # The toy native emits text and usage after consumed; usage is published atomically.
        usage_path = protocol_state.paths(base)["usage"]
        self.assertTrue(
            fake_protocol.until(usage_path.exists), (self.root / "owner.err").read_text()
        )
        self.assertIn("heard hi", self.texts(base))
        usage = json.loads(usage_path.read_text())
        self.assertEqual((usage["epoch"], usage["snapshot"]), (epoch, {"tokens": 7}))

    def test_stale_or_malformed_commands_are_rejected_unsent(self):
        base, epoch = self.launch()
        stale = protocol_state.publish(base, "submit", epoch="d" * 32, data={"text": "old"})
        empty = protocol_state.publish(base, "submit", epoch=epoch, data={})
        fresh = protocol_state.publish(base, "submit", epoch=epoch, data={"text": "new"})
        self.consumed(base, fresh)
        states = protocol_state.command_states(base)
        self.assertEqual((states[stale], states[empty]), ("rejected", "rejected"))
        reasons = {
            r["command"]: r["data"]["reason"]
            for r in protocol_state.journal(base)[0]
            if r["kind"] == "rejected"
        }
        self.assertEqual(reasons, {stale: "stale-epoch", empty: "submit needs text"})
        self.assertEqual([t for t in self.texts(base) if t.startswith("heard")], ["heard new"])
        self.assertEqual(list(protocol_state.paths(base)["commands"].glob("*.json")), [])

    def test_native_approval_request_is_denied_back_to_the_model(self):
        base, epoch = self.launch("ask")
        command = protocol_state.publish(base, "submit", epoch=epoch, data={"text": "run it"})
        self.consumed(base, command)
        journal = protocol_state.journal(base)[0]
        request = next(r for r in journal if r["kind"] == "permission")
        decision = next(r for r in journal if r["kind"] == "decision")
        self.assertEqual(request["data"], {"request": "r1", "tool": "Bash"})
        self.assertEqual((decision["data"]["request"], decision["data"]["allow"]), ("r1", False))
        answers = [
            t for t in self.texts(base) if t.startswith("answer False [protocol-permission]")
        ]
        self.assertEqual(len(answers), 1)
