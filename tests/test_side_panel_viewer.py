"""In-panel viewers never own or move the real crew process."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

from captain_barbossa.foundation.runtime import CaptainError
from captain_barbossa.foundation.sessions import Session
from captain_barbossa.workspace import panel, panel_state, viewer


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
            patch.object(panel_state, "_git", return_value=("main", 0, 0)),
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
            with self.assertRaisesRegex(CaptainError, "keys.command"):
                viewer.open(self.session, "Jack", self.screen)
        herdr.assert_not_called()

    def test_background_report_opens_in_panel_without_binding_or_herdr_calls(self):
        self.session.meta["crew"]["jack"]["execution"] = "background"
        self.save()
        with (
            patch.object(viewer.runtime, "herdr") as herdr,
            patch.object(viewer, "show_report") as show,
        ):
            viewer.open(self.session, "Jack", self.screen)
        show.assert_called_once_with(self.screen, self.session, "Jack")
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

    def test_missing_report_is_tolerated(self):
        self.assertEqual(viewer.report(self.session, "Jack"), "Report unavailable.")
