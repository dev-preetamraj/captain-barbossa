"""In-panel viewers never own or move the real crew process."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

from captain_barbossa.foundation.runtime import CaptainError
from captain_barbossa.foundation.sessions import Session
from captain_barbossa.workspace import panel, panel_input, panel_state, text, viewer


class SidePanelViewerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.session = Session(
            Path(self.temp.name),
            {
                "workspace": "w1",
                "project": self.temp.name,
                "crew": {
                    "jack": {
                        "name": "Jack",
                        "agent": "crew-jack",
                        "pane": "p1",
                        "terminal_id": "term1",
                        "incarnation_id": "inc1",
                    }
                },
            },
        )
        self.save()
        self.calls = []
        self.panes = []
        self.native_terminal = "term1"
        self.screen = Mock()
        for target in (
            "panel_binding.installed",
            "panel_binding.attached",
            "curses.def_prog_mode",
            "curses.endwin",
            "curses.reset_prog_mode",
        ):
            mocker = patch("captain_barbossa.workspace.viewer." + target)
            mocker.start()
            self.addCleanup(mocker.stop)

    def save(self):
        self.session.meta_path.write_text(json.dumps(self.session.meta))

    def herdr(self, *args, **kwargs):
        self.calls.append(args)
        if args[:2] == ("pane", "list"):
            return {"panes": self.panes}
        if args[:2] == ("pane", "get"):
            return {"pane": {"terminal_id": self.native_terminal}}
        if args[:2] == ("tab", "create"):
            number = 1 + sum(c[:2] == ("tab", "create") for c in self.calls)
            root = {"pane_id": f"p{number}", "tab_id": f"t{number}", "terminal_id": f"term{number}"}
            self.panes.append(root)
            return {"tab": {"tab_id": f"t{number}"}, "root_pane": root}
        return {}

    def test_native_attach_uses_same_pane_without_reloading_herdr(self):
        with patch.object(viewer.runtime, "herdr", side_effect=self.herdr) as herdr:
            viewer.open(self.session, "Jack", self.screen)
        self.assertEqual(self.calls, [("pane", "get", "p1"), ("agent", "attach", "p1")])
        herdr.assert_called_with("agent", "attach", "p1", endpoint=None, interactive=True)
        viewer.curses.endwin.assert_called_once()
        viewer.curses.reset_prog_mode.assert_called_once()
        self.screen.clearok.assert_called_once_with(True)

    def test_panel_refresh_and_viewer_restore_use_configured_interval(self):
        mode = patch.object(panel_input, "_mouse_mode")
        mode.start()
        self.addCleanup(mode.stop)
        with (
            patch.object(panel.config, "number", side_effect=[2.5, 0.25, 60.0]) as number,
            patch.object(
                panel.curses,
                "wrapper",
                side_effect=lambda start, *args: start(self.screen, *args),
            ),
            patch("captain_barbossa.workspace.panel_binding.install", return_value=False),
            patch.object(panel, "_run") as run,
        ):
            self.assertEqual(panel.main(self.session), 0)
        self.assertEqual(
            number.call_args_list,
            [
                call("panel", "interval"),
                call("panel", "query_timeout"),
                call("panel", "git_recheck"),
            ],
        )
        self.assertEqual(run.call_args.kwargs["interval"], 2.5)
        with patch.object(panel_state, "snapshot") as snapshot:
            run.call_args.args[1]()
        snapshot.assert_called_once_with(self.session, 0.25, 60.0)

        with patch.object(viewer.runtime, "herdr", side_effect=self.herdr):
            run.call_args.args[2]("Jack")
        self.screen.timeout.assert_called_with(2500)

    def test_detached_target_is_verified_and_attached_on_named_server(self):
        endpoint = {"name": "cb-test"}
        self.session.meta["crew"]["jack"]["herdr"] = endpoint
        self.save()
        with patch.object(viewer.runtime, "herdr", side_effect=self.herdr) as herdr:
            viewer.open(self.session, "Jack", self.screen)
        self.assertEqual(
            herdr.call_args_list,
            [
                call("pane", "get", "p1", endpoint=endpoint),
                call("agent", "attach", "p1", endpoint=endpoint, interactive=True),
            ],
        )

    def test_reopen_revalidates_terminal_identity(self):
        with patch.object(viewer.runtime, "herdr", side_effect=self.herdr):
            viewer.open(self.session, "Jack", self.screen)
            self.calls.clear()
            self.native_terminal = "replacement"
            with self.assertRaises(CaptainError):
                viewer.open(self.session, "Jack", self.screen)
        self.assertEqual(self.calls, [("pane", "get", "p1")])

    def test_attach_failure_restores_curses(self):
        with patch.object(
            viewer.runtime,
            "herdr",
            side_effect=[{"pane": {"terminal_id": "term1"}}, CaptainError("attach failed")],
        ):
            with self.assertRaisesRegex(CaptainError, "attach failed"):
                viewer.open(self.session, "Jack", self.screen)
        viewer.curses.reset_prog_mode.assert_called_once()
        self.screen.clearok.assert_called_once_with(True)

    def test_terminal_probe_failure_refuses_attach_before_leaving_curses(self):
        with patch.object(viewer.runtime, "herdr", side_effect=CaptainError("probe failed")):
            with self.assertRaisesRegex(CaptainError, "probe failed"):
                viewer.open(self.session, "Jack", self.screen)
        viewer.curses.endwin.assert_not_called()

    def test_external_open_requests_panel_view_without_creating_a_tab(self):
        (self.session.directory / "captain.json").write_text(
            json.dumps({"panel": "panel", "panel_terminal_id": "panel-term"})
        )
        with patch.object(
            viewer.runtime,
            "herdr",
            return_value={"pane": {"terminal_id": "panel-term", "tab_id": "panel-tab"}},
        ) as herdr:
            viewer.open(self.session, "Jack")
        self.assertEqual(
            herdr.call_args_list, [call("pane", "get", "panel"), call("tab", "focus", "panel-tab")]
        )
        self.assertEqual(viewer.requested(self.session), "Jack")
        self.assertIsNone(viewer.requested(self.session))

    def test_stale_open_request_is_not_delivered_to_replacement_crew(self):
        (self.session.directory / "panel-open.json").write_text(
            json.dumps({"name": "Jack", "incarnation": "old-incarnation"})
        )
        self.assertIsNone(viewer.requested(self.session))

    def test_consuming_focus_request_does_not_unlink_concurrent_replacement(self):
        path = self.session.directory / "panel-open.json"
        path.write_text(json.dumps({"name": "Jack", "incarnation": "inc1"}))
        newer = json.dumps({"name": "Jack", "incarnation": "inc1", "seq": 2})
        original = viewer.read_json

        def read_then_replace(target, **kwargs):
            data = original(target, **kwargs)
            path.write_text(newer)
            return data

        with patch.object(viewer, "read_json", side_effect=read_then_replace):
            self.assertEqual(viewer.requested(self.session), "Jack")
        self.assertEqual(path.read_text(), newer)
        self.assertEqual(list(self.session.directory.glob("*.claim")), [])
        self.assertEqual(viewer.requested(self.session), "Jack")
        self.assertFalse(path.exists())

    def test_invalid_or_oversized_focus_record_is_rejected(self):
        path = self.session.directory / "panel-open.json"
        for body in (
            "[]",
            json.dumps({"name": 1, "incarnation": "inc1"}),
            json.dumps({"name": "Jack"}),
            json.dumps({"name": "Jack", "incarnation": "inc1", "pad": "x" * 5000}),
        ):
            with self.subTest(body=body[:40]):
                path.write_text(body)
                self.assertIsNone(viewer.requested(self.session))
                self.assertFalse(path.exists())
        self.session.meta["crew"]["jack"] = "broken"
        self.save()
        path.write_text(json.dumps({"name": "Jack", "incarnation": "inc1"}))
        self.assertIsNone(viewer.requested(self.session))

    def test_invalid_captain_record_cannot_trigger_focus(self):
        record = self.session.directory / "captain.json"
        for body in ("[]", json.dumps({"panel": 7, "panel_terminal_id": "t"}), "x" * 70000):
            with self.subTest(body=body[:20]):
                record.write_text(body)
                with patch.object(viewer.runtime, "herdr") as herdr:
                    with self.assertRaisesRegex(CaptainError, "no side panel"):
                        viewer.open(self.session, "Jack")
                herdr.assert_not_called()
                self.assertFalse((self.session.directory / "panel-open.json").exists())

    def test_selection_dismissed_after_list_render_stays_on_list(self):
        self.screen.getmaxyx.return_value = (20, 40)
        keys = iter((ord("x"), 10))

        def getch():
            key = next(keys, None)
            if key is None:
                raise KeyboardInterrupt
            if key == 10:
                self.session.meta["crew"]["jack"]["status"] = "dismissed"
                self.save()
            return key

        self.screen.getch.side_effect = getch
        with (
            patch.object(panel.curses, "curs_set"),
            patch.object(panel.curses, "mousemask"),
            patch.object(panel, "_colors", return_value={}),
            patch.object(panel, "_message") as message,
            patch.object(panel, "_draw") as draw,
            patch.object(panel_state, "_git", return_value=("main", 0, 0, 0, ())),
            patch.object(panel_state, "_live", return_value={}),
            patch.object(viewer.runtime, "herdr") as herdr,
        ):
            with self.assertRaises(KeyboardInterrupt):
                panel._run(
                    self.screen,
                    lambda: panel_state.snapshot(self.session),
                    lambda name: viewer.open(self.session, name, self.screen),
                )
            with self.assertRaisesRegex(CaptainError, "Jack has been dismissed"):
                viewer.open(self.session, "Jack")
        self.assertTrue(any(row.name == "Jack" for row in draw.call_args_list[0].args[1]))
        self.assertFalse(any(row.name for row in draw.call_args.args[1]))
        herdr.assert_not_called()
        message.assert_not_called()

    def test_missing_binding_explains_setup_without_attaching(self):
        with (
            patch.object(viewer.panel_binding, "installed", return_value=False),
            patch.object(viewer.runtime, "herdr") as herdr,
        ):
            with self.assertRaisesRegex(CaptainError, "re-confirm") as exc:
                viewer.open(self.session, "Jack", self.screen)
            self.assertIn("[[keys.command]]", str(exc.exception))
        herdr.assert_not_called()

    def test_background_report_opens_in_panel_without_binding_or_herdr_calls(self):
        self.session.meta["crew"]["jack"]["execution"] = "background"
        self.save()
        with (
            patch.object(viewer.runtime, "herdr") as herdr,
            patch.object(viewer, "show_report") as show,
        ):
            viewer.open(self.session, "Jack", self.screen)
        show.assert_called_once_with(self.screen, self.session, "Jack", None, mouse=None)
        herdr.assert_not_called()
        viewer.panel_binding.installed.assert_not_called()

    def test_report_word_wraps_inside_list_margins(self):
        screen = Mock()
        screen.getmaxyx.return_value = (5, 16)
        screen.getch.return_value = 27
        with patch.object(viewer, "report", return_value="Use a new data model\n\n  Done."):
            viewer.show_report(screen, self.session, "Jack")
        self.assertEqual(
            screen.addstr.call_args_list,
            [
                call(0, 2, "Use a new"),
                call(1, 2, "data model"),
                call(2, 2, ""),
                call(3, 2, "  Done."),
            ],
        )
        self.assertEqual(screen.addnstr.call_args.args[-1], 12)

    def test_q_exits_report_with_or_without_the_return_binding_prefix(self):
        for keys in ([ord("q")], [2, -1, ord("q")]):
            with self.subTest(keys=keys):
                screen = Mock()
                screen.getmaxyx.return_value = (5, 16)
                screen.getch.side_effect = keys
                viewer.show_report(screen, self.session, "Jack", interval=0.0001)
                self.assertEqual(screen.getch.call_count, len(keys))
                screen.timeout.assert_called_once_with(1)

    def test_wrapped_reports_preserve_wide_and_combining_characters(self):
        self.assertEqual(list(text.wrap_report("ab界 e\u0301f gh", 4)), ["ab界", "e\u0301f", "gh"])
        self.assertEqual(list(text.wrap_report("界a\u0301", 1)), ["\ufffd", "a\u0301"])

    def test_report_scrolls_long_words_by_cells_and_reflows_on_resize(self):
        screen = Mock()
        screen.getmaxyx.side_effect = [(3, 8), (3, 8), (3, 10)]
        screen.getch.side_effect = [ord("j"), viewer.curses.KEY_RESIZE, 27]
        with patch.object(viewer, "report", return_value="ab界cdefgh"):
            viewer.show_report(screen, self.session, "Jack")
        self.assertEqual(
            screen.addstr.call_args_list,
            [
                call(0, 2, "ab界"),
                call(1, 2, "cdef"),
                call(0, 2, "cdef"),
                call(1, 2, "gh"),
                call(0, 2, "ab界cd"),
                call(1, 2, "efgh"),
            ],
        )

    def test_report_scrolls_both_ways_with_native_wheel_events(self):
        self.screen.getmaxyx.return_value = (2, 20)
        self.screen.getch.side_effect = [viewer.curses.KEY_MOUSE, viewer.curses.KEY_MOUSE, 27]
        up, down = 1 << 19, 1 << 24
        with (
            patch.object(panel_input, "WHEEL_UP", up),
            patch.object(panel_input, "WHEEL_DOWN", down),
            patch.object(
                viewer.curses, "getmouse", side_effect=[(0, 1, 0, 0, down), (0, 1, 0, 0, up)]
            ),
            patch.object(viewer, "report", return_value="first\nsecond\nthird"),
        ):
            viewer.show_report(self.screen, self.session, "Jack")
        self.assertEqual(
            self.screen.addstr.call_args_list,
            [call(0, 2, "first"), call(0, 2, "second"), call(0, 2, "first")],
        )

    def test_report_is_read_only_and_incarnation_scoped(self):
        path = self.session.directory / "protocol.json"
        state = {
            "active": {"jack": "a"},
            "assignments": {"a": {"incarnation_id": "inc1", "report": "All checks passed."}},
        }
        path.write_text(json.dumps(state))
        before = path.read_bytes()
        self.assertEqual(viewer.report(self.session, "Jack"), "All checks passed.")
        self.assertEqual(path.read_bytes(), before)
        self.session.meta["crew"]["jack"]["incarnation_id"] = "inc2"
        self.assertIn("No report", viewer.report(self.session, "Jack"))

    def retain(self, text):
        folder = self.session.directory / "background"
        folder.mkdir(exist_ok=True)
        (folder / "jack-inc1.report.md").write_text(text)

    def test_full_retained_report_replaces_the_summary_and_is_bounded(self):
        (self.session.directory / "protocol.json").write_text(
            json.dumps(
                {
                    "active": {"jack": "a"},
                    "assignments": {"a": {"incarnation_id": "inc1", "report": "summary"}},
                }
            )
        )
        self.assertEqual(viewer.report(self.session, "Jack"), "summary")
        self.retain("full report")
        self.assertEqual(viewer.report(self.session, "Jack"), "full report")
        with patch.object(viewer, "REPORT_LIMIT", 4):
            self.assertEqual(
                viewer.report(self.session, "Jack"), "full\n(report truncated at 0 KiB)"
            )

    def show(self, keys, text, size=(6, 40)):
        screen = Mock()
        screen.getmaxyx.return_value = size
        screen.getch.side_effect = [*keys, 27]
        with patch.object(viewer, "report", return_value=text):
            viewer.show_report(screen, self.session, "Jack")
        feet = [
            c.args[2]
            for c in screen.addnstr.call_args_list
            if c.args[0] == size[0] - 1 and not c.args[2].startswith("/")
        ]
        return screen, feet

    def test_report_pages_jumps_and_shows_position(self):
        text = "\n".join(f"line {n}" for n in range(20))
        screen, feet = self.show([viewer.curses.KEY_NPAGE, viewer.curses.KEY_END, ord("g")], text)
        firsts = [c.args[2] for c in screen.addstr.call_args_list if c.args[0] == 0]
        self.assertEqual(firsts, ["line 0", "line 4", "line 15", "line 0"])
        self.assertIn("1-5/20", feet[0])
        self.assertIn("5-9/20", feet[1])
        self.assertIn("16-20/20", feet[2])

    def test_report_search_jumps_repeats_wraps_and_reports_no_match(self):
        text = "\n".join("hit" if n in (3, 9) else f"line {n}" for n in range(20))
        keys = [ord("/"), *map(ord, "HIT"), 10, ord("n"), ord("n"), ord("N")]
        screen, feet = self.show(keys, text)
        firsts = [c.args[2] for c in screen.addstr.call_args_list if c.args[0] == 0]
        self.assertEqual(firsts, ["line 0", "hit", "hit", "hit", "hit"])
        self.assertIn("4-8/20", feet[-4])
        self.assertIn("10-14/20", feet[-3])
        self.assertIn("4-8/20", feet[-2])
        self.assertIn("10-14/20", feet[-1])
        _, feet = self.show([ord("/"), *map(ord, "zzz"), 10], text)
        self.assertIn("No match: zzz", feet[-1])
        screen, _ = self.show([ord("/"), ord("h"), 27], text)
        self.assertEqual(screen.getch.call_count, 4)

    def test_missing_report_is_tolerated(self):
        self.assertEqual(viewer.report(self.session, "Jack"), "Report unavailable.")
