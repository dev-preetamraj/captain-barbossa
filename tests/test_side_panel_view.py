import curses
import unicodedata
import unittest
from dataclasses import replace
from unittest.mock import Mock, patch

from captain_barbossa.workspace import dashboard, panel, panel_binding
from captain_barbossa.workspace.panel_state import CrewRow, Snapshot

NORMAL_40 = [
    " " * 40,
    "  captain-barbossa                main  ",
    "  +82 −17                          24m  ",
    " " * 40,
    "  Crew                               3  ",
    "  › Will                       ? asked  ",
    "    panel width                     2m  ",
    "    Jack                       working  ",
    "    viewer tabs                     8m  ",
    "    Gibbs                         idle  ",
    "    panel copy                      4m  ",
    " " * 40,
    "  Background                         2  ",
    "    Anamaria                   running  ",
    "    launch docs                     4m  ",
    "    Cotton                        done  ",
    "    pane survey                     9m  ",
    " " * 40,
    "  ────────────────────────────────────  ",
    "  codex / gpt-6-astra".ljust(40),
    "  Will                           $0.18  ",
    " " * 40,
    "  Session            $1.08 · 42.6k tok  ",
    "  ↑↓ select · ↵ open                    ",
    " " * 40,
]


class SidePanelViewTests(unittest.TestCase):
    def setUp(self):
        self.normal = Snapshot(
            "captain-barbossa",
            "main",
            82,
            17,
            1440,
            (
                CrewRow("Will", "asked", "panel width", 120, "codex", "gpt-6-astra", 0.18),
                CrewRow("Jack", "working", "viewer tabs", 480, "pi", "gpt-6.2-sol", 0.42),
                CrewRow("Gibbs", "idle", "panel copy", 240, "claude", "claude-opus-5-5", 0.16),
            ),
            (
                CrewRow("Anamaria", "running", "launch docs", 240, "pi", "gpt-6.2-sol", 0.03),
                CrewRow("Cotton", "done", "pane survey", 540, "codex", "gpt-6-astra", 0.01),
            ),
            1.08,
            42600,
        )
        self.busy = replace(
            self.normal,
            crew=(
                CrewRow("Elizabeth", "grant", "test grant", 60, "codex", "gpt-6-astra", 0.23),
                *self.normal.crew,
                CrewRow("Tia", "done", "status copy", 120, "pi", "gpt-6.2-sol", 0.09),
            ),
        )
        self.empty = replace(self.normal, crew=(), background=())

    def test_matches_exact_normal_40_column_brief(self):
        self.assertEqual([row.text for row in panel.render(self.normal, 40, None)], NORMAL_40)

    def test_every_row_has_exact_width_in_all_sample_states(self):
        for snapshot, count, first in (
            (self.normal, 25, "Will"),
            (self.busy, 29, "Elizabeth"),
            (self.empty, 11, None),
        ):
            for cols in (32, 40, 48):
                with self.subTest(count=count, cols=cols):
                    rows = panel.render(snapshot, cols, None)
                    self.assertEqual(len(rows), count)
                    self.assertTrue(all(len(row.text) == cols for row in rows))
                    self.assertTrue(all(row.text.startswith("  ") for row in rows))
                    self.assertTrue(all(row.text.endswith("  ") for row in rows))
                    self.assertEqual(
                        [row.name for row in rows if row.selected], [first, first] if first else []
                    )

    def test_truncated_task_leaves_space_before_age(self):
        entry = replace(
            self.normal.crew[0], text="Branch feat/side-panel. Build the panel.", age_s=960
        )
        snapshot = replace(self.normal, crew=(entry,))
        _, task = [row for row in panel.render(snapshot, 40, None) if row.name == "Will"]
        self.assertEqual(task.text, "    Branch feat/side-panel. Buil…  16m  ")

    def test_unknown_session_and_crew_ages_are_blank(self):
        entry = replace(self.normal.crew[0], age_s=None)
        snapshot = replace(self.normal, age_s=None, crew=(entry,))
        rows = panel.render(snapshot, 40, None)
        self.assertEqual(rows[2].text, "  +82 −17".ljust(40))
        _, task = [row for row in rows if row.name == "Will"]
        self.assertEqual(task.text, "    panel width".ljust(40))

    def test_truncates_task_before_age_and_counts_wide_characters(self):
        entry = replace(self.normal.crew[0], text="\x1b\n界" * 30, age_s=24 * 60)
        snapshot = replace(self.normal, crew=(entry,))
        _, task = [row for row in panel.render(snapshot, 32, None) if row.name == "Will"]
        self.assertRegex(task.text, r"… {2,}24m  $")
        self.assertNotIn("\x1b", task.text)
        self.assertNotIn("\n", task.text)
        self.assertEqual(
            sum(2 if unicodedata.east_asian_width(c) == "W" else 1 for c in task.text), 32
        )

    def test_panel_and_dashboard_share_numeric_rounding(self):
        for tokens, cost in ((999_999, 0.004), (9_999, 1.005), (130_000, 12.344), (7, None)):
            with self.subTest(tokens=tokens, cost=cost):
                snapshot = replace(self.normal, tokens=tokens, cost_usd=cost)
                session = panel.render(snapshot, 60, None)[-3].text
                _, _, _, _, dash_tokens, dash_cost, _ = dashboard._cells(
                    ("TOTAL", "-", "-", None, tokens, cost, None, ("", "", "")), frozenset()
                )
                self.assertTrue(session.rstrip().endswith(f"{dash_cost} \u00b7 {dash_tokens} tok"))

    def test_panel_missing_values_render_hyphens(self):
        entry = replace(self.normal.crew[0], provider="", model=None, cost_usd=None)
        snapshot = replace(
            self.normal,
            branch="",
            age_s=None,
            added=None,
            removed=None,
            crew=(entry,),
            tokens=None,
            cost_usd=None,
        )
        rows = [row.text for row in panel.render(snapshot, 40, None)]
        self.assertEqual(rows[2], "  -".ljust(40))
        self.assertIn("  - / -".ljust(40), rows)
        self.assertIn("  Session                   $? \u00b7 - tok  ", rows)
        self.assertFalse(any("\u2014" in row for row in rows))

    def test_selection_keeps_detail_and_entry_positions_fixed(self):
        will = panel.render(self.busy, 40, "Will")
        ana = panel.render(self.busy, 40, "Anamaria")
        self.assertEqual([row.name for row in will], [row.name for row in ana])
        self.assertEqual([row.name for row in ana if row.selected], ["Anamaria", "Anamaria"])
        self.assertEqual(ana[23].text.strip(), "pi / gpt-6.2-sol")
        self.assertEqual(ana[24].text, "  Anamaria                       $0.03  ")
        self.assertEqual(will[23].text.strip(), "codex / gpt-6-astra")
        self.assertEqual(will[24].text, "  Will                           $0.18  ")
        for name, status, tone in (
            ("Elizabeth", "! grant", "red"),
            ("Will", "? asked", "amber"),
            ("Jack", "working", "green"),
            ("Gibbs", "idle", "tertiary"),
            ("Anamaria", "running", "secondary"),
            ("Cotton", "done", "tertiary"),
        ):
            row = next(row for row in ana if row.name == name)
            self.assertEqual(row.spans[-2], panel.Span(status, tone))

    def test_unknown_crew_cost_omits_cost_but_zero_is_shown(self):
        for cost, suffix in ((None, ""), (0, "$0.00")):
            with self.subTest(cost=cost):
                entry = replace(self.normal.crew[0], cost_usd=cost)
                snapshot = replace(self.normal, crew=(entry,))
                rows = panel.render(snapshot, 40, None)
                self.assertEqual(rows[-5].text, f"  Will{suffix:>32}  ")

    def test_empty_keeps_session_totals_but_hides_empty_sections_and_hint(self):
        rows = panel.render(self.empty, 32, None)
        self.assertEqual(
            [row.text.strip() for row in rows],
            [
                "",
                "captain-barbossa        main",
                "+82 −17                  24m",
                "",
                "Crew                       0",
                "No crew yet.",
                "Recruit from captain pane.",
                "",
                "─" * 28,
                "Session    $1.08 · 42.6k tok",
                "",
            ],
        )
        self.assertFalse(any(row.selected for row in rows))

    def test_color_pairs_use_terminal_default_background_except_for_selection(self):
        with (
            patch.object(panel.curses, "has_colors", return_value=True),
            patch.object(panel.curses, "COLORS", 256, create=True),
            patch.object(panel.curses, "use_default_colors") as use_default,
            patch.object(panel.curses, "init_pair") as init_pair,
            patch.object(panel.curses, "color_pair", side_effect=int),
        ):
            colors = panel._colors()
        use_default.assert_called_once_with()
        backgrounds = {call.args[0]: call.args[2] for call in init_pair.call_args_list}
        self.assertEqual({style for _, style in colors}, {"default", "selection"})
        for (_, style), pair in colors.items():
            self.assertEqual(backgrounds[pair], -1 if style == "default" else 236)

    def test_selection_colors_both_rows_including_padding(self):
        rows = [row for row in panel.render(self.normal, 40, None) if row.selected]
        screen = Mock()
        colors = {
            ("primary", "default"): 1,
            ("primary", "selection"): 2,
            ("amber", "selection"): 3,
            ("tertiary", "selection"): 4,
            ("secondary", "selection"): 5,
        }
        panel._draw(screen, rows, colors)
        drawn = [call.args for call in screen.addstr.call_args_list]
        for y in (0, 1):
            self.assertIn((y, 0, "  ", 2), drawn)
            self.assertIn((y, 38, "  ", 2), drawn)
            self.assertEqual(sum(len(text) for row, _, text, _ in drawn if row == y), 40)
        self.assertIn((0, 2, "› Will", 2), drawn)
        self.assertIn((0, 31, "? asked", 3), drawn)
        self.assertIn((1, 2, "  panel width", 5), drawn)
        self.assertIn((1, 36, "2m", 4), drawn)
        self.assertTrue(all(attr in (2, 3, 4, 5) for _, _, _, attr in drawn))

    def test_panel_uses_short_escape_delay_before_handling_input(self):
        with (
            patch.object(panel.curses, "set_escdelay") as set_delay,
            patch.object(panel_binding, "install", return_value=False),
            patch.object(panel, "_run") as run,
        ):
            run.side_effect = lambda *args: set_delay.assert_called_once_with(25)
            panel._start(Mock(), Mock(), 1.0, 0.5, 60.0)
        run.assert_called_once()

    def test_keys_mouse_and_resize_keep_selection_by_name(self):
        screen = Mock()
        screen.getmaxyx.side_effect = [(30, 40)] * 3 + [(30, 32)] * 6
        screen.getch.side_effect = [
            ord("j"),
            10,
            curses.KEY_RESIZE,
            curses.KEY_MOUSE,
            curses.KEY_MOUSE,
            curses.KEY_MOUSE,
            curses.KEY_UP,
            10,
            KeyboardInterrupt,
        ]
        load = Mock(return_value=self.normal)
        open_viewer = Mock()
        click = (0, 2, 14, 0, curses.BUTTON1_CLICKED)  # Anamaria's task line.
        double_click = (0, 2, 13, 0, curses.BUTTON1_DOUBLE_CLICKED)
        with (
            patch.object(panel.curses, "curs_set"),
            patch.object(panel.curses, "mousemask"),
            patch.object(panel.curses, "getmouse", side_effect=[click, click, double_click]),
            patch.object(panel, "_colors", return_value={}),
            patch.object(
                panel.time,
                "monotonic",
                side_effect=[10, 10.1, 10.2, 10.3, 10.4, 10.5, 11.1, 11.2, 11.3],
            ),
        ):
            with self.assertRaises(KeyboardInterrupt):
                panel._run(screen, load, open_viewer)
        self.assertEqual(
            [call.args for call in open_viewer.call_args_list],
            [("Jack",), ("Anamaria",), ("Gibbs",)],
        )
        self.assertEqual(load.call_count, 4)  # Return refreshes data without changing selection.
        screen.bkgd.assert_not_called()
