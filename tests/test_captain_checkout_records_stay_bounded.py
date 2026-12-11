import contextlib
import json
from pathlib import Path
from unittest.mock import patch

from captain_barbossa.checkout import captain_worktrees
from captain_barbossa.foundation import store
from captain_barbossa.foundation.runtime import CaptainError
from captain_barbossa.lifecycle import captain_removal
from tests.home_isolation import GitProjectCase


class CaptainCheckoutRecordsStayBoundedTests(GitProjectCase):
    def setUp(self):
        super().setUp()
        self.enterContext(contextlib.chdir(self.project))
        self.record = captain_worktrees.create(self.project, "feature")
        self.root = Path(self.record["path"])
        self.path = captain_worktrees.record_path(self.project, self.record["id"])
        self.exclude = Path(self.record["binding"]["gitdir"]).parent.parent / "info/exclude"

    def test_blocked_removal_samples_ignored_entries_and_bounds_record(self):
        with self.exclude.open("a") as stream:
            stream.write("\nignored-*\n")
        for index in range(26):
            (self.root / f"ignored-{index:04}").touch()
        with self.assertRaisesRegex(CaptainError, "26 entries.*and 1 more"):
            captain_removal.remove(self.project, self.record["id"])
        record = store.read_json(self.path)
        self.assertLess(self.path.stat().st_size, 65536)
        self.assertEqual(record["removal_ignored"], [f"ignored-{i:04}" for i in range(25)])
        self.assertEqual(record["removal_ignored_omitted"], 1)
        self.assertTrue(self.root.exists())

    def test_wholly_ignored_directory_is_one_entry(self):
        with self.exclude.open("a") as stream:
            stream.write("\n.venv/\n")
        (self.root / ".venv").mkdir()
        (self.root / ".venv" / "0").touch()
        with self.assertRaisesRegex(CaptainError, "1 entries.*.venv/"):
            captain_removal.remove(self.project, self.record["id"])
        self.assertEqual(store.read_json(self.path)["removal_ignored"], [".venv/"])

    def test_failure_reason_is_clipped_at_write(self):
        captain_worktrees.update(
            self.project, self.record["id"], self.record["generation"], failure_reason="x" * 10000
        )
        self.assertEqual(store.read_json(self.path)["failure_reason"], "x" * 2000)

    def test_legacy_record_compacts_in_memory_then_persists_on_update(self):
        legacy = dict(
            self.record,
            failure_reason="x" * 763000,
            removal_error="y" * 10000,
            removal_state="z" * 10000,
            removal_ignored=["p" * 300] * 3000,
        )
        store.write_json(self.path, legacy)
        before = self.path.read_bytes()
        record = captain_worktrees.read(self.project, self.record["id"])
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(record["failure_reason"], "x" * 2000)
        self.assertEqual(record["removal_error"], "y" * 2000)
        self.assertEqual(record["removal_state"], "z" * 2000)
        self.assertEqual(record["removal_ignored"], ["p" * 200] * 25)
        self.assertEqual(record["removal_ignored_omitted"], 2975)
        captain_worktrees.update(self.project, self.record["id"], self.record["generation"])
        self.assertLess(self.path.stat().st_size, 65536)
        self.assertEqual(json.loads(self.path.read_bytes()), record)

    def test_failed_creation_bounds_its_failure_record(self):
        with patch.object(captain_worktrees, "validate", side_effect=CaptainError("x" * 10000)):
            with self.assertRaises(CaptainError):
                captain_worktrees.create(self.project, "failed")
        records, unreadable = captain_worktrees.inventory(self.project)
        self.assertEqual(unreadable, [])
        failed = next(row for row in records if row["branch"] == "failed")
        self.assertEqual(failed["failure_reason"], "x" * 2000)
