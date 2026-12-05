"""An opened file diff draws like the v11 mock: gutter, tints, word emphasis, syntax, wrapping."""

import curses
import unittest
from unittest.mock import Mock, patch

from captain_barbossa.workspace import panel, panel_diff
from captain_barbossa.workspace.panel_changes import FileChange

PANEL_DIFF = """\
diff --git a/src/captain_barbossa/workspace/panel.py b/src/captain_barbossa/workspace/panel.py
index 1111111..2222222 100644
--- a/src/captain_barbossa/workspace/panel.py
+++ b/src/captain_barbossa/workspace/panel.py
@@ -41,3 +41,4 @@ import curses
 from .panel_state import Snapshot
+from .panel_changes import FileChange
 
@@ -96,3 +97,3 @@ def render_header(snap, width):
     title = clip(snap.project, width)
-    delta = f"+{snap.added} -{snap.removed}"
+    delta = f"{marker} +{snap.added} -{snap.removed}"
\\ No newline at end of file
"""


def tones(row):
    return {text: tone for text, tone in row.spans}


class DiffLayoutTests(unittest.TestCase):
    def setUp(self):
        self.lines = panel_diff.parse(PANEL_DIFF)
        self.rows = panel_diff.rows(self.lines, "src/captain_barbossa/workspace/panel.py", 38)

    def test_headers_are_dropped_and_lines_are_numbered(self):
        self.assertEqual(
            [(line.kind, line.number) for line in self.lines],
            [
                ("@", None),
                (" ", 41),
                ("+", 42),
                (" ", 43),
                ("@", None),
                (" ", 97),
                ("-", 97),
                ("+", 98),
                ("!", None),
            ],
        )
        self.assertEqual(self.lines[4].body, "-96,3 +97,3 def render_header")
        self.assertEqual(self.lines[-1].body, "No newline at end of file")

    def test_long_lines_get_a_visible_cut_note(self):
        lines = panel_diff.parse("@@ -1 +1 @@\n+" + "x" * 2001 + "\n+" + "y" * 1999 + "\n")
        self.assertEqual(
            [(line.kind, line.body[-1]) for line in lines[1:]], [("+", "…"), ("!", "s"), ("+", "y")]
        )
        self.assertEqual(lines[2].body, "line cut at 2000 characters")
        self.assertEqual(len(lines[1].body), 2000)
        exact = panel_diff.parse("@@ -1 +1 @@\n+" + "x" * 2000 + "\n")
        self.assertEqual(len(exact), 2)

    def test_only_lf_splits_git_diff_lines(self):
        lines = panel_diff.parse("@@ -1,2 +1,2 @@\n-old\v+still old\n+new\r\n next\u2028line\n")
        self.assertEqual(
            [(line.kind, line.number, line.body) for line in lines[1:]],
            [("-", 1, "old?+still old"), ("+", 1, "new?"), (" ", 2, "next?line")],
        )

    def test_gutter_hunk_rows_and_wrapping_match_the_mock(self):
        texts = ["".join(text for text, _ in row.spans) for row in self.rows]
        self.assertEqual(
            texts[:6],
            [
                " ⋯   -41,3 +41,4 import curses",
                "41   from .panel_state import Snapshot",
                "42 + from .panel_changes import ",
                "     FileChange",
                "43   ",
                " ⋯   -96,3 +97,3 def render_header",
            ],
        )
        self.assertEqual([row.kind for row in self.rows[:6]], ["@", " ", "+", "+", " ", "@"])
        self.assertTrue(all(sum(map(len, (t for t, _ in row.spans))) <= 38 for row in self.rows))

    def test_changed_words_are_emphasized_only_inside_paired_lines(self):
        removed, added = (row for row in self.rows if row.kind in "+-" and "delta" in str(row))
        self.assertNotIn("word", tones(removed).values())
        words = "".join(text for text, tone in added.spans if tone == "word")
        self.assertEqual(words, "{marker}")
        self.assertEqual(tones(added)["    delta = "], "code")
        self.assertEqual(tones(added)["98 + "], "gutter")

    def test_python_syntax_tones_and_plain_text_elsewhere(self):
        line = panel_diff.parse('@@ -1 +1 @@\n x = len("a") + 1  # note\n')
        python = tones(panel_diff.rows(line, "a.py", 60)[1])
        self.assertEqual(python["len"], "call")
        self.assertEqual(python['"a"'], "string")
        self.assertEqual(python["1"], "number")
        self.assertEqual(python["# note"], "comment")
        markdown = panel_diff.rows(line, "a.md", 60)[1]
        self.assertEqual({tone for _, tone in markdown.spans[1:]}, {"code"})
        imports = tones(self.rows[1])
        self.assertEqual((imports["from"], imports["import"]), ("keyword", "keyword"))

    def test_large_change_runs_skip_word_emphasis(self):
        count = panel_diff.MAX_RUN + 1
        text = "@@ -1 +1 @@\n" + "-same old\n" * count + "+same new\n" * count
        lines = panel_diff.parse(text)
        self.assertFalse(any(line.words for line in lines))
        lines = panel_diff.parse("@@ -1 +1 @@\n-same old\n+same new\n")
        self.assertEqual([line.words for line in lines[1:]], [((5, 8),), ((5, 8),)])

    def test_word_budget_is_shared_across_hunks(self):
        text = "@@ -1 +1 @@\n-same old\n+same new\n" * 3
        with patch.object(panel_diff, "WORD_BUDGET", 18):
            lines = panel_diff.parse(text)
        self.assertEqual(
            [bool(line.words) for line in lines if line.kind in "+-"], [True] * 4 + [False] * 2
        )

    def test_word_budget_skips_a_single_expensive_pair(self):
        dense = "word " + "=" * 600
        with patch.object(panel_diff, "_words") as compare:
            lines = panel_diff.parse(f"@@ -1 +1 @@\n-{dense}old\n+{dense}new\n")
        compare.assert_not_called()
        self.assertFalse(any(line.words for line in lines))

    def test_notes_for_truncated_binary_and_empty_diffs(self):
        cut = panel_diff.parse("@@ -1 +1 @@\n-a\n", truncated=True)
        self.assertEqual((cut[-1].kind, cut[-1].body), ("!", "diff truncated"))
        binary = panel_diff.parse("diff --git a/x b/x\nBinary files a/x and b/x differ\n")
        self.assertEqual([line.body for line in binary], ["binary file"])
        self.assertEqual([line.body for line in panel_diff.parse("")], ["no text changes"])
        self.assertEqual(panel_diff.rows(binary, "x", 30)[0].kind, "@")

    def test_tabs_controls_and_wide_characters_keep_exact_cells(self):
        lines = panel_diff.parse("@@ -1 +1 @@\n+\tx\x1b" + "界" * 30 + "\n")
        self.assertTrue(lines[1].body.startswith("    x?"))
        view = panel.DiffView(FileChange("M", "a.txt", 1, 0), lines)
        for row in panel.render_diff(view, 32, 20):
            cells = sum(2 if "界" == char else 1 for char in row.text)
            self.assertEqual(cells, 32, row.text)


