import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from captain_barbossa.coordination import protocol
from captain_barbossa.foundation import sessions, store
from captain_barbossa.foundation.runtime import CaptainError


class StateReadErrorsNameTheFileTests(unittest.TestCase):
    def setUp(self):
        tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(tempdir.cleanup)
        self.root = Path(tempdir.name)

    def test_read_json_oversized_file_names_path_and_limit(self):
        path = self.root / "oversized.json"
        path.write_text('{"key": "value"}', encoding="utf-8")

        with self.assertRaises(CaptainError) as ctx:
            store.read_json(path, max_bytes=8)

        message = str(ctx.exception)
        self.assertIn(str(path), message)
        self.assertIn("larger than", message)
        self.assertIn("8 bytes", message)

    def test_read_json_at_exact_cap_succeeds(self):
        path = self.root / "exact.json"
        path.write_text('{"a":1}', encoding="utf-8")

        self.assertEqual(store.read_json(path, max_bytes=7), {"a": 1})

    def test_read_json_uncapped_regular_file_succeeds(self):
        path = self.root / "valid.json"
        path.write_text('{"ok": true}', encoding="utf-8")

        self.assertEqual(store.read_json(path), {"ok": True})

    def test_read_json_fifo_uncapped_returns_not_regular_file_with_path(self):
        fifo = self.root / "pipe.json"
        os.mkfifo(fifo)

        with self.assertRaises(CaptainError) as ctx:
            store.read_json(fifo)

        message = str(ctx.exception)
        self.assertIn(str(fifo), message)
        self.assertIn("not a regular file", message)

    def test_read_json_fifo_capped_returns_not_regular_file_with_path(self):
        fifo = self.root / "pipe-capped.json"
        os.mkfifo(fifo)

        with self.assertRaises(CaptainError) as ctx:
            store.read_json(fifo, max_bytes=64)

        message = str(ctx.exception)
        self.assertIn(str(fifo), message)
        self.assertIn("not a regular file", message)

    def test_read_json_symlink_raises_captain_error_with_path(self):
        target = self.root / "target.json"
        target.write_text('{"ok": true}', encoding="utf-8")
        link = self.root / "link.json"
        link.symlink_to(target)

        for max_bytes in (None, 64):
            with self.subTest(max_bytes=max_bytes):
                with self.assertRaises(CaptainError) as ctx:
                    store.read_json(link, max_bytes=max_bytes)
                self.assertIn(str(link), str(ctx.exception))

    def test_read_json_directory_returns_not_regular_file_with_path(self):
        directory = self.root / "subdir"
        directory.mkdir()

        for max_bytes in (None, 64):
            with self.subTest(max_bytes=max_bytes):
                with self.assertRaises(CaptainError) as ctx:
                    store.read_json(directory, max_bytes=max_bytes)
                message = str(ctx.exception)
                self.assertIn(str(directory), message)
                self.assertIn("not a regular file", message)

    def test_read_json_invalid_json_names_path(self):
        path = self.root / "broken.json"
        path.write_text("{", encoding="utf-8")

        with self.assertRaises(CaptainError) as ctx:
            store.read_json(path)

        self.assertIn(str(path), str(ctx.exception))

    def test_read_json_deeply_nested_json_names_path(self):
        path = self.root / "nested.json"
        depth = max(12000, sys.getrecursionlimit() * 12)
        path.write_text("[" * depth + "]" * depth, encoding="utf-8")

        with self.assertRaises(CaptainError) as ctx:
            store.read_json(path)

        message = str(ctx.exception)
        self.assertIn(str(path), message)
        self.assertIn("recursion", message.lower())

    def test_all_sessions_skips_fifo_session_without_blocking_healthy_sessions(self):
        root = self.root.resolve()
        project = root / "project"
        other = root / "other"
        project.mkdir()
        other.mkdir()
        pane = {"workspace_id": "w1", "tab_id": "w1:t1", "pane_id": "w1:p1"}
        with patch.dict(os.environ, {"CAPTAIN_STATE_ROOT": str(root / "temp")}):
            legacy = sessions.session(other, pane, create=True)
        roots = {
            "CAPTAIN_STATE_ROOT": str(root / "state"),
            "CAPTAIN_TEMP_ROOT": str(root / "temp"),
        }
        with patch.dict(os.environ, roots):
            healthy = sessions.session(project, pane, create=True)
            fifo = sessions.session(project, pane, create=True)
            fifo.meta_path.unlink()
            os.mkfifo(fifo.meta_path)

            found, failed = [], []

            def enumerate_sessions():
                try:
                    found.append(sessions.all_sessions(project))
                except BaseException as exc:
                    failed.append(exc)

            worker = threading.Thread(target=enumerate_sessions, daemon=True)
            worker.start()
            worker.join(timeout=2)

        self.assertFalse(worker.is_alive(), "all_sessions blocked on FIFO session.json")
        if failed:
            raise failed[0]
        by_id = {row[2]: row[0] for row in found[0]}
        self.assertEqual(by_id[healthy.meta["id"]], str(project))
        self.assertEqual(by_id[legacy.meta["id"]], str(other))
        self.assertEqual(by_id[fifo.meta["id"]], "-")

    def test_find_invalid_protocol_state_names_protocol_json(self):
        assignment_id = "a" * 32
        protocol_path = self.root / "protocol.json"
        for payload in ([], "invalid", {}, {"assignments": []}):
            with self.subTest(payload=payload):
                store.write_json(protocol_path, payload)
                with self.assertRaises(CaptainError) as ctx:
                    protocol.find(self.root, assignment_id)
                self.assertIn(str(protocol_path), str(ctx.exception))

    def test_find_invalid_assignment_names_source_file(self):
        assignment_id = "a" * 32
        other_id = "b" * 32
        valid = {
            "id": assignment_id,
            "state": "done",
            "incarnation_id": "first",
            "paths": ["src"],
            "report": "ok",
        }
        invalid_cases = (
            [],
            {"id": other_id, "state": "done", "incarnation_id": "first", "paths": []},
            {"id": assignment_id, "state": "", "incarnation_id": "first", "paths": []},
            {"id": assignment_id, "state": "done", "paths": []},
            {"id": assignment_id, "state": "done", "incarnation_id": "first", "paths": "src"},
            {"id": assignment_id, "state": "done", "incarnation_id": "first", "paths": [1]},
            {
                "id": assignment_id,
                "state": "done",
                "incarnation_id": "first",
                "paths": [],
                "report": 123,
            },
        )
        protocol_path = self.root / "protocol.json"
        archive_path = self.root / "assignments" / f"00000001-{assignment_id}.json"
        archive_path.parent.mkdir()
        for bad in invalid_cases:
            with self.subTest(source="live", bad=bad):
                store.write_json(protocol_path, {"assignments": {assignment_id: bad}})
                with self.assertRaises(CaptainError) as ctx:
                    protocol.find(self.root, assignment_id)
                self.assertIn(str(protocol_path), str(ctx.exception))
        store.write_json(protocol_path, {"assignments": {other_id: []}})
        for bad in invalid_cases:
            with self.subTest(source="archive", bad=bad):
                store.write_json(archive_path, bad)
                with self.assertRaises(CaptainError) as ctx:
                    protocol.find(self.root, assignment_id)
                self.assertIn(str(archive_path), str(ctx.exception))
        store.write_json(archive_path, valid)
        self.assertEqual(protocol.find(self.root, assignment_id), valid)
