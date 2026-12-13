"""The panel's changes row: tracked files from one bounded Git diff, a collapsible list, and navigation."""

import curses
import os
import subprocess
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from captain_barbossa.checkout import worktrees
from captain_barbossa.commands import inspection
from captain_barbossa.foundation import safe_read
from captain_barbossa.foundation.runtime import CaptainError
from captain_barbossa.foundation.sessions import Session
from captain_barbossa.workspace import panel, panel_changes, panel_diff, panel_state
from captain_barbossa.workspace.panel_changes import FileChange
from captain_barbossa.workspace.panel_state import CrewRow, Snapshot

CHANGES = (
    FileChange("M", "src/captain_barbossa/workspace/panel.py", 34, 8),
    FileChange("M", "src/captain_barbossa/workspace/panel_state.py", 21, 5),
    FileChange("A", "tests/test_panel_changes_view.py", 19, 0),
    FileChange("M", "docs/panel.md", 6, 3),
    FileChange("M", "tests/test_panel.py", 2, 1),
)


def sample():
    return Snapshot(
        "captain-barbossa",
        "main",
        82,
        17,
        5,
        1440,
        (
            CrewRow("Will", "asked", "panel width", 120, "gpt-6-astra", 0.18),
            CrewRow("Jack", "working", "viewer tabs", 480, "gpt-6.2-sol", 0.42),
        ),
        (),
        1.08,
        42600,
        CHANGES,
    )


class ChangedFilesGitTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve() / "repo"
        self.root.mkdir()
        self.enterContext(
            patch.dict(os.environ, {"CAPTAIN_STATE_ROOT": str(self.root.parent / "state")})
        )
        self.git("init", "-q")
        self.git("config", "user.name", "Panel Test")
        self.git("config", "user.email", "panel@example.com")
        for name, data in (("kept.txt", b"one\ntwo\n"), ("gone.txt", b"x\n"), ("blob", b"\0\1")):
            (self.root / name).write_bytes(data)
        self.git("add", ".")
        self.git("commit", "-qm", "initial")

    def git(self, *args):
        return subprocess.run(
            [str(safe_read.GIT), *args], cwd=self.root, check=True, capture_output=True, text=True
        ).stdout.strip()

    def change(self):
        (self.root / "kept.txt").write_text("one\nthree\nfour\n")
        (self.root / "gone.txt").unlink()
        (self.root / "blob").write_bytes(b"\0\2")
        (self.root / "new.txt").write_text("added\n")
        self.git("add", "new.txt")

    def executable(self):
        return safe_read.hardened_git(self.root, time.monotonic() + 5)

    def test_untracked_batch_opens_the_canonical_root_only_once(self):
        paths = [f"new-{index}.txt" for index in range(100)]
        for path in paths:
            (self.root / path).write_text("one\ntwo\n")
        with (
            patch.object(panel_changes, "run", return_value=("\0".join(paths).encode(), False)),
            patch.object(safe_read, "_open_root", wraps=safe_read._open_root) as opened,
        ):
            entries, added, count = panel_changes._untracked(None, self.root, 2.0)
        self.assertEqual((added, count), (200, 100))
        self.assertTrue(all(entry.added == 2 for entry in entries))
        self.assertEqual(opened.call_count, 1)

    def test_cached_untracked_counts_invalidate_edits_and_refuse_new_symlinks(self):
        path = self.root / "new.txt"
        path.write_text("one\ntwo\n")
        self.assertEqual(self.read().added, 2)
        with patch.object(panel_changes, "_read_text", side_effect=AssertionError("reread")):
            self.assertEqual(self.read().added, 2)
        before = path.stat()
        path.write_text("one two\n")
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.assertEqual(self.read().added, 1)
        original = self.root / "saved.txt"
        path.rename(original)
        path.symlink_to(original)
        entry = next(file for file in self.read().files if file.path == "new.txt")
        self.assertIsNone(entry.added)

    def test_batch_reader_reuses_directory_descriptors_not_file_contents(self):
        parent = self.root.joinpath(*[f"level-{i}" for i in range(10)])
        parent.mkdir(parents=True)
        paths = []
        for index in range(50):
            path = parent / f"{index}.txt"
            path.write_text("line\n")
            paths.append(str(path.relative_to(self.root)))
        with (
            patch.object(panel_changes, "run", return_value=("\0".join(paths).encode(), False)),
            patch.object(safe_read.os, "open", wraps=os.open) as opened,
        ):
            self.assertEqual(panel_changes._untracked(None, self.root, 2.0)[1], 50)
        self.assertLess(opened.call_count, 100)

    def test_untracked_cache_failure_is_a_read_only_fallback(self):
        (self.root / "new.txt").write_text("line\n")
        with patch.object(panel_changes.read_cache, "transaction", side_effect=OSError("denied")):
            self.assertEqual(self.read().added, 1)
        self.assertFalse((self.root.parent / "state").exists())

    def test_git_config_is_parsed_once_but_revalidated_when_bytes_change(self):
        safe_read._config_entries.cache_clear()
        with patch.object(safe_read.subprocess, "run", wraps=subprocess.run) as run:
            safe_read.validate_git_config(self.root)
            safe_read.validate_git_config(self.root)
        self.assertEqual(run.call_count, 1)
        self.git("config", "diff.external", "unsafe-command")
        with self.assertRaisesRegex(CaptainError, "unsupported setting"):
            safe_read.validate_git_config(self.root)

    def test_batch_reader_bounds_and_rejects_escapes_and_nonregular_files(self):
        with safe_read.byte_reader(self.root) as read:
            self.assertEqual(read("kept.txt", 3), (b"one", True))
            self.assertEqual(read(self.root / "kept.txt"), (b"one\ntwo\n", False))
            for path in ("../outside", self.root.parent / "outside", "bad\0path"):
                with self.subTest(path=path), self.assertRaises(CaptainError):
                    read(path)
            with self.assertRaisesRegex(CaptainError, "regular files"):
                read(".")

    def test_batch_reader_rechecks_symlinks_between_reads(self):
        directory = self.root / "nested"
        directory.mkdir()
        (directory / "file").write_text("inside")
        outside = self.root.parent / "outside"
        outside.mkdir()
        (outside / "file").write_text("secret")
        (self.root / "link").symlink_to(outside / "file")
        with safe_read.byte_reader(self.root) as read:
            self.assertEqual(read("nested/file"), (b"inside", False))
            directory.rename(self.root / "original")
            directory.symlink_to(outside)
            for path in ("nested/file", "link"):
                with self.subTest(path=path), self.assertRaises(OSError):
                    read(path)
        alias = self.root.parent / "alias"
        alias.symlink_to(self.root)
        with self.assertRaises(OSError), safe_read.byte_reader(alias):
            self.fail("symlink root was opened")

    def test_list_and_header_counts_come_from_the_same_tracked_diff(self):
        self.change()
        _, added, removed, count, files = panel_state._git(self.root, 2.0, 60.0)
        self.assertEqual(
            sorted(files, key=lambda file: file.path),
            [
                FileChange("M", "blob", None, None),
                FileChange("D", "gone.txt", 0, 1),
                FileChange("M", "kept.txt", 2, 1),
                FileChange("A", "new.txt", 1, 0),
            ],
        )
        self.assertEqual((added, removed, count), (3, 2, 4))

    def test_common_tool_config_corpus_and_scalar_executors(self):
        self.change()
        branch = self.git("branch", "--show-current")
        marker = self.root / "executed"
        command = f"touch {marker}"
        hooks = self.root / "hooks"
        hooks.mkdir()
        hook = hooks / "post-checkout"
        hook.write_text(f"#!/bin/sh\n{command}\n")
        hook.chmod(0o755)
        settings = {
            "lfs.repositoryformatversion": "0",
            "remote.origin.gh-resolved": "base",
            "remote.origin.pushurl": "ssh://example.invalid/repo",
            "remote.origin.tagopt": "--no-tags",
            "remote.origin.prune": "true",
            f"branch.{branch}.vscode-merge-base": "main",
            f"branch.{branch}.rebase": "true",
            "submodule.example.url": "https://example.invalid/repo",
            "submodule.example.active": "true",
            "pull.rebase": "true",
            "pull.ff": "only",
            "core.autocrlf": "input",
            "core.safecrlf": "warn",
            "custom-tool.some-setting": "quoted value with \\ slash",
            "core.hooksPath": str(hooks),
            "core.fsmonitor": command,
            "core.sshCommand": command,
            "core.gitProxy": command,
            "core.askPass": command,
            "core.pager": command,
            "core.editor": command,
            "core.alternateRefsCommand": command,
            "sequence.editor": command,
            "credential.helper": "!" + command,
            "diff.orderFile": str(self.root.parent / "missing-order-file"),
            "mailmap.file": str(self.root.parent / "missing-mailmap"),
            "core.excludesFile": str(self.root.parent / "missing-ignore"),
            "core.attributesFile": str(self.root.parent / "missing-attributes"),
            "protocol.https.allow": "always",
        }
        for key, value in settings.items():
            with self.subTest(key=key):
                self.git("config", key, value)
                label, added, removed, count, _ = panel_state._git(self.root, 2.0, 0)
                self.assertEqual((label, added, removed, count), (branch, 5, 2, 5))
                self.assertIn("kept.txt", inspection.git_text(self.root, "status"))
                self.assertIn(b"kept.txt", worktrees.git(self.root, "status", "--porcelain"))
                self.assertFalse(marker.exists())
        linked = self.root.parent / "linked"
        worktrees.validate_repository(self.root)
        worktrees.git(self.root, "worktree", "add", "-b", "linked", linked, "HEAD")
        (linked / "kept.txt").write_text("linked change\n")
        self.assertEqual(panel_state._git(linked, 2.0, 0)[:4], ("linked", 1, 2, 1))
        self.assertIn("kept.txt", inspection.git_text(linked, "status"))
        self.assertFalse(marker.exists())
        (self.root / ".git/hooks/ignored-link").symlink_to(self.root.parent / "missing")
        self.assertEqual(panel_state._git(self.root, 2.0, 0)[1:4], (5, 2, 5))
        admin = self.root / ".git/worktrees/linked/gitdir"
        admin.write_text(str(self.root / "not-the-linked-checkout"))
        self.assertEqual(panel_state._git(linked, 2.0, 0), ("-", None, None, None, ()))
        with self.assertRaisesRegex(CaptainError, "not reciprocal"):
            inspection.git_text(linked, "status")

    def test_unborn_branches_use_the_object_formats_empty_tree(self):
        for object_format in ("sha1", "sha256"):
            with self.subTest(object_format=object_format):
                root = self.root.parent / object_format
                self.git("init", "-q", "-b", "fresh", f"--object-format={object_format}", str(root))
                self.assertEqual(panel_state._git(root, 2.0, 0), ("fresh", 0, 0, 0, ()))
                (root / "new.txt").write_text("staged\n")
                self.git("-C", str(root), "add", "new.txt")
                (root / "new.txt").write_text("staged\nunstaged\n")
                self.assertEqual(
                    panel_state._git(root, 2.0, 0),
                    ("fresh", 2, 0, 1, (FileChange("A", "new.txt", 2, 0),)),
                )
                executable = safe_read.hardened_git(root, time.monotonic() + 5)
                text, cut = panel_changes.diff(executable, root, "new.txt", 2.0)
                self.assertFalse(cut)
                self.assertIn("+unstaged", text)
                with patch.object(panel_changes, "LIST_LIMIT", 1):
                    changes = panel_changes.read(executable, root, 2.0)
                self.assertEqual((changes.added, changes.removed, changes.count), (2, 0, 1))
                self.assertEqual(changes.files, ())
                self.assertFalse((root / ".git/refs/heads/fresh").exists())

    def test_submodule_gitdir_requires_a_reciprocal_local_worktree(self):
        self.git(
            "-c",
            "protocol.file.allow=always",
            "submodule",
            "add",
            "-q",
            str(self.root),
            "deps/jsregexp",
        )
        root = self.root / "deps/jsregexp"
        branch = self.git("-C", str(root), "branch", "--show-current")
        (root / "kept.txt").write_text("submodule change\n")
        self.assertEqual(panel_state._git(root, 2.0, 0)[:4], (branch, 1, 2, 1))
        self.assertIn("kept.txt", inspection.git_text(root, "status"))
        self.assertIn(b"kept.txt", worktrees.git(root, "status", "--porcelain"))
        self.assertIn(
            "+submodule change",
            panel_changes.diff(safe_read.GIT, root, "kept.txt", 2.0)[0],
        )
        admin = self.root / ".git/modules/deps/jsregexp"
        self.git("config", "--file", str(admin / "config"), "include.path", "/missing")
        with self.assertRaisesRegex(CaptainError, "unsupported section"):
            safe_read.validate_git_config(root)
        self.git("config", "--file", str(admin / "config"), "--unset", "include.path")
        unsafe = admin / "objects/escape"
        unsafe.symlink_to(self.root.parent)
        with self.assertRaisesRegex(CaptainError, "symlink"):
            safe_read.hardened_git(root, time.monotonic() + 5)
        unsafe.unlink()
        self.git("config", "--file", str(admin / "config"), "core.worktree", str(self.root))
        self.assertEqual(panel_state._git(root, 2.0, 0), ("-", None, None, None, ()))
        with self.assertRaisesRegex(CaptainError, "not reciprocal"):
            inspection.git_text(root, "status")
        self.git("config", "--file", str(admin / "config"), "--unset", "core.worktree")
        with self.assertRaisesRegex(CaptainError, "no reciprocal"):
            safe_read.validate_git_config(root)

    def test_many_loose_objects_do_not_exhaust_metadata_entry_or_time_budget(self):
        import hashlib
        import zlib

        objects = self.root / ".git/objects"
        for index in range(10_050):
            content = f"unreachable blob {index}".encode()
            data = f"blob {len(content)}".encode() + b"\0" + content
            oid = hashlib.sha1(data).hexdigest()
            directory = objects / oid[:2]
            directory.mkdir(exist_ok=True)
            (directory / oid[2:]).write_bytes(zlib.compress(data))
        (objects / "pack" / "ordinary.promisor").touch()
        safe_read.git_metadata_and_executable(self.root, time.monotonic() - 1)
        self.change()
        self.assertEqual(panel_state._git(self.root, 2.0, 0)[1:4], (3, 2, 4))

    def test_detached_head_shows_short_commit_and_tracked_changes(self):
        self.git("checkout", "--detach")
        self.change()
        label, added, removed, count, files = panel_state._git(self.root, 2.0, 60.0)
        self.assertEqual(label, self.git("rev-parse", "--short", "HEAD"))
        self.assertEqual((added, removed, count), (3, 2, 4))
        self.assertIn(FileChange("M", "kept.txt", 2, 1), files)

    def test_too_many_files_keeps_counts_but_lists_nothing(self):
        self.change()
        with patch.object(panel_changes, "LIST_LIMIT", 16):
            changes = panel_changes.read(self.executable(), self.root, 2.0)
        self.assertEqual((changes.added, changes.removed, changes.count), (3, 2, 4))
        self.assertEqual(changes.files, ())

    def read(self):
        return panel_changes.read(self.executable(), self.root, 2.0)

    def test_untracked_files_in_nested_directories_are_each_listed(self):
        (self.root / "a/b").mkdir(parents=True)
        (self.root / "a/one.txt").write_text("1\n")
        (self.root / "a/b/two.txt").write_text("1\n2")
        (self.root / "new.txt").write_text("a\nb\nc\n")
        _, added, removed, count, files = panel_state._git(self.root, 2.0, 60.0)
        self.assertEqual(
            files,
            (
                FileChange("?", "a/b/two.txt", 2, 0),
                FileChange("?", "a/one.txt", 1, 0),
                FileChange("?", "new.txt", 3, 0),
            ),
        )
        self.assertEqual((added, removed, count), (6, 0, 3))

    def test_ignored_files_are_not_listed(self):
        (self.root / ".gitignore").write_text("*.log\nbuild/\n")
        self.git("add", ".gitignore")
        self.git("commit", "-qm", "ignore")
        (self.root / "debug.log").write_text("x\n")
        (self.root / "build").mkdir()
        (self.root / "build/out.txt").write_text("x\n")
        changes = self.read()
        self.assertEqual((changes.count, changes.files), (0, ()))

    def test_binary_untracked_file_shows_no_counts(self):
        (self.root / "image.bin").write_bytes(b"\0\1\2")
        (self.root / "latin.txt").write_bytes(b"caf\xe9\n")
        changes = self.read()
        self.assertEqual(
            changes.files,
            (FileChange("?", "image.bin", None, None), FileChange("?", "latin.txt", None, None)),
        )
        self.assertEqual((changes.added, changes.count), (0, 2))
        text, cut = panel_changes.diff(
            self.executable(), self.root, "image.bin", 2.0, untracked=True
        )
        self.assertEqual(panel_diff.parse(text, cut)[0].body, "binary file")

    def test_untracked_symlink_is_listed_but_its_target_is_never_read(self):
        outside = self.root.parent / "secret.txt"
        outside.write_text("top secret\n")
        (self.root / "link").symlink_to(outside)
        changes = self.read()
        self.assertEqual(changes.files, (FileChange("?", "link", None, None),))
        self.assertEqual(changes.added, 0)
        text, cut = panel_changes.diff(self.executable(), self.root, "link", 2.0, untracked=True)
        self.assertNotIn("secret", text)
        self.assertEqual(panel_diff.parse(text, cut)[0].body, "binary file")

    def test_untracked_diff_is_all_added(self):
        (self.root / "new.txt").write_text("one\ntwo\n")
        text, cut = panel_state.diff(
            Session(Path(self.temp.name), {"project": str(self.root), "crew": {}}),
            "new.txt",
            2.0,
            60.0,
            untracked=True,
        )
        self.assertEqual((text, cut), ("@@ -0,0 +1,2 @@\n+one\n+two\n", False))

    def test_untracked_diff_is_cut_at_a_line_boundary(self):
        (self.root / "new.txt").write_text("\n" * 100)
        with patch.object(panel_changes, "DIFF_LIMIT", 50):
            text, cut = panel_changes.diff(
                self.executable(), self.root, "new.txt", 2.0, untracked=True
            )
        self.assertTrue(cut)
        self.assertLessEqual(len(text.encode()), 50)
        self.assertTrue(text.endswith("\n"))
        self.assertTrue(all(line == "+" for line in text.splitlines()[1:]))

    def test_too_many_untracked_paths_refuses_to_read(self):
        (self.root / "a.txt").write_text("x\n")
        with patch.object(panel_changes, "LIST_LIMIT", 2):
            with self.assertRaisesRegex(
                panel_changes.UntrackedLimitError, "Too many untracked files"
            ):
                self.read()
            self.assertEqual(panel_state._git(self.root, 2.0, 0)[1:], (None, None, None, ()))
        self.assertEqual(panel_state._GIT_ERRORS[str(self.root)], "Too many untracked files")

    def test_file_diff_is_cut_at_the_byte_limit(self):
        (self.root / "kept.txt").write_text("changed line\n" * 200)
        text, cut = panel_changes.diff(self.executable(), self.root, "kept.txt", 2.0)
        self.assertFalse(cut)
        self.assertIn("+changed line", text)
        with patch.object(panel_changes, "DIFF_LIMIT", 100):
            text, cut = panel_changes.diff(self.executable(), self.root, "kept.txt", 2.0)
        self.assertTrue(cut)
        self.assertLessEqual(len(text.encode()), 100)

    def test_diff_pathspec_is_literal_and_session_scoped(self):
        self.change()
        meta = {"project": str(self.root), "crew": {}}
        session = Session(Path(self.temp.name), meta)
        text, cut = panel_state.diff(session, "kept.txt", 2.0, 60.0)
        self.assertIn("+three", text)
        self.assertEqual(panel_state.diff(session, "*.txt", 2.0, 60.0), ("", False))

    def test_local_lfs_filters_are_disabled_for_all_hardened_git_callers(self):
        (self.root / ".gitattributes").write_text("*.txt filter=lfs\n")
        self.git("add", ".gitattributes")
        self.git("commit", "-qm", "attributes")
        self.change()
        branch = self.git("branch", "--show-current")
        marker = self.root / "executed"
        for key, value in (
            ("clean", f"touch {marker}; cat"),
            ("smudge", f"touch {marker}; cat"),
            ("process", f"touch {marker}"),
            ("required", "true"),
        ):
            self.git("config", f"filter.lfs.{key}", value)
        self.assertEqual(panel_state._git(self.root, 2.0, 0)[:4], (branch, 3, 2, 4))
        self.assertIn("+three", panel_changes.diff(safe_read.GIT, self.root, "kept.txt", 2.0)[0])
        self.assertIn("kept.txt", inspection.git_text(self.root, "status"))
        self.assertIn("+three", inspection.git_text(self.root, "diff"))
        self.assertIn(b"kept.txt", worktrees.git(self.root, "status", "--porcelain"))
        linked = self.root.parent / "lfs-linked"
        worktrees.git(self.root, "worktree", "add", "--detach", linked, "HEAD")
        self.assertFalse(marker.exists())

    def test_large_branch_metadata_config_is_accepted(self):
        self.change()
        branch = self.git("branch", "--show-current")
        with (self.root / ".git/config").open("a") as config:
            for index in range(2500):
                config.write(f'[branch "feature-{index}"]\n\tvscode-merge-base = main\n')
        self.assertGreater((self.root / ".git/config").stat().st_size, 65536)
        self.assertEqual(panel_state._git(self.root, 2.0, 0)[:4], (branch, 3, 2, 4))
        self.assertIn("kept.txt", inspection.git_text(self.root, "status"))

    def test_non_repository_has_a_plain_outcome(self):
        root = self.root.parent / "exp-tracker"
        root.mkdir()
        self.assertEqual(panel_state._git(root, 2.0, 0), ("-", None, None, None, ()))
        self.assertEqual(panel_state._GIT_ERRORS[str(root)], "No Git repository")

    def test_diff_failure_preserves_branch_and_error(self):
        branch = self.git("branch", "--show-current")
        for error, label in (
            (CaptainError("refused diff /private/path"), "Git safety refusal"),
            (subprocess.CalledProcessError(128, "diff"), "Git read failed"),
            (subprocess.TimeoutExpired("diff", 1), "Git timed out"),
            (PermissionError("private path"), "Git permission denied"),
            (FileNotFoundError("private path"), "Git metadata missing"),
            (ValueError("private path"), "Git unavailable"),
        ):
            with self.subTest(error=error), patch.object(panel_changes, "read", side_effect=error):
                self.assertEqual(
                    panel_state._git(self.root, 2.0, 0), (branch, None, None, None, ())
                )
                self.assertEqual(panel_state._GIT_ERRORS[str(self.root)], label)

    def test_git_config_is_rechecked_even_with_cached_metadata(self):
        self.change()
        branch = self.git("branch", "--show-current")
        self.git("config", "lfs.repositoryformatversion", "0")
        session = Session(Path(self.temp.name), {"project": str(self.root), "crew": {}})
        _, added, removed, count, files = panel_state._git(self.root, 2.0, 60.0)
        self.assertEqual((added, removed, count), (3, 2, 4))
        self.assertIn(FileChange("M", "kept.txt", 2, 1), files)
        self.assertIn("+three", panel_state.diff(session, "kept.txt", 2.0, 60.0)[0])
        with (self.root / ".git/config").open("a") as config:
            config.write('[filter "x"]\n\tclean = cat\n')
        with patch.object(panel_changes.subprocess, "Popen", wraps=subprocess.Popen) as popen:
            with self.assertRaisesRegex(CaptainError, "unsupported section"):
                panel_state.diff(session, "kept.txt", 2.0, 60.0)
            self.assertEqual(panel_state._git(self.root, 2.0, 60.0), (branch, None, None, None, ()))
        self.assertFalse(any("diff" in call.args[0] for call in popen.call_args_list))

    def test_config_change_between_git_calls_refuses_the_diff(self):
        self.change()
        branch = self.git("branch", "--show-current")
        head_label = panel_changes.head_label

        def change_config(*args):
            label = head_label(*args)
            with (self.root / ".git/config").open("a") as config:
                config.write('[filter "x"]\n\tclean = cat\n')
            return label

        with (
            patch.object(panel_changes, "head_label", side_effect=change_config),
            patch.object(panel_changes.subprocess, "Popen", wraps=subprocess.Popen) as popen,
        ):
            self.assertEqual(panel_state._git(self.root, 2.0, 60.0), (branch, None, None, None, ()))
        self.assertFalse(any("diff" in call.args[0] for call in popen.call_args_list))
        self.assertTrue(any("symbolic-ref" in call.args[0] for call in popen.call_args_list))
        self.assertIn("--no-includes", popen.call_args_list[-1].args[0])


