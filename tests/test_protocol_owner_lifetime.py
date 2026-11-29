"""A protocol owner claims its launch once, is alive only while it holds its lock, and
always leaves the native's whole process group stopped: on request, on a native crash,
on a missing handshake and when the owner itself is killed."""

import os
import signal
import subprocess
import sys
from unittest.mock import patch

import fake_protocol
from home_isolation import SessionCase

from captain_barbossa import lifetime, protocol_owner, protocol_state, sessions, store
from captain_barbossa.runtime import CaptainError

DETACH = (
    "import subprocess,sys; subprocess.Popen(sys.argv[1:], start_new_session=True, "
    "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)"
)


def gone(pid, group=False):
    try:
        (os.killpg if group else os.kill)(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        pass  # macOS answers EPERM for a group still exiting
    return False


class OwnerLifetimeTests(SessionCase):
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
        return base, owner

    def reach(self, base, state):
        reached = fake_protocol.until(lambda: protocol_state.status(base) == state)
        self.assertTrue(reached, (self.root / "owner.err").read_text())

    def exit(self, base):
        return protocol_state.journal(base)[0][-1]

    def ref(self, base):
        return protocol_state.read_launch(base)["lifetime_id"]

    def test_shutdown_command_stops_the_group_with_a_clean_receipt(self):
        base, _ = self.launch()
        self.reach(base, "ready")
        self.assertTrue(protocol_state.alive(base))
        self.assertFalse(protocol_owner.abandon(base, "too late"))
        epoch = protocol_state.read_launch(base)["epoch"]
        protocol_state.publish(base, "shutdown", epoch=epoch)
        self.reach(base, "stopped")
        record = self.exit(base)
        self.assertEqual(record["kind"], "exit")
        self.assertEqual(
            {k: record["data"][k] for k in ("reason", "requested", "clean")},
            {"reason": "shutdown", "requested": True, "clean": True},
        )
        receipt = lifetime.read(self.session, self.ref(base))
        self.assertEqual((receipt["state"], receipt["shutdown"]["state"]), ("exited", "complete"))
        self.assertFalse(protocol_state.alive(base))
        with self.assertRaisesRegex(CaptainError, "protocol-stopped"):
            protocol_state.publish(base, "submit", epoch=epoch, data={"text": "late"})

    def test_terminated_owner_stops_as_requested(self):
        base, owner = self.launch()
        self.reach(base, "ready")
        owner.send_signal(signal.SIGTERM)
        self.reach(base, "stopped")
        self.assertEqual(self.exit(base)["data"]["reason"], "signal")

    def test_killed_owner_takes_its_native_group_and_reads_lost(self):
        base, owner = self.launch()
        self.reach(base, "ready")
        group = lifetime.read(self.session, self.ref(base))["group"]
        owner.kill()
        owner.wait()
        self.assertTrue(fake_protocol.until(lambda: gone(group, group=True)))
        self.assertEqual(protocol_state.status(base), "lost")
        verdict = lifetime.check(
            self.session,
            self.ref(base),
            crew_id="will",
            incarnation_id="b" * 32,
            root=str(self.project),
            worktree=None,
            closure=False,
            scope="group",
            require_revoked=False,
        )
        self.assertEqual(verdict, lifetime.Verdict(True, "owner-lost-group-absent"))

    def test_native_crash_leaves_no_descendant_behind(self):
        # A SIGKILLed native leaves its tool children running; only the group kill ends them.
        base, _ = self.launch("orphan")
        self.reach(base, "ready")
        epoch = protocol_state.read_launch(base)["epoch"]
        protocol_state.publish(base, "submit", epoch=epoch, data={"text": "crash"})
        self.reach(base, "failed")
        orphan = next(
            int(r["data"]["text"].split()[1])
            for r in fake_protocol.display(base)
            if r["kind"] == "text" and r["data"]["text"].startswith("orphan ")
        )
        self.assertTrue(fake_protocol.until(lambda: gone(orphan)))
        data = self.exit(base)["data"]
        self.assertIn(data["reason"], ("native-exited", "native-closed-output"))
        self.assertEqual((data["requested"], data["clean"]), (False, True))

    def test_missing_handshake_fails_and_never_serves(self):
        base, _ = self.launch("silent", READY_WAIT=0.3)
        epoch = protocol_state.read_launch(base)["epoch"]
        command = protocol_state.publish(base, "submit", epoch=epoch, data={"text": "hi"})
        self.reach(base, "failed")
        data = self.exit(base)["data"]
        self.assertTrue(data["reason"].startswith("[protocol-startup]"), data)
        self.assertTrue(data["clean"])
        self.assertNotIn(command, protocol_state.command_states(base))
        self.assertNotIn("ready", [r["kind"] for r in protocol_state.journal(base)[0]])

    def test_one_launch_is_claimed_by_exactly_one_owner(self):
        base = fake_protocol.prepare(self.session, self.crew)
        owners = [fake_protocol.spawn(base, self.log) for _ in range(2)]
        for owner in owners:
            self.addCleanup(fake_protocol.stop, base, owner)
        self.reach(base, "ready")
        self.assertTrue(
            fake_protocol.until(lambda: [owner.poll() for owner in owners].count(None) == 1)
        )
        self.assertEqual([owner.poll() for owner in owners].count(0), 1)
        readies = [r for r in protocol_state.journal(base)[0] if r["kind"] == "ready"]
        self.assertEqual(len(readies), 1)

    def test_withdrawn_intent_is_never_launched(self):
        base = fake_protocol.prepare(self.session, self.crew)
        self.assertTrue(protocol_owner.abandon(base, "recruiter gave up"))
        owner = fake_protocol.spawn(base, self.log)
        self.assertEqual(owner.wait(timeout=10), 0)
        self.assertEqual(protocol_state.status(base), "abandoned")
        self.assertEqual(lifetime.read(self.session, self.ref(base))["state"], "prepared")
        self.assertFalse(protocol_owner.abandon(base, "again"))

    def test_launch_for_a_replaced_incarnation_is_refused(self):
        base = fake_protocol.prepare(self.session, self.crew)
        self.session.meta["crew"]["will"] = {"id": "will", "incarnation_id": "e" * 32}
        store.write_json(self.session.meta_path, self.session.meta)
        owner = fake_protocol.spawn(base, self.log)
        self.assertEqual(owner.wait(timeout=10), 0)
        self.assertEqual(protocol_state.status(base), "failed")
        self.assertIn("stale incarnation", self.exit(base)["data"]["reason"])
        self.assertEqual(lifetime.read(self.session, self.ref(base))["state"], "prepared")

    def test_owner_outlives_its_recruiter_and_viewer(self):
        base = fake_protocol.prepare(self.session, self.crew)
        subprocess.run([sys.executable, "-c", DETACH, *fake_protocol.owner_argv(base)], check=True)
        self.addCleanup(fake_protocol.stop, base)
        self.reach(base, "ready")
        viewer = subprocess.Popen(
            [sys.executable, "-m", "captain_barbossa.protocol_view", str(base)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
        )
        self.addCleanup(viewer.wait)
        self.addCleanup(viewer.stdout.close)
        self.assertTrue(viewer.stdout.readline().startswith(b"will | toy toy-1"))
        viewer.kill()
        epoch = protocol_state.read_launch(base)["epoch"]
        command = protocol_state.publish(base, "submit", epoch=epoch, data={"text": "still here"})
        self.assertTrue(
            fake_protocol.until(
                lambda: protocol_state.command_states(base).get(command) == "consumed"
            )
        )

    def test_start_returns_on_claim_and_withdraws_a_dead_owner(self):
        base = fake_protocol.prepare(self.session, self.crew)
        with patch.object(protocol_owner, "_owner_argv", fake_protocol.owner_argv):
            protocol_owner.start(base)
        self.addCleanup(fake_protocol.stop, base)
        self.assertTrue(protocol_state.paths(base)["claimed"].exists())
        self.reach(base, "ready")

        other = {"id": "elizabeth", "incarnation_id": "c" * 32}
        self.session.meta["crew"]["elizabeth"] = other
        store.write_json(self.session.meta_path, self.session.meta)
        base = fake_protocol.prepare(self.session, other)
        with (
            patch.object(protocol_owner, "_owner_argv", return_value=[sys.executable, "-c", ""]),
            self.assertRaisesRegex(CaptainError, "protocol-start"),
        ):
            protocol_owner.start(base)
        self.assertEqual(protocol_state.status(base), "abandoned")
