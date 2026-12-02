"""Protocol commands publish atomically in order and bound to their launch; readers fold the
journal, refuse unknown schemas and read liveness from flocks alone."""

import errno
import os
from contextlib import ExitStack, contextmanager
from unittest.mock import patch

from home_isolation import SessionCase

from captain_barbossa.foundation import sessions, store
from captain_barbossa.foundation.runtime import CaptainError
from captain_barbossa.transport import protocol_state


class CommandRecordTests(SessionCase):
    def setUp(self):
        super().setUp()
        session = sessions.Session(self.root / "session", {})
        self.base = protocol_state.directory(session, "will", "b" * 32)
        store.private_dir(self.base)
        self.launch = protocol_state.write_launch(
            self.base,
            {
                "schema": protocol_state.SCHEMA,
                "session": "a" * 32,
                "crew": "will",
                "incarnation": "b" * 32,
                "epoch": "e" * 32,
                "state": "ready",
            },
        )
        self.files = protocol_state.paths(self.base)

    def test_commands_publish_in_order_bound_to_the_launch(self):
        first = protocol_state.publish(self.base, "submit", epoch="e" * 32, data={"text": "a"})
        second = protocol_state.publish(self.base, "interrupt", epoch="e" * 32, assignment="c" * 32)
        names = sorted(path.name for path in self.files["commands"].iterdir())
        self.assertEqual(names, ["000000000000.json", "000000000001.json"])
        records = [store.read_json(self.files["commands"] / name) for name in names]
        self.assertEqual([r["id"] for r in records], [first, second])
        self.assertEqual(
            {(r["session"], r["crew"], r["incarnation"], r["epoch"]) for r in records},
            {("a" * 32, "will", "b" * 32, "e" * 32)},
        )
        self.assertEqual(records[1]["assignment"], "c" * 32)
        with self.assertRaisesRegex(CaptainError, "Unknown protocol command"):
            protocol_state.publish(self.base, "type", epoch="e" * 32)
        protocol_state.update_launch(self.base, state="failed")
        with self.assertRaisesRegex(CaptainError, "protocol-stopped"):
            protocol_state.publish(self.base, "submit", epoch="e" * 32, data={"text": "b"})

    def test_launch_at_record_limit_round_trips(self):
        launch = {**self.launch, "detail": ""}
        launch["detail"] = "x" * (protocol_state.RECORD_LIMIT - len(protocol_state.encode(launch)))
        protocol_state.write_launch(self.base, launch)
        self.assertEqual(protocol_state.read_launch(self.base), launch)

    def test_command_at_record_limit_keeps_its_delivery_id(self):
        data = {"text": ""}
        with patch.object(protocol_state.time, "time", return_value=1.0):
            protocol_state.publish(self.base, "submit", epoch="epoch", data=data)
            first = store.read_json(self.files["commands"] / "000000000000.json")
            data["text"] = "x" * (protocol_state.RECORD_LIMIT - len(protocol_state.encode(first)))
            command = protocol_state.publish(self.base, "submit", epoch="epoch", data=data)
        record = store.read_json(
            self.files["commands"] / "000000000001.json", max_bytes=protocol_state.RECORD_LIMIT
        )
        self.assertEqual((record["id"], record["data"]), (command, data))

    def test_unknown_schema_asks_for_a_fresh_recruit(self):
        protocol_state.write_launch(self.base, {**self.launch, "schema": 99})
        with self.assertRaisesRegex(CaptainError, r"\[protocol-schema\].*recruit it again"):
            protocol_state.read_launch(self.base)

    def test_journal_folds_to_each_commands_latest_state_and_stays_bounded(self):
        for n, (command, kind) in enumerate(
            [("x", "received"), ("x", "sent"), ("y", "rejected"), ("x", "consumed"), (None, "turn")]
        ):
            record = {"n": n, "kind": kind, "command": command}
            protocol_state.append(self.files["journal"], protocol_state.encode(record), 4096)
        self.assertEqual(
            protocol_state.command_states(self.base), {"x": "consumed", "y": "rejected"}
        )
        records, offset = protocol_state.journal(self.base)
        self.assertEqual(len(records), 5)
        self.assertEqual(protocol_state.journal(self.base, offset), ([], offset))
        with self.assertRaises(protocol_state.ProtocolError):
            protocol_state.append(self.files["journal"], b"x" * 4096, 4096)

    def test_short_journal_writes_finish_or_restore_the_original_file(self):
        path = self.files["journal"]
        line = b'{"kind":"accepted","command":"first"}'
        write = os.write
        with patch.object(os, "write", side_effect=lambda fd, data: write(fd, data[:3])):
            protocol_state.append(path, line, 4096)
        self.assertEqual(path.read_bytes(), line + b"\n")

        def fail_after_prefix(fd, data):
            if len(data) == len(line) + 1:
                return write(fd, data[:3])
            raise OSError(errno.ENOSPC, "full")

        with patch.object(os, "write", side_effect=fail_after_prefix), self.assertRaises(OSError):
            protocol_state.append(path, line, 4096)
        self.assertEqual(path.read_bytes(), line + b"\n")

    def test_damaged_journal_tail_preserves_later_receipts(self):
        path = self.files["journal"]
        path.write_bytes(b'{"kind":"sent","command":"first"}\n{"kind":')
        with self.assertLogs(protocol_state.__name__, level="WARNING"):
            self.assertEqual(protocol_state.command_states(self.base), {"first": "sent"})
        protocol_state.append(path, b'{"kind":"consumed","command":"second"}', 4096)
        with self.assertLogs(protocol_state.__name__, level="WARNING"):
            self.assertEqual(protocol_state.outcome(self.base, "second", 0)["kind"], "consumed")
            self.assertEqual(
                protocol_state.command_states(self.base), {"first": "sent", "second": "consumed"}
            )

    def test_ring_keeps_the_newest_whole_lines(self):
        path = self.files["display"]
        for n in range(100):
            protocol_state.ring(path, f"line {n:03d}\n".encode(), 200)
        lines = path.read_text().splitlines()
        self.assertLessEqual(len(path.read_bytes()), 200)
        self.assertEqual(lines[-1], "line 099")
        self.assertTrue(all(line.startswith("line ") and len(line) == 8 for line in lines))

    def test_status_stays_live_during_recruiter_to_owner_handoff(self):
        lock = store.lock
        owner = self.files["owner_lock"]
        owner.touch()
        with ExitStack() as recruiter, ExitStack() as successor:
            recruiter.enter_context(lock(self.files["launch_lock"]))

            @contextmanager
            def handoff_after_probe(path, timeout):
                try:
                    with lock(path, timeout):
                        yield
                finally:
                    if path == owner:
                        successor.enter_context(lock(owner))
                        recruiter.close()

            with patch.object(store, "lock", handoff_after_probe):
                self.assertEqual(protocol_state.status(self.base), "ready")

    def test_liveness_comes_from_held_flocks(self):
        self.assertEqual(protocol_state.status(self.base), "lost")
        for name in ("owner_lock", "launch_lock"):
            with store.lock(self.files[name]):
                self.assertTrue(protocol_state.alive(self.base))
                self.assertEqual(protocol_state.status(self.base), "ready")
        self.assertFalse(protocol_state.alive(self.base))
        protocol_state.update_launch(self.base, state="stopped")
        self.assertEqual(protocol_state.status(self.base), "stopped")