class ChangedFilesViewTests(unittest.TestCase):
    def setUp(self):
        self.snapshot = sample()

    def test_changes_row_is_closed_by_default(self):
        rows = panel.render(self.snapshot, 40, None)
        self.assertEqual(rows[2].text, f"  {'▸ +82 −17 · 5 files':<33}24m  ")
        self.assertEqual(rows[2].name, panel.CHANGES)
        self.assertFalse(any(isinstance(row.name, tuple) and row.name[0] == "file" for row in rows))

    def test_open_list_matches_the_mock(self):
        focus = panel.file_key(CHANGES[1].path)
        rows = panel.render(self.snapshot, 40, None, focus, opened=True)
        self.assertEqual(
            [row.text for row in rows[2:8]],
            [
                f"  {'▾ +82 −17 · 5 files':<33}24m  ",
                "    M …/workspace/panel.py      +34 −8  ",
                "  › M …/panel_state.py          +21 −5  ",
                "    A …st_panel_changes_view.py +19 −0  ",
                "    M docs/panel.md              +6 −3  ",
                "    M tests/test_panel.py        +2 −1  ",
            ],
        )
        self.assertEqual([row.selected for row in rows[2:8]], [0, 0, 1, 0, 0, 0])
        self.assertFalse(any(row.selected for row in rows if row.name in ("Will", "Jack")))
        self.assertEqual(rows[-1].text.strip(), "↑↓ select · ↵ diff · esc")
        self.assertIn(panel.Span("Will", "secondary"), rows[-4].spans)
        for cols in (32, 40, 48):
            rows = panel.render(self.snapshot, cols, None, focus, opened=True)
            self.assertTrue(all(len(row.text) == cols for row in rows))

    def test_header_hint_follows_list_state(self):
        for opened, hint in ((False, "↑↓ select · ↵ files"), (True, "↑↓ select · ↵ hide")):
            rows = panel.render(self.snapshot, 40, None, panel.CHANGES, opened=opened)
            self.assertTrue(rows[2].selected)
            self.assertEqual(rows[-1].text.strip(), hint)

    def test_binary_and_unlisted_files(self):
        binary = replace(self.snapshot, changes=(FileChange("M", "logo.png", None, None),))
        rows = panel.render(binary, 40, None, opened=True)
        self.assertEqual(rows[3].text, f"    M logo.png{'bin':>24}  ")
        unlisted = replace(self.snapshot, changes=())
        rows = panel.render(unlisted, 40, None, opened=True)
        self.assertEqual(rows[3].text.strip(), "Too many files to list.")

    def test_no_changes_row_is_not_a_cursor_stop(self):
        clean = replace(self.snapshot, added=0, removed=0, files=0, changes=())
        rows = panel.render(clean, 40, None)
        self.assertTrue(rows[2].text.startswith("  +0 −0 · 0 files "))
        self.assertIsNone(rows[2].name)
        self.assertEqual(panel._order(clean, True), ["Will", "Jack"])

    def test_long_list_is_windowed_so_crew_stay_in_view(self):
        files = tuple(FileChange("M", f"src/file_{n:02}.py", n, 1) for n in range(60))
        snapshot = replace(self.snapshot, files=60, changes=files)
        recorder = Recorder(snapshot, height=30, keys=[curses.KEY_UP, 10] + [ord("j")] * 40)
        texts = [row.text for row in recorder.run()[-1]]
        self.assertEqual(len(texts), 30)
        # 15 rows without the list leave 15: fourteen files and the range row.
        self.assertIn("  › M src/file_39.py", texts[16])
        self.assertEqual(texts[17].strip(), "27–40 of 60 files")
        self.assertEqual(sum("src/file_" in text for text in texts), 14)
        self.assertEqual(texts[20].strip(), "Crew                               2")
        self.assertTrue(texts[21].strip().startswith("Will"))
        self.assertEqual(texts[-1].strip(), "↑↓ select · ↵ diff · esc")

    def test_full_footer_stays_at_bottom_as_the_list_opens_and_scrolls(self):
        many = tuple(replace(self.snapshot.crew[0], name=f"Crew-{n}") for n in range(12))
        for crew, height in (((), 30), (self.snapshot.crew, 40), (many, 10)):
            with self.subTest(crew=len(crew), height=height):
                snapshot = replace(self.snapshot, crew=crew)
                models = {entry.name: entry.model for entry in crew}
                keys = [curses.KEY_UP if crew else curses.KEY_DOWN, 10, ord("j")]
                frames = Recorder(snapshot, height=height, keys=keys + [ord("j")] * 20).run()
                for index, frame in enumerate(frames):
                    has_hint = bool(index or crew)
                    footer_size = 2 + (2 if crew else 0) + has_hint
                    self.assertEqual(len(frame), height)
                    footer = frame[-footer_size:]
                    self.assertEqual(footer[0].text, "  " + "─" * 36 + "  ")
                    self.assertEqual(sum("─" in row.text for row in frame), 1)
                    if crew:
                        name = footer[1].text.split()[0]
                        self.assertIn(name, models)
                        self.assertEqual(footer[2].text.strip(), models[name])
                    session = footer[-2 if has_hint else -1]
                    self.assertEqual(session.text, "  Session            $1.08 · 42.6k tok  ")
                    self.assertTrue(all(row.text.strip() for row in footer))
                    self.assertFalse(any(row.name or row.selected for row in footer))
                self.assertEqual(frames[2][-1].text.strip(), "↑↓ select · ↵ hide")
                self.assertEqual(frames[3][-1].text.strip(), "↑↓ select · ↵ diff · esc")
                if crew:
                    self.assertEqual(frames[3][-4].text.split()[0], crew[0].name)
                    self.assertEqual(frames[-1][-4].text.split()[0], crew[-1].name)
                    selected = [row.name for row in frames[-1] if row.selected]
                    self.assertEqual(selected, [crew[-1].name] * 2)

    def test_very_short_panes_keep_session_then_rule_then_details(self):
        rule, session = "─" * 36, "Session            $1.08 · 42.6k tok"
        for expected in (
            [session],
            [rule, session],
            [rule, "Will                           $0.18", session],
            [rule, "Will                           $0.18", "gpt-6-astra", session],
        ):
            with self.subTest(height=len(expected)):
                (frame,) = Recorder(self.snapshot, height=len(expected)).run()
                self.assertEqual([row.text.strip() for row in frame], expected)