class DiffViewTests(unittest.TestCase):
    def setUp(self):
        change = FileChange("M", "src/captain_barbossa/workspace/panel.py", 34, 8)
        body = "".join(f"+line {n}\n" for n in range(60))
        self.view = panel.DiffView(change, panel_diff.parse("@@ -0,0 +1,60 @@\n" + body))

    def test_header_page_and_footer(self):
        rows = panel.render_diff(self.view, 40, 30)
        self.assertEqual(len(rows), 30)
        self.assertTrue(all(len(row.text) == 40 for row in rows))
        self.assertEqual(rows[1].text, f"  M panel.py{'+34 −8':>26}  ")
        self.assertEqual(rows[2].text.strip(), "src/captain_barbossa/workspace/")
        self.assertEqual(rows[3].text.strip(), "─" * 36)
        self.assertEqual(rows[4].bg, "hunk")
        self.assertEqual(rows[5].text, "  1 + line 0".ljust(40))
        self.assertEqual(rows[5].bg, "add")
        self.assertEqual(rows[-2].text, f"  Esc  back to files{'1–23/61':>18}  ")
        self.assertEqual(rows[-2].name, panel.BACK)
        narrow = panel.render_diff(self.view, 32, 30)
        self.assertEqual(narrow[2].text.strip(), "…captain_barbossa/workspace/")

    def test_scroll_keys_clamp_to_the_diff(self):
        rows = panel.render_diff(self.view, 40, 30)
        for key, offset in (
            (ord("j"), 1),
            (curses.KEY_NPAGE, 22),
            (ord("G"), 38),
            (ord("k"), 37),
            (ord("b"), 16),
            (ord("g"), 0),
            (curses.KEY_UP, 0),
        ):
            self.assertFalse(panel._diff_key(self.view, key, 21, rows))
            rows = panel.render_diff(self.view, 40, 30)
            self.assertEqual(self.view.offset, offset, chr(key) if key < 256 else key)
        self.assertEqual(rows[-2].text.split()[-1], "1–23/61")
        self.assertTrue(panel._diff_key(self.view, 27, 21, rows))
        self.assertTrue(panel._diff_key(self.view, ord("q"), 21, rows))

    def test_relayout_only_when_width_changes(self):
        panel.render_diff(self.view, 40, 30)
        cached = self.view.rows
        panel.render_diff(self.view, 40, 12)
        self.assertIs(self.view.rows, cached)
        panel.render_diff(self.view, 48, 30)
        self.assertIsNot(self.view.rows, cached)


