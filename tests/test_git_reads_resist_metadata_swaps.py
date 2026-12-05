"""Per-call Git isolation does not trust a previous metadata scan or config path."""

import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from captain_barbossa.commands import inspection
from captain_barbossa.foundation import safe_read
from captain_barbossa.foundation.runtime import CaptainError
from captain_barbossa.workspace import panel_changes, panel_state


class GitMetadataSwapTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "repo"
        self.root.mkdir()
        self.git("init", "-q")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        (self.root / "tracked").write_text("before\n")
        self.git("add", "tracked")
        self.git("commit", "-qm", "initial")
        (self.root / "tracked").write_text("after\n")
        self.marker = self.root.parent / "executed"
        self.config = self.root / ".git/config"
        self.original_config = self.config.read_bytes()
        panel_state._GIT_METADATA_CHECKS.clear()
        self.addCleanup(panel_state._GIT_METADATA_CHECKS.clear)
        self.executable = safe_read.hardened_git(self.root, time.monotonic() + 5)

    def git(self, *args, root=None):
        return subprocess.run(
            [str(safe_read.GIT), "-C", str(root or self.root), *args],
            env=safe_read.git_environment(),
            check=True,
            capture_output=True,
        ).stdout

    def attack_config(self):
        self.config.write_bytes(
            self.original_config + f'\n[filter "attack"]\nclean = touch {self.marker}\n'.encode()
        )
        (self.root / ".gitattributes").write_text("* filter=attack\n")

    def test_config_swapped_after_validation_cannot_execute_in_panel_or_inspect(self):
        popen = subprocess.Popen

        def swap(command, *args, **kwargs):
            if "diff" in command:
                self.attack_config()
            return popen(command, *args, **kwargs)

        for reader in ("panel", "inspect"):
            with self.subTest(reader=reader):
                self.config.write_bytes(self.original_config)
                # Swap at spawn, after every validation and private-directory setup.
                with mock.patch.object(subprocess, "Popen", side_effect=swap):
                    if reader == "panel":
                        data, _ = panel_changes.run(
                            self.executable,
                            self.root,
                            (*panel_changes.DIFF, "HEAD", "--"),
                            5,
                            65536,
                        )
                        self.assertIn(b"+after", data)
                    else:
                        data = inspection.git_text(self.root, "diff")
                        self.assertIn("+after", data)
                self.assertFalse(self.marker.exists())

    def test_private_attributes_override_nested_and_index_attributes_on_old_git(self):
        (self.root / "nested").mkdir()
        (self.root / "nested/file").write_text("before\n")
        (self.root / "nested/.gitattributes").write_text("* -diff filter=lfs\n")
        self.git("add", "nested")
        self.git("commit", "-qm", "nested")
        (self.root / "nested/file").write_text("after\n")
        with safe_read.private_git(self.root) as env:
            self.assertNotIn("GIT_ATTR_SOURCE", env)
            result = subprocess.run(
                [
                    *safe_read.git_command(self.executable),
                    "check-attr",
                    "--cached",
                    "filter",
                    "diff",
                    "--",
                    "nested/file",
                ],
                cwd=self.root,
                env=env,
                check=True,
                capture_output=True,
            )
            self.assertEqual(
                result.stdout,
                b"nested/file: filter: unspecified\nnested/file: diff: unspecified\n",
            )
        text, _ = panel_changes.diff(self.executable, self.root, "nested/file", 5)
        self.assertIn("+after", text)

    def test_alternates_added_after_cached_scan_are_not_used(self):
        other = self.root.parent / "other"
        other.mkdir()
        self.git("init", "-q", root=other)
        (other / "secret").write_text("outside object\n")
        oid = self.git("hash-object", "-w", "secret", root=other).decode().strip()
        panel_state._checked(self.root, 5, 60)
        (self.root / ".git/objects/info/alternates").write_text(str(other / ".git/objects") + "\n")
        _, executable = panel_state._checked(self.root, 5, 60)
        with self.assertRaises(subprocess.CalledProcessError):
            panel_changes.run(executable, self.root, ("cat-file", "blob", oid), 5, 65536)
        # Ordinary local objects still work without the newly added alternates.
        self.assertEqual(panel_changes.read(executable, self.root, 5).count, 1)

    def test_object_directory_swaps_after_cached_scan_are_refused(self):
        for name in ("objects", "objects/pack", "objects/ab"):
            with self.subTest(name=name):
                target = self.root / ".git" / name
                target.mkdir(exist_ok=True)
                panel_state._checked(self.root, 5, 60)
                saved = target.with_name(target.name + "-saved")
                target.rename(saved)
                target.symlink_to(saved, target_is_directory=True)
                try:
                    _, executable = panel_state._checked(self.root, 5, 60)
                    with self.assertRaises((CaptainError, OSError)):
                        panel_changes.read(executable, self.root, 5)
                finally:
                    target.unlink()
                    saved.rename(target)

    def test_private_metadata_is_removed_after_failure(self):
        directory = None
        with self.assertRaisesRegex(RuntimeError, "test failure"):
            with safe_read.private_git(self.root) as env:
                directory = Path(env["GIT_DIR"])
                self.assertEqual((directory / "config").read_bytes(), self.original_config)
                self.assertFalse((directory / "objects/info/alternates").exists())
                raise RuntimeError("test failure")
        self.assertFalse(directory.exists())
