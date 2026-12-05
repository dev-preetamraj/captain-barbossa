"""The panel's changes row: tracked files from one bounded Git diff, a collapsible list, and navigation."""

import curses
import subprocess
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from captain_barbossa.foundation import safe_read
from captain_barbossa.foundation.runtime import CaptainError
from captain_barbossa.foundation.sessions import Session
from captain_barbossa.workspace import panel, panel_changes, panel_state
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
        (self.root / "untracked.txt").write_text("not listed\n")

    def executable(self):
        return safe_read.hardened_git(self.root, time.monotonic() + 5)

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

    def test_git_config_is_rechecked_even_with_cached_metadata(self):
        self.change()
        session = Session(Path(self.temp.name), {"project": str(self.root), "crew": {}})
        self.assertIn("+three", panel_state.diff(session, "kept.txt", 2.0, 60.0)[0])
        with (self.root / ".git/config").open("a") as config:
            config.write('[filter "x"]\n\tclean = cat\n')
        with patch.object(panel_changes.subprocess, "Popen") as popen:
            with self.assertRaisesRegex(CaptainError, "unsupported section"):
                panel_state.diff(session, "kept.txt", 2.0, 60.0)
            self.assertEqual(panel_state._git(self.root, 2.0, 60.0), ("-", None, None, None, ()))
        popen.assert_not_called()

    def test_config_change_between_git_calls_refuses_the_diff(self):
        self.change()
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
            self.assertEqual(panel_state._git(self.root, 2.0, 60.0), ("-", None, None, None, ()))
        popen.assert_called_once()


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
        read.assert_called_once_with("docs/panel.md")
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
        read.assert_called_once_with(CHANGES[0].path)
        self.assertEqual(drawn[-2][38].name, panel.BACK)
        self.assertTrue(drawn[-1][3].selected)

    def test_a_diff_read_failure_stays_on_the_list(self):
        read = Mock(side_effect=CaptainError("Git is unavailable for this checkout."))
        recorder = Recorder(self.snapshot, keys=[curses.KEY_UP, 10, ord("j"), 10], read_diff=read)
        with patch.object(panel, "_message") as message:
            frames = recorder.run()
        message.assert_called_once()
        self.assertTrue(frames[-1][3].selected)
