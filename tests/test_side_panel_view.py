import curses
import unicodedata
import unittest
from dataclasses import replace
from threading import Event
from unittest.mock import Mock, call, patch

from captain_barbossa.workspace import dashboard, panel, panel_binding, panel_input
from captain_barbossa.workspace.panel_changes import FileChange
from captain_barbossa.workspace.panel_state import CrewRow, Snapshot

NORMAL_40 = [
    "  Tracked vs HEAD · staged + unstaged   ",
    "  captain-barbossa                main  ",
    f"  {'▸ +82 −17 · 5 files':<33}24m  ",
    "  1 waiting on you".ljust(40),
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
    "  ────────────────────────────────────  ",
    "  Will                           $0.18  ",
    f"  {'gpt-6-astra':<22}58.0k/200k 29%  ",
    "  Session            $1.08 · 42.6k tok  ",
    "  ↑↓ select · ↵ open                    ",
]


class SidePanelViewTests(unittest.TestCase):
    def setUp(self):
        self.normal = Snapshot(
            "captain-barbossa",
            "main",
            82,
            17,
            5,
            1440,
            (
                CrewRow("Will", "asked", "panel width", 120, "gpt-6-astra", 0.18, 58000, 200000),
                CrewRow("Jack", "working", "viewer tabs", 480, "gpt-6.2-sol", 0.42),
                CrewRow("Gibbs", "idle", "panel copy", 240, "claude-opus-5-5", 0.16),
            ),
            (
                CrewRow("Anamaria", "running", "launch docs", 240, "gpt-6.2-sol", 0.03),
                CrewRow("Cotton", "done", "pane survey", 540, "gpt-6-astra", 0.01),
            ),
            1.08,
            42600,
        )
        self.busy = replace(
            self.normal,
            crew=(
                CrewRow("Elizabeth", "grant", "test grant", 60, "gpt-6-astra", 0.23),
                *self.normal.crew,
                CrewRow("Tia", "done", "status copy", 120, "gpt-6.2-sol", 0.09),
            ),
        )
        self.empty = replace(self.normal, crew=(), background=())

    def test_filter_matches_names_tasks_and_paths_and_quick_states(self):
        snapshot = replace(self.normal, changes=(FileChange("M", "src/Panel.py", 1, 0),))
        self.assertEqual([r.name for r in panel._filtered(snapshot, "JACK", None).crew], ["Jack"])
        self.assertEqual([r.name for r in panel._filtered(snapshot, "WIDTH", None).crew], ["Will"])
        self.assertEqual(len(panel._filtered(snapshot, "panel", None).changes), 1)
        self.assertEqual(panel._filtered(snapshot, "absent", None).changes, ())
        self.assertEqual(
            [r.name for r in panel._filtered(snapshot, "", "attention").crew], ["Will"]
        )
        filtered = panel._filtered(snapshot, "absent", None)
        text = "\n".join(row.text for row in panel.render(filtered, 60, None, opened=True))
        self.assertIn("No matching files.", text)
        self.assertIn("No matching crew.", text)
        self.assertEqual(filtered.files, snapshot.files)
        active = panel._filtered(snapshot, "", "active")
        self.assertEqual([r.name for r in (*active.crew, *active.background)], ["Jack", "Anamaria"])

    def test_help_and_dispatch_use_the_same_per_view_table(self):
        for diff, table in ((False, panel._LIST_KEYS), (True, panel._DIFF_KEYS)):
            for action, (keys, label, description) in table.items():
                self.assertIn(f"{label}: {description}", panel._help(diff))
                for key in keys:
                    self.assertEqual(panel._action(key, diff), action)
        self.assertIsNone(panel._action(ord("r")))
        self.assertIsNone(panel._action(ord("/"), True))

    def test_poller_does_not_wait_for_blocked_snapshot_reader(self):
        entered, release = Event(), Event()

        def load():
            entered.set()
            release.wait(5)
            return self.normal

        poller = panel._Poller(load, self.empty)
        try:
            self.assertIs(poller(), self.empty)
            self.assertTrue(entered.wait(1))
            worker = poller.worker
            self.assertIs(poller(), self.empty)
            self.assertIs(poller.worker, worker)
        finally:
            release.set()
            poller.worker.join(1)
        self.assertIs(poller(), self.normal)
        poller.worker.join(1)

    def test_git_error_is_visible_instead_of_dashes(self):
        snapshot = replace(
            self.normal, added=None, removed=None, files=None, git_error="Git timed out"
        )
        self.assertIn("Git timed out", panel.render(snapshot, 40, None)[2].text)

    def test_no_git_repository_hides_changes_and_preserves_project(self):
        snapshot = replace(
            self.normal,
            project="exp-tracker",
            branch="-",
            added=None,
            removed=None,
            files=None,
            changes=(),
            git_error="No Git repository",
        )
        rows = panel.render(snapshot, 40, None, opened=True)
        self.assertEqual(rows[0].text.strip(), "exp-tracker")
        self.assertEqual(rows[1].text.strip(), "No Git repository")
        self.assertNotIn(panel.CHANGES, [row.name for row in rows])
        self.assertNotIn(panel.CHANGES, panel._order(snapshot, True))
        text = "\n".join(row.text for row in rows[:3])
        self.assertNotIn("Tracked", text)
        self.assertNotIn("files", text)
        self.assertNotIn("+", text)
        self.assertNotIn("Errno", text)

    def test_unknown_branch_and_snapshot_failure_have_human_labels(self):
        snapshot = replace(self.normal, branch="-", added=None, removed=None, files=None)
        self.assertIn("Branch unavailable", panel.render(snapshot, 40, None)[1].text)
        poller = panel._Poller(Mock(side_effect=OSError("secret raw exception")), snapshot)
        poller._read()
        failed = poller.results.get_nowait()
        text = "\n".join(row.text for row in panel.render(failed, 40, None)[:3])
        self.assertIn("Snapshot unavailable", text)
        self.assertNotIn("secret", text)

    def test_list_paging_home_end_and_filter_input(self):
        screen = Mock()
        screen.getmaxyx.return_value = (30, 60)
        screen.getch.side_effect = [
            curses.KEY_END,
            10,
            curses.KEY_HOME,
            curses.KEY_NPAGE,
            10,
            curses.KEY_PPAGE,
            ord("/"),
            *map(ord, "jack"),
            10,
            10,
            KeyboardInterrupt,
        ]
        viewer = Mock()
        with (
            patch.object(panel.curses, "curs_set"),
            patch.object(panel.curses, "mousemask"),
            patch.object(panel, "_colors", return_value={}),
        ):
            with self.assertRaises(KeyboardInterrupt):
                panel._run(screen, lambda: self.normal, viewer)
        self.assertEqual(viewer.call_args_list, [call("Cotton"), call("Cotton"), call("Jack")])

    def test_open_diff_refreshes_and_displays_read_time(self):
        change = FileChange("M", "panel.py", 1, 0)
        snapshot = replace(self.empty, changes=(change,), files=1)
        screen = Mock()
        screen.getmaxyx.return_value = (30, 60)
        screen.getch.side_effect = [
            curses.KEY_HOME,
            10,
            ord("j"),
            10,
            ord("r"),
            -1,
            KeyboardInterrupt,
        ]
        read_diff = Mock(
            side_effect=[("@@ -0,0 +1 @@\n+old\n", False), ("@@ -0,0 +1 @@\n+new\n", False)]
        )
        with (
            patch.object(panel.curses, "curs_set"),
            patch.object(panel.curses, "mousemask"),
            patch.object(panel, "_colors", return_value={}),
            patch.object(panel, "_draw") as draw,
        ):
            with self.assertRaises(KeyboardInterrupt):
                panel._run(screen, lambda: snapshot, Mock(), read_diff=read_diff)
        self.assertEqual(read_diff.call_args_list, [call("panel.py"), call("panel.py")])
        text = "\n".join(row.text for row in draw.call_args.args[1])
        self.assertIn("new", text)
        self.assertIn("Read ", text)

    def test_matches_exact_normal_40_column_brief(self):
        self.assertEqual([row.text for row in panel.render(self.normal, 40, None)], NORMAL_40)

    def test_every_row_has_exact_width_in_all_sample_states(self):
        for snapshot, count, first in (
            (self.normal, 23, "Will"),
            (self.busy, 27, "Elizabeth"),
            (self.empty, 9, None),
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
        self.assertEqual(rows[2].text, "  ▸ +82 −17 · 5 files".ljust(40))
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
                session = panel.render(snapshot, 60, None)[-2].text
                _, _, _, _, dash_tokens, dash_cost, _ = dashboard._cells(
                    ("TOTAL", "-", "-", None, tokens, cost, None, ("", "", "")), frozenset()
                )
                self.assertTrue(session.rstrip().endswith(f"{dash_cost} \u00b7 {dash_tokens} tok"))

    def test_panel_missing_values_render_hyphens(self):
        entry = replace(self.normal.crew[0], model=None, cost_usd=None, context=None)
        snapshot = replace(
            self.normal,
            branch="",
            age_s=None,
            added=None,
            removed=None,
            files=None,
            crew=(entry,),
            tokens=None,
            cost_usd=None,
        )
        rows = [row.text for row in panel.render(snapshot, 40, None)]
        self.assertEqual(rows[2], "  Git unavailable".ljust(40))
        self.assertEqual(rows[-3], "  -".ljust(40))
        self.assertIn("  Session                   $? \u00b7 - tok  ", rows)
        self.assertFalse(any("\u2014" in row for row in rows))

    def test_selection_keeps_detail_and_entry_positions_fixed(self):
        will = panel.render(self.busy, 40, "Will")
        ana = panel.render(self.busy, 40, "Anamaria")
        self.assertEqual([row.name for row in will], [row.name for row in ana])
        self.assertEqual([row.name for row in ana if row.selected], ["Anamaria", "Anamaria"])
        self.assertIn(panel.Span("2 waiting on you", "amber"), ana[3].spans)
        self.assertEqual(ana[-4].text, "  Anamaria                       $0.03  ")
        self.assertEqual(ana[-3].text.strip(), "gpt-6.2-sol")
        self.assertEqual(will[-4].text, "  Will                           $0.18  ")
        self.assertIn(panel.Span("58.0k/200k 29%", "secondary"), will[-3].spans)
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

    def test_context_thresholds_and_model_clipping(self):
        for used, limit, text, tone in (
            (0, 200000, "0/200k 0%", "secondary"),
            (158000, 200000, "158k/200k 79%", "secondary"),
            (160000, 200000, "160k/200k 80%", "amber"),
            (171000, 200000, "171k/200k 86%", "amber"),
            (188000, 200000, "188k/200k 94%", "amber"),
            (190000, 200000, "190k/200k 95%", "red"),
            (171000, None, "", "primary"),
            (None, 200000, "", "primary"),
        ):
            with self.subTest(used=used, limit=limit):
                entry = replace(
                    self.normal.crew[0], model="openai/" + "m" * 40, context=used, limit=limit
                )
                snapshot = replace(self.normal, crew=(entry,))
                row = panel.render(snapshot, 32, None)[-3]
                self.assertEqual(row.spans[-2], panel.Span(text, tone))
                self.assertRegex(row.text, r"^  m+… +" + text + "  $" if text else r"^  m+…  $")
                self.assertEqual(len(row.text), 32)

    def test_recorded_end_states_have_distinct_labels(self):
        for state, tone in (("failed", "red"), ("cancelled", "tertiary"), ("lost", "red")):
            with self.subTest(state=state):
                entry = replace(self.normal.background[0], state=state)
                rows = panel.render(replace(self.empty, background=(entry,)), 40, None)
                status = next(row for row in rows if row.name == entry.name)
                self.assertIn(panel.Span(state, tone), status.spans)
                self.assertFalse(any("waiting on you" in row.text for row in rows))

    def test_unknown_crew_cost_omits_cost_but_zero_is_shown(self):
        for cost, suffix in ((None, ""), (0, "$0.00")):
            with self.subTest(cost=cost):
                entry = replace(self.normal.crew[0], cost_usd=cost)
                snapshot = replace(self.normal, crew=(entry,))
                rows = panel.render(snapshot, 40, None)
                self.assertEqual(rows[-4].text, f"  Will{suffix:>32}  ")

    def test_empty_keeps_session_totals_but_hides_empty_sections_and_hint(self):
        rows = panel.render(self.empty, 32, None)
        self.assertEqual(
            [row.text.strip() for row in rows],
            [
                "Tracked vs HEAD · staged + …",
                "captain-barbossa        main",
                f"{'▸ +82 −17 · 5 files':<25}24m",
                "",
                "Crew                       0",
                "No crew yet.",
                "Recruit from captain pane.",
                "─" * 28,
                "Session    $1.08 · 42.6k tok",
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
        text = {key: pair for key, pair in colors.items() if key[0] in panel._TEXT_TONES}
        self.assertEqual({style for _, style in text}, {"default", "selection"})
        for (_, style), pair in text.items():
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
            patch.object(panel_binding, "install", return_value=True) as install,
            patch.object(panel_input, "WHEEL_DOWN", 0),
            patch.object(panel_input, "_mouse_mode") as mouse_mode,
            patch.object(panel, "_run") as run,
        ):
            run.side_effect = lambda *args, **kwargs: set_delay.assert_called_once_with(25)
            panel._start(Mock(), Mock(), 1.0, 0.5, 60.0)
        run.assert_called_once()
        install.assert_called_once()
        self.assertEqual(mouse_mode.call_args_list, [call(True), call(False)])

    def test_message_restores_the_panel_input_timeout(self):
        screen = Mock()
        screen.getmaxyx.return_value = (5, 25)
        screen.getch.return_value = 27
        self.assertFalse(panel._message(screen, "note", interval=0.25))
        self.assertEqual(screen.timeout.call_args_list, [call(-1), call(250)])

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
        click = (0, 2, 15, 0, curses.BUTTON1_CLICKED)  # Anamaria's task line.
        double_click = (0, 2, 14, 0, curses.BUTTON1_DOUBLE_CLICKED)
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

    def test_wheel_navigates_file_window_and_scrolls_open_diff(self):
        changes = tuple(FileChange("M", f"file-{n}.py", 60, 0) for n in range(5))
        snapshot = replace(self.normal, changes=changes)
        screen = Mock()
        screen.getmaxyx.return_value = (25, 40)
        down = list(map(ord, "\x1b[<65;2;27M"))  # Over the diff's back row, not a click.
        up = list(map(ord, "\x1b[<64;2;27M"))
        screen.getch.side_effect = [
            curses.KEY_UP,
            10,
            *down * 4,
            *up,
            10,
            *down,
            *up,
            27,
            -1,
            KeyboardInterrupt,
        ]
        read_diff = Mock(return_value=("@@ -0,0 +1,60 @@\n" + "+line\n" * 60, False))
        with (
            patch.object(curses, "curs_set"),
            patch.object(panel, "_colors", return_value={}),
            patch.object(panel, "_draw") as draw,
            self.assertRaises(KeyboardInterrupt),
        ):
            panel._run(
                screen,
                lambda: snapshot,
                Mock(),
                read_diff=read_diff,
                mouse=panel_input.Mouse(legacy=True),
            )
        read_diff.assert_called_once_with("file-2.py")
        frames = [args[1] for args, _ in draw.call_args_list]
        self.assertTrue(any("3–4 of 5 files" in row.text for row in frames[6]))
        self.assertEqual(
            [frame[-2].text.split()[-1] for frame in frames[8:11]],
            ["1–18/61", "2–19/61", "1–18/61"],
        )
        self.assertEqual(
            [row.name for row in frames[-1] if row.selected], [panel.file_key("file-2.py")]
        )

    def test_legacy_mouse_preserves_click_and_double_click(self):
        screen = Mock()
        screen.getch.side_effect = map(ord, "\x1b[<0;2;3M\x1b[<0;2;3m" * 2)
        mouse = panel_input.Mouse(legacy=True)
        with patch.object(panel_input.time, "monotonic", side_effect=[10, 10.1]):
            events = [mouse.read(screen, 1000) for _ in range(4)]
        self.assertEqual(
            events,
            [
                (curses.KEY_MOUSE, -1, 0),
                (curses.KEY_MOUSE, 2, curses.BUTTON1_CLICKED),
                (curses.KEY_MOUSE, -1, 0),
                (curses.KEY_MOUSE, 2, curses.BUTTON1_DOUBLE_CLICKED),
            ],
        )
