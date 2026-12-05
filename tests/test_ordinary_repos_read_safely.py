"""Local Git configuration accepted by the hardened reader."""

import tempfile
import unittest
from pathlib import Path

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
            "[extensions]\nworktreeConfig = true\n",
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