class Recorder:
    """Drive `_run` with keys and keep every drawn frame."""

    def __init__(self, snapshot, *, height=40, keys=(), read_diff=None):
        self.snapshot, self.height, self.keys = snapshot, height, list(keys)
        self.read_diff = read_diff
        self.frames = []
        self.viewer = Mock()

    def run(self):
        screen = Mock()
        screen.getmaxyx.return_value = (self.height, 40)
        screen.getch.side_effect = [*self.keys, KeyboardInterrupt]
        with (
            patch.object(panel.curses, "curs_set"),
            patch.object(panel.curses, "mousemask"),
            patch.object(panel, "_colors", return_value={}),
            patch.object(panel, "_draw", side_effect=lambda _, rows, __: self.frames.append(rows)),
        ):
            try:
                panel._run(
                    screen,
                    lambda: self.snapshot,
                    self.viewer,
                    interval=60.0,
                    read_diff=self.read_diff,
                )
            except KeyboardInterrupt:
                pass
        return self.frames


class ChangedFilesNavigationTests(unittest.TestCase):
    def setUp(self):
        self.snapshot = sample()

    def test_up_from_first_crew_reaches_changes_and_enter_toggles_the_list(self):
        frames = Recorder(self.snapshot, keys=[curses.KEY_UP, 10, ord("j"), 27, 10, 10]).run()
        self.assertTrue(frames[1][2].selected)
        self.assertNotIn("panel.py", "".join(row.text for row in frames[1]))
        self.assertIn("▾", frames[2][2].text)
        self.assertTrue(frames[3][3].selected)  # first file
        self.assertIn("▸", frames[4][2].text)  # Esc closes the list onto the changes row
        self.assertTrue(frames[4][2].selected)
        self.assertIn("▾", frames[5][2].text)
        self.assertIn("▸", frames[6][2].text)

    def test_enter_opens_the_file_diff_and_escape_returns_to_the_same_file(self):
        text = "diff --git a/docs/panel.md b/docs/panel.md\n@@ -1,1 +1,1 @@\n-old\n+new\n"
        read = Mock(return_value=(text, False))
        keys = [curses.KEY_UP, 10, ord("j"), ord("j"), ord("j"), ord("j"), 10, ord("j"), 27]
        frames = Recorder(self.snapshot, keys=keys, read_diff=read).run()
        read.assert_called_once_with("docs/panel.md", untracked=False)
        diff = frames[-2]
        self.assertEqual(diff[1].text, f"  M panel.md{'+6 −3':>26}  ")
        self.assertEqual(diff[2].text.strip(), "docs/")
        self.assertEqual(diff[4].bg, "hunk")
        self.assertEqual(diff[5].text, " 1 - old".ljust(40))
        self.assertEqual(diff[5].bg, "del")
        back = frames[-1]
        selected = [row.text for row in back if row.selected]
        self.assertEqual(selected, ["  › M docs/panel.md              +6 −3  "])

    def test_click_on_a_file_opens_its_diff_and_back_row_returns(self):
        read = Mock(return_value=("@@ -1 +1 @@\n-a\n+b\n", False))
        frames = Recorder(self.snapshot, read_diff=read)
        frames.keys = [curses.KEY_UP, 10, curses.KEY_MOUSE, curses.KEY_MOUSE]
        clicks = [(0, 4, 3, 0, curses.BUTTON1_CLICKED), (0, 4, 38, 0, curses.BUTTON1_CLICKED)]
        with patch.object(panel.curses, "getmouse", side_effect=clicks):
            drawn = frames.run()
        read.assert_called_once_with(CHANGES[0].path, untracked=False)
        self.assertEqual(drawn[-2][38].name, panel.BACK)
        self.assertTrue(drawn[-1][3].selected)

    def test_enter_on_an_untracked_file_reads_its_diff_as_untracked(self):
        snapshot = replace(self.snapshot, changes=(FileChange("?", "new.txt", 1, 0),))
        read = Mock(return_value=("@@ -0,0 +1 @@\n+a\n", False))
        Recorder(snapshot, keys=[curses.KEY_UP, 10, ord("j"), 10], read_diff=read).run()
        read.assert_called_once_with("new.txt", untracked=True)

    def test_a_diff_read_failure_stays_on_the_list(self):
        read = Mock(side_effect=CaptainError("Git is unavailable for this checkout."))
        recorder = Recorder(self.snapshot, keys=[curses.KEY_UP, 10, ord("j"), 10], read_diff=read)
        with patch.object(panel, "_message") as message:
            frames = recorder.run()
        message.assert_called_once()
        self.assertTrue(frames[-1][3].selected)