class DiffColorTests(unittest.TestCase):
    def setUp(self):
        self.pairs = {}

        def init_pair(number, fg, bg):
            self.pairs[number] = fg, bg

        self.patches = (
            patch.object(panel.curses, "has_colors", return_value=True),
            patch.object(panel.curses, "use_default_colors"),
            patch.object(panel.curses, "init_pair", side_effect=init_pair),
            patch.object(panel.curses, "color_pair", side_effect=lambda n: n << 8),
        )

    def colors(self, count):
        with self.patches[0], self.patches[1], self.patches[2], self.patches[3]:
            with patch.object(panel.curses, "COLORS", count, create=True):
                return panel._colors()

    def pair(self, attr):
        return self.pairs[(attr & ~(curses.A_BOLD | curses.A_REVERSE)) >> 8]

    def test_256_colors_use_the_mock_palette(self):
        colors = self.colors(256)
        self.assertEqual(self.pair(colors["code", "default"]), (252, -1))
        self.assertEqual(self.pair(colors["gutter", "default"]), (244, -1))
        self.assertEqual(self.pair(colors["code", "add"]), (252, 22))
        self.assertEqual(self.pair(colors["gutter", "add"]), (144, 22))
        self.assertEqual(self.pair(colors["gutter", "del"]), (174, 52))
        self.assertEqual(self.pair(colors["keyword", "del"]), (183, 52))
        self.assertEqual(self.pair(colors["word", "add"]), (231, 28))
        self.assertEqual(self.pair(colors["word", "del"]), (231, 88))
        self.assertTrue(colors["word", "add"] & curses.A_BOLD)
        self.assertEqual(self.pair(colors["hunk", "hunk"]), (246, 235))
        self.assertEqual(len(self.pairs), len(set(self.pairs)))

    def test_fewer_colors_drop_tints_and_reverse_changed_words(self):
        colors = self.colors(8)
        self.assertEqual(self.pair(colors["code", "add"]), (curses.COLOR_GREEN, -1))
        self.assertEqual(self.pair(colors["string", "del"]), (curses.COLOR_RED, -1))
        self.assertTrue(colors["word", "add"] & curses.A_REVERSE)
        self.assertNotIn(("code", "default"), colors)

    def test_too_few_pairs_keeps_list_colors_and_plain_diff(self):
        with patch.object(panel, "_diff_colors", side_effect=panel.curses.error):
            colors = self.colors(256)
        self.assertIn(("primary", "default"), colors)
        screen = Mock()
        row = panel.Row((panel.Span("x", "word"), panel.Span("y", "code")), bg="add")
        panel._draw(screen, [row], {})
        self.assertEqual(
            [call.args[3] for call in screen.addstr.call_args_list],
            [curses.A_REVERSE | curses.A_BOLD, 0],
        )
