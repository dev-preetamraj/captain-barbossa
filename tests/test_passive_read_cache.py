"""Disposable panel caches are bounded, atomic, and separate from checkout/state authority."""

import errno
import os
import resource
import sqlite3
import tempfile
import time
import unittest
from contextlib import nullcontext
from functools import partial
from pathlib import Path
from unittest.mock import patch

from captain_barbossa.foundation import read_cache, safe_read, store
from captain_barbossa.workspace import panel_changes


class PassiveReadCacheTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.project = self.root / "project"
        self.project.mkdir()
        self.state = self.root / "state"
        self.enterContext(patch.object(store, "state_root", return_value=self.state))
        self.enterContext(patch.object(store, "project_root", return_value=self.project))

    def test_transactions_persist_and_roll_back_values_and_deduplication_together(self):
        with read_cache.transaction("usage") as cache:
            cache.put("state", {"tokens": 7})
            self.assertTrue(cache.first("call:first"))
        with self.assertRaisesRegex(ValueError, "interrupted"):
            with read_cache.transaction("usage") as cache:
                cache.put("state", {"tokens": 12})
                self.assertTrue(cache.first("call:second"))
                raise ValueError("interrupted")
        with read_cache.transaction("usage") as cache:
            self.assertEqual(cache.get("state"), {"tokens": 7})
            self.assertFalse(cache.first("call:first"))
            self.assertTrue(cache.first("call:second"))
        self.assertEqual(list(self.project.iterdir()), [])
        self.assertEqual({path.name for path in self.state.iterdir()}, {"read-cache"})

    def test_namespace_and_value_limits_are_bounded(self):
        with patch.object(read_cache, "NAMESPACES", 2):
            for name in ("first", "second", "third"):
                with read_cache.transaction(name) as cache:
                    cache.put("value", name)
                    # Eviction must retain the current namespace even after a clock rollback.
                    cache.connection.execute("UPDATE namespaces SET touched = 1e12")
        database = self.state / "read-cache/v1.sqlite3"
        with sqlite3.connect(database) as connection:
            self.assertEqual(connection.execute("SELECT count(*) FROM namespaces").fetchone()[0], 2)
            self.assertEqual(connection.execute("SELECT count(*) FROM entries").fetchone()[0], 2)
        with (
            self.assertRaisesRegex(ValueError, "Oversized"),
            read_cache.transaction("limit") as cache,
        ):
            with patch.object(read_cache, "VALUE_BYTES", 10):
                cache.put("value", "x" * 11)

    def test_database_size_limit_rolls_back_growth(self):
        with patch.object(read_cache, "MAX_BYTES", 65536):
            with read_cache.transaction("usage") as cache:
                cache.put("value", 7)
            with self.assertRaises(sqlite3.DatabaseError):
                with read_cache.transaction("usage") as cache:
                    cache.put("value", "x" * 70000)
            with read_cache.transaction("usage") as cache:
                self.assertEqual(cache.get("value"), 7)
        self.assertLessEqual((self.state / "read-cache/v1.sqlite3").stat().st_size, 65536)

    def test_checkout_cache_and_symlink_database_are_refused_without_touching_targets(self):
        with patch.object(store, "state_root", return_value=self.project / "state"):
            with self.assertRaisesRegex(ValueError, "outside the checkout"):
                with read_cache.transaction("bad"):
                    self.fail("opened checkout cache")
        self.assertFalse((self.project / "state").exists())
        directory = self.state / "read-cache"
        directory.mkdir(parents=True)
        target = self.root / "target"
        target.write_text("keep")
        (directory / "v1.sqlite3").symlink_to(target)
        with self.assertRaisesRegex(ValueError, "Unsafe cache"):
            with read_cache.transaction("bad"):
                self.fail("opened linked database")
        self.assertEqual(target.read_text(), "keep")

    def test_locked_database_fails_quickly_and_does_not_change_existing_values(self):
        with read_cache.transaction("usage") as cache:
            cache.put("value", 7)
            with self.assertRaises(sqlite3.OperationalError):
                with read_cache.transaction("usage"):
                    self.fail("acquired a locked cache")
        with read_cache.transaction("usage") as cache:
            self.assertEqual(cache.get("value"), 7)
        self.assertEqual(os.stat(self.state / "read-cache").st_mode & 0o777, 0o700)

    def test_untracked_batch_matches_individual_reads_under_descriptor_pressure(self):
        paths = []
        for index in range(80):
            path = Path(f"dir-{index}") / "nested" / "new.txt"
            (self.project / path).parent.mkdir(parents=True)
            (self.project / path).write_text("line\n" * (1 + index % 4))
            paths.append(str(path))

        limits = resource.getrlimit(resource.RLIMIT_NOFILE)
        if limits[0] != resource.RLIM_INFINITY and limits[0] < 64:
            self.skipTest("requires a soft descriptor limit of at least 64")
        resource.setrlimit(resource.RLIMIT_NOFILE, (64, limits[1]))
        reserved = []
        try:
            # Leave fewer free descriptors than the cache budget, even with its headroom.
            with self.assertRaises(OSError) as exhausted:
                while True:
                    reserved.append(os.open(os.devnull, os.O_RDONLY))
            self.assertEqual(exhausted.exception.errno, errno.EMFILE)
            for _ in range(12):
                os.close(reserved.pop())

            deadline = time.monotonic() + 5
            individual = partial(safe_read.read_bytes, self.project)
            with patch.object(panel_changes, "byte_reader", return_value=nullcontext(individual)):
                expected = panel_changes._untracked_entries(self.project, paths, deadline)
            with read_cache.transaction("untracked") as cache:
                actual = panel_changes._untracked_entries(self.project, paths, deadline, cache)
            self.assertEqual(actual, expected)
            entries, added, count = actual
            self.assertEqual((added, count), (200, 80))
            self.assertEqual([entry.added for entry in entries], [1 + i % 4 for i in range(80)])
        finally:
            for fd in reserved:
                os.close(fd)
            resource.setrlimit(resource.RLIMIT_NOFILE, limits)
