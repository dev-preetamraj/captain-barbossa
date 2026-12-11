import os
import tempfile
import unittest
from pathlib import Path

from captain_barbossa.foundation import store
from captain_barbossa.foundation.runtime import CaptainError


class LockFilesRefuseNonRegularPathsTests(unittest.TestCase):
    def setUp(self):
        tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(tempdir.cleanup)
        self.root = Path(tempdir.name)

    def test_lock_fifo_raises_at_once_naming_path(self):
        fifo = self.root / "graph.lock"
        os.mkfifo(fifo)

        with self.assertRaises(CaptainError) as ctx:
            with store.lock(fifo):
                pass

        self.assertIn(str(fifo), str(ctx.exception))

    def test_lock_symlink_raises_at_once_naming_path(self):
        target = self.root / "target.lock"
        target.write_text("", encoding="utf-8")
        link = self.root / "graph.lock"
        link.symlink_to(target)

        with self.assertRaises(CaptainError) as ctx:
            with store.lock(link):
                pass

        self.assertIn(str(link), str(ctx.exception))
