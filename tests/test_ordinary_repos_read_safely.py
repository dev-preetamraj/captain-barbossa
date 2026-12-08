"""Local Git configuration accepted by the hardened reader."""

import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from captain_barbossa.foundation import safe_read
from captain_barbossa.foundation.runtime import CaptainError
from captain_barbossa.foundation.safe_read import validate_git_config


class GitConfigAllowlistTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.config = self.root / ".git/config"
        self.config.parent.mkdir()

    def test_common_local_settings_are_supported(self):
        self.config.write_text(
            "[core]\nrepositoryformatversion = 0\nbare = false\nautocrlf = input\nsafecrlf = warn\n"
            "[lfs]\nrepositoryformatversion = 0\n"
            '[remote "origin"]\npushurl = git@example.com:owner/repo.git\n'
            "tagopt = --no-tags\nprune = true\ngh-resolved = base\n"
            '[branch "main"]\nrebase = true\n'
            '[submodule "deps/example"]\nurl = ../example.git\nactive = true\n'
            "[submodule]\nactive = deps/*\n"
            "[pull]\nrebase = merges\nff = only\n"
        )
        validate_git_config(self.root)

    def test_config_size_limit_is_one_mebibyte(self):
        self.config.write_text("#" + "x" * (1024 * 1024 - 1))
        validate_git_config(self.root)
        with self.config.open("a") as config:
            config.write("x")
        with self.assertRaisesRegex(CaptainError, "exceeds 1048576 bytes"):
            validate_git_config(self.root)

    def test_lfs_settings_do_not_make_executable_settings_acceptable(self):
        for extra in (
            "[core]\nworktree = /tmp\n",
            "[core]\nbare = true\n",
            "[extensions]\nunknown = true\n",
            '[includeIf "gitdir:*"]\npath = /tmp/other\n',
            '[merge "example"]\ndriver = command\n',
            "[diff]\nexternal = command\n",
            '[filter "LFS"]\nprocess = git-lfs filter-process\n',
            '[filter "other"]\nclean = command\n',
            '[diff "example"]\ntextconv = command\n',
            "[include]\npath = /tmp/other\n",
        ):
            with self.subTest(extra=extra):
                self.config.write_text("[lfs]\nrepositoryformatversion = 0\n" + extra)
                with self.assertRaisesRegex(
                    CaptainError, "unsupported (setting|section|extension)"
                ):
                    validate_git_config(self.root)

    def test_worktree_config_uses_the_same_allowlist_and_size_bound(self):
        self.config.write_text("[extensions]\nworktreeConfig = true\n")
        worktree = self.config.with_name("config.worktree")
        validate_git_config(self.root)
        worktree.write_text("[core]\nautocrlf = input\n")
        validate_git_config(self.root)
        for text in ('[filter "other"]\nclean = command\n', "#" + "x" * (1024 * 1024)):
            with self.subTest(text=text[:20]):
                worktree.write_text(text)
                with self.assertRaisesRegex(CaptainError, "unsupported section|exceeds"):
                    validate_git_config(self.root)

    def test_booleans_are_parsed_by_git(self):
        # Truthy core.bare is refused; truthy worktreeConfig reads this unsafe file.
        self.config.with_name("config.worktree").write_text("[include]\npath = /tmp/other\n")
        for section, key in (("core", "bare"), ("extensions", "worktreeConfig")):
            for lines, refused in (
                ("{k} = 0x0", False),
                ("{k} = Off", False),
                ("{k} =", False),
                ("{k} = true\n{k} = 0x0", False),
                ("{k} = 1k", True),
                ("{k} = Yes", True),
                ("{k}", True),
                ("{k} = 0_0", True),
                ("{k} = 0_0\n{k} = false", True),
            ):
                with self.subTest(key=key, lines=lines):
                    self.config.write_text(f"[{section}]\n{lines.format(k=key)}\n")
                    if refused:
                        with self.assertRaises(CaptainError):
                            validate_git_config(self.root)
                    else:
                        validate_git_config(self.root)

    def test_repeated_noncanonical_booleans_use_one_git_run_per_key(self):
        self.config.write_text(
            "[core]\n" + "bare = yes\n" * 128 + "bare = no\n"
            "[extensions]\n" + "worktreeConfig = yes\n" * 128 + "worktreeConfig = no\n"
        )
        self.config.with_name("config.worktree").write_text("[include]\npath = /tmp/other\n")
        with patch.object(subprocess, "run", wraps=subprocess.run) as run:
            validate_git_config(self.root)
        self.assertEqual(run.call_count, 3)  # One listing and two boolean queries.


class WorktreeConfigIsolationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "main"
        self.root.mkdir()
        self.git(self.root, "init")
        self.git(self.root, "config", "user.name", "Test")
        self.git(self.root, "config", "user.email", "test@example.invalid")
        (self.root / "file").write_text("base\n")
        self.git(self.root, "add", "file")
        self.git(self.root, "commit", "-m", "base")
        self.linked = self.base / "linked"
        self.sibling = self.base / "sibling"
        for path in (self.linked, self.sibling):
            self.git(self.root, "worktree", "add", "--detach", str(path))
        self.git(self.root, "config", "extensions.worktreeConfig", "true")
        self.main_config = self.root / ".git/config.worktree"
        self.linked_config = self.root / ".git/worktrees/linked/config.worktree"
        self.sibling_config = self.root / ".git/worktrees/sibling/config.worktree"

    def git(self, root, *args):
        return subprocess.check_output(
            [str(safe_read.GIT), *args],
            cwd=root,
            stderr=subprocess.DEVNULL,
            env=safe_read.git_environment(),
        )

    def query(self, root, *args):
        executable = safe_read.hardened_git(root, time.monotonic() + 5)
        with safe_read.private_git(root) as env:
            return subprocess.check_output(
                [*safe_read.git_command(executable), *args],
                cwd=root,
                env=env,
            )

    def test_only_selected_worktree_settings_override_common_config(self):
        self.git(self.root, "config", "core.autocrlf", "false")
        self.main_config.write_text("[core]\nautocrlf = input\n")
        self.linked_config.write_text("[core]\nautocrlf = true\n")
        self.sibling_config.write_text("[include]\npath = /tmp/untrusted\n")
        for root, expected in ((self.root, b"input\n"), (self.linked, b"true\n")):
            with self.subTest(root=root):
                self.assertEqual(self.query(root, "config", "--get", "core.autocrlf"), expected)
                (root / "file").write_text("changed\n")
                self.assertIn(b"file", self.query(root, "status", "--porcelain"))
                self.assertIn(b"+changed", self.query(root, "diff", "--", "file"))
        with self.assertRaises(CaptainError):
            self.query(self.sibling, "status", "--porcelain")

    def test_sibling_symlink_does_not_block_or_leak(self):
        self.sibling_config.symlink_to(self.base / "missing")
        self.assertEqual(self.query(self.linked, "status", "--porcelain"), b"")
        self.assertEqual(self.query(self.root, "status", "--porcelain"), b"")

    def test_current_config_symlink_is_refused(self):
        target = self.base / "outside"
        target.write_text("[core]\nautocrlf = input\n")
        self.linked_config.symlink_to(target)
        with self.assertRaises(OSError):
            self.query(self.linked, "status", "--porcelain")

    def test_worktree_config_name_does_not_hide_object_store_symlinks(self):
        (self.root / ".git/objects/pack/config.worktree").symlink_to(self.base / "missing")
        with self.assertRaisesRegex(CaptainError, "symlink"):
            self.query(self.linked, "status", "--porcelain")

    def untracked(self, root):
        return self.query(root, "ls-files", "--others", "--exclude-standard").split()

    def test_info_exclude_hides_ignored_files_in_plain_and_linked_checkouts(self):
        (self.root / ".git/info/exclude").write_text("local.txt\n")
        for root in (self.root, self.linked):
            with self.subTest(root=root):
                (root / "local.txt").write_text("x\n")
                (root / "shown.txt").write_text("x\n")
                self.assertEqual(self.untracked(root), [b"shown.txt"])

    def test_info_exclude_symlink_is_not_followed(self):
        target = self.base / "outside"
        target.write_text("local.txt\n")
        exclude = self.root / ".git/info/exclude"
        exclude.unlink(missing_ok=True)
        exclude.symlink_to(target)
        (self.root / "local.txt").write_text("x\n")
        with safe_read.private_git(self.root) as env:
            listed = subprocess.check_output(
                [str(safe_read.GIT), "ls-files", "--others", "--exclude-standard"],
                cwd=self.root,
                env=env,
            )
        self.assertEqual(listed.split(), [b"local.txt"])

    def test_private_view_revalidates_current_worktree_config(self):
        safe_read.hardened_git(self.linked, time.monotonic() + 5)
        self.linked_config.write_text("[include]\npath = /tmp/untrusted\n")
        with self.assertRaises(CaptainError), safe_read.private_git(self.linked):
            self.fail("unsafe config reached the private Git view")
