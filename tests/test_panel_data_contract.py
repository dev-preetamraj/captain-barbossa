"""Desktop panel JSON preserves TUI data and verifies selection identities."""

import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from dataclasses import asdict
from pathlib import Path
from unittest.mock import Mock, patch

from captain_barbossa import cli
from captain_barbossa.foundation import sessions
from captain_barbossa.foundation.host import TerminalIdentity
from captain_barbossa.foundation.runtime import CaptainError
from captain_barbossa.foundation.sessions import Session
from captain_barbossa.workspace import panel_data, panel_diff, panel_state, viewer
from captain_barbossa.workspace.panel_changes import FileChange


class PanelDataContractTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.record = {
            "name": "Jack",
            "agent": "agent-Jack",
            "provider": "pi",
            "incarnation_id": "inc",
            "execution": "background",
        }
        self.session = Session(
            self.root,
            {
                "project": str(self.root),
                "crew": {"Jack": self.record},
            },
        )
        self.save()
        self.snapshot = panel_state.Snapshot(
            "project",
            "main",
            1,
            1,
            1,
            None,
            (),
            (),
            0.5,
            None,
            (FileChange("M", "sample.py", 1, 1),),
            cost_unknown=True,
            tokens_unknown=True,
        )
        environment = patch.dict(os.environ, {}, clear=True)
        environment.start()
        self.addCleanup(environment.stop)

    def save(self):
        self.session.meta_path.write_text(json.dumps(self.session.meta))

    def invoke(self, *words):
        args = cli.parser().parse_args(["--session", "a" * 32, "panel-data", *words])
        output = io.StringIO()
        with (
            patch.object(panel_data, "read_session", return_value=self.session),
            redirect_stdout(output),
        ):
            status = panel_data.run(args, self.root)
        return status, json.loads(output.getvalue())

    def test_snapshot_preserves_unknown_subtotals_and_file_records(self):
        with patch.object(panel_state, "snapshot", return_value=self.snapshot):
            status, result = self.invoke("snapshot")
        self.assertEqual(status, 0)
        self.assertEqual(result["schema_version"], 1)
        self.assertEqual(result["kind"], "snapshot")
        self.assertEqual(result["session_id"], "a" * 32)
        self.assertEqual(result["project_path"], str(self.root))
        self.assertIsInstance(result["generated_at"], float)
        self.assertIsNone(result["error"])
        data = result["data"]
        self.assertEqual(data["cost_usd"], 0.5)
        self.assertTrue(data["cost_unknown"])
        self.assertIsNone(data["tokens"])
        self.assertTrue(data["tokens_unknown"])
        self.assertEqual(data["changes"], [asdict(self.snapshot.changes[0])])
        self.assertEqual(data["crew"], [])
        self.assertEqual(data["background"], [])

    def test_snapshot_includes_captain_model_without_crew_or_git(self):
        self.session.meta["crew"] = {}
        self.save()
        (self.root / "captain.json").write_text(
            json.dumps({"terminal_id": "captain", "model": "gpt-6-astra"})
        )
        status, result = self.invoke("snapshot")
        self.assertEqual(status, 0, result)
        self.assertEqual(result["data"]["captain_model"], "gpt-6-astra")
        self.assertEqual(result["data"]["captain_terminal_id"], "captain")
        self.assertEqual(result["data"]["crew"], [])
        self.assertEqual(result["data"]["branch"], "")
        self.assertEqual(result["data"]["git_error"], "No Git repository")

    def test_cli_dispatch_does_not_detect_or_mutate_workspace(self):
        with (
            patch.object(cli, "active_project", return_value=self.root),
            patch.object(cli, "current_pane") as pane,
            patch.object(cli.hosts, "detect") as detect,
            patch.object(panel_data, "run", return_value=0) as run,
        ):
            self.assertEqual(cli.main(["--session", "a" * 32, "panel-data", "snapshot"]), 0)
        pane.assert_not_called()
        detect.assert_not_called()
        self.assertEqual(run.call_args.kwargs["resolve_project"](), self.root)

    def test_cli_project_resolution_errors_use_json_envelope(self):
        for words, resolver in (
            (["--session", "a" * 32, "panel-data", "snapshot"], "active_project"),
            (["panel-data", "changes"], "checkout_identity.enclosing"),
        ):
            output = io.StringIO()
            error = io.StringIO()
            with (
                patch(
                    f"captain_barbossa.cli.{resolver}", side_effect=CaptainError("wrong checkout")
                ),
                redirect_stdout(output),
                patch("sys.stderr", error),
            ):
                self.assertEqual(cli.main(words), 1)
            result = json.loads(output.getvalue())
            self.assertFalse(result["ok"])
            self.assertIsNone(result["data"])
            self.assertIsNone(result["project_path"])
            self.assertEqual(result["error"], {"code": "unavailable", "message": "wrong checkout"})
            self.assertEqual(error.getvalue(), "")

    def test_missing_session_and_operational_error_use_json_envelope(self):
        args = cli.parser().parse_args(["panel-data", "snapshot"])
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(panel_data.run(args, self.root), 1)
        self.assertEqual(json.loads(output.getvalue())["error"]["code"], "invalid_request")
        with patch.object(panel_state, "snapshot", side_effect=CaptainError("unavailable")):
            status, result = self.invoke("snapshot")
        self.assertEqual(status, 1)
        self.assertFalse(result["ok"])
        self.assertIsNone(result["data"])
        self.assertEqual(result["error"], {"code": "unavailable", "message": "unavailable"})

    def test_report_reads_retained_text_with_existing_bound(self):
        background = self.root / "background"
        background.mkdir()
        (background / "Jack-inc.report.md").write_text("body " * 30)
        with patch.object(viewer, "REPORT_LIMIT", 20):
            status, result = self.invoke("report", "--crew", "Jack", "--incarnation", "inc")
        self.assertEqual(status, 0)
        self.assertTrue(result["data"]["text"].startswith("body " * 4))
        self.assertIn("report truncated", result["data"]["text"])

    def test_report_summary_fallback_and_wrong_incarnation(self):
        (self.root / "protocol.json").write_text(
            json.dumps(
                {
                    "active": {"Jack": "task"},
                    "assignments": {
                        "task": {"incarnation_id": "inc", "report": "summary"},
                    },
                }
            )
        )
        status, result = self.invoke("report", "--crew", "Jack", "--incarnation", "inc")
        self.assertEqual(status, 0)
        self.assertEqual(result["data"]["text"], "summary")
        with patch.object(viewer, "report") as report:
            status, result = self.invoke("report", "--crew", "Jack", "--incarnation", "old")
        report.assert_not_called()
        self.assertEqual(status, 1)
        self.assertEqual(result["error"]["code"], "identity_mismatch")

    def test_report_rechecks_incarnation_after_read(self):
        def changed(*_):
            self.record["incarnation_id"] = "replacement"
            self.save()
            return "old report"

        with patch.object(viewer, "report", side_effect=changed):
            status, result = self.invoke("report", "--crew", "Jack", "--incarnation", "inc")
        self.assertEqual(status, 1)
        self.assertIsNone(result["data"])
        self.assertEqual(result["error"]["code"], "identity_mismatch")

    def test_diff_is_exact_tui_layout_with_untracked_inferred(self):
        text = "@@ -1 +1 @@\n-return old_value\n+return new_value\n"
        self.snapshot = panel_state.Snapshot(
            "project",
            "main",
            1,
            1,
            1,
            None,
            (),
            (),
            None,
            None,
            (FileChange("?", "sample.py", 1, 0),),
        )
        with (
            patch.object(panel_state, "snapshot", return_value=self.snapshot),
            patch.object(panel_state, "diff", return_value=(text, True)) as read,
        ):
            status, result = self.invoke("diff", "--path", "sample.py", "--width", "30")
        self.assertEqual(status, 0)
        read.assert_called_once_with(self.session, "sample.py", untracked=True)
        expected = [
            asdict(row) for row in panel_diff.rows(panel_diff.parse(text, True), "sample.py", 30)
        ]
        self.assertEqual(result["data"]["rows"], json.loads(json.dumps(expected)))
        self.assertTrue(result["data"]["truncated"])
        tones = {tone for row in result["data"]["rows"] for _, tone in row["spans"]}
        self.assertTrue({"gutter", "keyword", "word", "hunk"} <= tones)

    def test_diff_rejects_unknown_paths_traversal_and_invalid_widths(self):
        with (
            patch.object(panel_state, "snapshot", return_value=self.snapshot),
            patch.object(panel_state, "diff") as read,
        ):
            for path, width in (
                ("/sample.py", 80),
                ("../sample.py", 80),
                ("missing.py", 80),
                ("sample.py", 19),
                ("sample.py", 501),
            ):
                status, result = self.invoke("diff", "--path", path, "--width", str(width))
                self.assertEqual(status, 1)
                self.assertEqual(result["error"]["code"], "invalid_request")
        read.assert_not_called()

    def test_terminal_returns_newly_verified_placement_without_focusing(self):
        self.record["execution"] = "native"
        self.save()
        actual = TerminalIdentity(
            "herdr-app",
            "/core.sock",
            "terminal",
            "space",
            "moved-tab",
            "moved-pane",
            {"pid": 1, "created_ms": 2},
        )
        host = Mock()
        host.name = "herdr-app"
        host.app_socket = "/app.sock"
        host.checked.return_value = (actual, {"state": "live"})
        saved = object()
        with patch.object(panel_data.hosts, "restore", return_value=(host, saved)):
            status, result = self.invoke("terminal", "--crew", "Jack", "--incarnation", "inc")
        self.assertEqual(status, 0)
        expected = asdict(actual)
        expected.pop("crew_labels")
        self.assertEqual(
            result["data"]["terminal"],
            {
                **expected,
                "app_socket": "/app.sock",
                "placement": "pane",
            },
        )
        host.checked.assert_called_once_with(saved, live=True)
        host.focus.assert_not_called()
        actual = TerminalIdentity(
            "herdr-app",
            "/core.sock",
            "terminal",
            "space",
            None,
            None,
            {"pid": 1, "created_ms": 2},
        )
        host.checked.return_value = (actual, {"state": "live"})
        with patch.object(panel_data.hosts, "restore", return_value=(host, saved)):
            status, result = self.invoke("terminal", "--crew", "Jack", "--incarnation", "inc")
        self.assertEqual(status, 0)
        self.assertEqual(result["data"]["terminal"]["placement"], "paneless")
        self.assertIsNone(result["data"]["terminal"]["tab"])
        self.assertIsNone(result["data"]["terminal"]["pane"])

    def test_terminal_failure_and_selection_race_fail_closed(self):
        self.record["execution"] = "native"
        self.save()
        host = Mock()
        host.name = "herdr-app"
        host.checked.side_effect = CaptainError("incarnation changed")
        with patch.object(panel_data.hosts, "restore", return_value=(host, object())):
            status, result = self.invoke("terminal", "--crew", "Jack", "--incarnation", "inc")
        self.assertEqual(status, 1)
        self.assertEqual(result["error"]["code"], "identity_mismatch")

        def changed(*_, **__):
            self.record["incarnation_id"] = "new"
            self.save()
            return object(), {}

        host.checked.side_effect = changed
        with patch.object(panel_data.hosts, "restore", return_value=(host, object())):
            status, result = self.invoke("terminal", "--crew", "Jack", "--incarnation", "inc")
        self.assertEqual(status, 1)
        self.assertEqual(result["error"]["code"], "identity_mismatch")

    def test_snapshot_terminal_ids_are_saved_display_only_hints(self):
        for binding in ({"terminal_id": "crew"}, {"host": {"terminal_id": "crew"}}):
            self.record.update(binding)
            for execution in ("native", "background"):
                self.record["execution"] = execution
                self.save()
                (self.root / "captain.json").write_text(json.dumps(binding))
                with (
                    patch.object(panel_state, "_git", return_value=("main", 0, 0, 0, ())),
                    patch.object(panel_state, "_live", return_value={}),
                    patch.object(panel_state, "_app_live", return_value=None),
                    patch.object(panel_state.hosts, "restore") as restore,
                ):
                    snapshot = panel_state.snapshot(self.session)
                row = (snapshot.crew or snapshot.background)[0]
                self.assertEqual(row.terminal_id, None if execution == "background" else "crew")
                self.assertEqual(snapshot.captain_terminal_id, "crew")
                restore.assert_not_called()
        self.assertIsNone(panel_state._terminal_id({"host": "invalid", "terminal_id": "old"}))
        self.assertIsNone(panel_state._terminal_id({"terminal_id": 123}))

    def test_snapshot_shows_display_label_without_separate_full_assignment(self):
        task = "Inspect the failing checkout.\nPreserve the user's work."
        protocol = {
            "active": {"Jack": "assignment"},
            "assignments": {
                "assignment": {
                    "incarnation_id": "inc",
                    "original_task": task,
                    "label": "Crew view races",
                }
            },
        }
        for execution in ("native", "background"):
            for incarnation in ("inc", "replacement"):
                with self.subTest(execution=execution, incarnation=incarnation):
                    self.record.update(execution=execution, incarnation_id=incarnation)
                    self.save()
                    (self.root / "protocol.json").write_text(json.dumps(protocol))
                    with (
                        patch.object(panel_state, "_git", return_value=("main", 0, 0, 0, ())),
                        patch.object(panel_state, "_live", return_value={}),
                    ):
                        status, envelope = self.invoke("snapshot")
                    self.assertEqual(status, 0)
                    row = (envelope["data"]["crew"] or envelope["data"]["background"])[0]
                    self.assertNotIn("task", row)
                    self.assertEqual(row["text"], "Crew view races" if incarnation == "inc" else "")

    def test_snapshot_reads_current_session_title(self):
        with patch.object(panel_state, "_git", return_value=("main", 0, 0, 0, ())):
            self.assertIsNone(panel_state.snapshot(self.session).title)
            (self.root / "name.json").write_text(json.dumps({"name": "Ship the sidebar"}))
            self.assertEqual(panel_state.snapshot(self.session).title, "Ship the sidebar")

    def test_linked_checkout_reads_preserve_session_and_sessionless_identities(self):
        primary = self.root / "primary"
        linked = self.root / "linked"
        primary.mkdir()

        def git(*args):
            subprocess.run(
                ["git", "-C", str(primary), *args],
                check=True,
                capture_output=True,
                env={**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull},
            )

        git("init", "-q")
        git(
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            "commit",
            "--allow-empty",
            "-qm",
            "initial",
        )
        git("worktree", "add", "-b", "linked", str(linked))
        (primary / "primary.txt").write_text("primary only\n")
        (linked / "linked.txt").write_text("linked only\n")
        nested = linked / "nested"
        nested.mkdir()
        for words in (("changes",), ("diff", "--path", "linked.txt", "--width", "80")):
            output = io.StringIO()
            with (
                patch.object(Path, "cwd", return_value=nested),
                patch.object(cli, "active_project", return_value=primary) as active,
                redirect_stdout(output),
            ):
                self.assertEqual(cli.main(["panel-data", *words]), 0)
            active.assert_not_called()
            result = json.loads(output.getvalue())
            self.assertEqual(result["project_path"], str(linked))
            self.assertIsNone(result["session_id"])
            if words[0] == "changes":
                self.assertEqual([row["path"] for row in result["data"]["changes"]], ["linked.txt"])
            else:
                text = "".join(span[0] for row in result["data"]["rows"] for span in row["spans"])
                self.assertIn("linked only", text)
                self.assertNotIn("primary only", text)

        with (
            patch.dict(os.environ, CAPTAIN_MEMORY_ROOT=str(self.root / "state")),
            patch.object(Path, "cwd", return_value=linked),
            patch.object(cli, "active_project", return_value=primary),
        ):
            current = sessions.session(primary, None, create=True)
            self.assertEqual(current.meta["checkout"]["path"], str(linked))
            for words in (
                ("snapshot",),
                ("changes",),
                ("diff", "--path", "linked.txt", "--width", "80"),
            ):
                output = io.StringIO()
                with redirect_stdout(output):
                    status = cli.main(["--session", current.meta["id"], "panel-data", *words])
                result = json.loads(output.getvalue())
                self.assertEqual(status, 0, result)
                self.assertEqual(result["project_path"], str(primary))
                self.assertEqual(result["checkout_path"], str(linked))
                self.assertEqual(result["session_id"], current.meta["id"])
                if words[0] != "diff":
                    self.assertEqual(
                        [row["path"] for row in result["data"]["changes"]], ["linked.txt"]
                    )

    def test_checkout_changes_and_diff_need_no_session_or_terminal(self):
        data = {
            "project": self.root.name,
            "branch": "main",
            "added": 1,
            "removed": 0,
            "files": 1,
            "changes": (FileChange("?", "sample.py", 1, 0),),
            "git_error": None,
        }
        for words in (("changes",), ("diff", "--path", "sample.py", "--width", "80")):
            args = cli.parser().parse_args(["panel-data", *words])
            output = io.StringIO()
            with (
                patch.object(panel_data, "read_session") as session,
                patch.object(panel_state, "snapshot") as snapshot,
                patch.object(panel_data.hosts, "restore") as restore,
                patch.object(panel_state, "project_changes", return_value=data) as changes,
                patch.object(panel_state, "project_diff", return_value=("+hello\n", False)) as diff,
                redirect_stdout(output),
            ):
                self.assertEqual(panel_data.run(args, self.root), 0)
            result = json.loads(output.getvalue())
            self.assertIsNone(result["session_id"])
            self.assertEqual(result["project_path"], str(self.root))
            changes.assert_called_once_with(self.root)
            session.assert_not_called()
            snapshot.assert_not_called()
            restore.assert_not_called()
            if words[0] == "diff":
                diff.assert_called_once_with(self.root, "sample.py", untracked=True)
            else:
                self.assertEqual(result["data"]["changes"], [asdict(data["changes"][0])])

    def test_captain_checks_live_binding_and_rejects_resume_race(self):
        binding = {"host": "herdr-app"}
        self.session.meta["host"] = binding
        self.save()
        launch = self.root / "captain.json"
        launch.write_text(json.dumps({"host": binding, "generation": "first"}))
        actual = TerminalIdentity(
            "herdr-app",
            "/core.sock",
            "captain",
            "space",
            "moved",
            "pane",
            {"pid": 1, "created_ms": 2},
        )
        host = Mock(name="host")
        host.name = "herdr-app"
        host.app_socket = "/app.sock"
        host.checked.return_value = actual, {}
        saved = object()
        with patch.object(panel_data.hosts, "restore", return_value=(host, saved)):
            status, result = self.invoke("captain")
            self.assertEqual(status, 0)
            self.assertEqual(result["data"]["terminal"]["tab"], "moved")
            host.checked.assert_called_once_with(saved, live=True)
            host.focus.assert_not_called()

            def resumed(*_, **__):
                launch.write_text(json.dumps({"host": binding, "generation": "second"}))
                return actual, {}

            host.checked.side_effect = resumed
            status, result = self.invoke("captain")
            self.assertEqual(status, 1)
            self.assertEqual(result["error"]["code"], "identity_mismatch")

    def test_captain_missing_dead_non_app_and_mismatched_bindings_fail_closed(self):
        status, result = self.invoke("captain")
        self.assertEqual(result["error"]["code"], "identity_mismatch")
        for kind, mismatch in (("herdr-tui", False), ("herdr-app", False), ("herdr-app", True)):
            binding = {"host": kind}
            self.session.meta["host"] = binding
            self.save()
            (self.root / "captain.json").write_text(
                json.dumps(
                    {
                        "host": {} if mismatch else binding,
                        "generation": "first",
                    }
                )
            )
            host = Mock()
            host.name = kind
            host.checked.side_effect = CaptainError("not live")
            with patch.object(panel_data.hosts, "restore", return_value=(host, object())):
                status, result = self.invoke("captain")
            self.assertEqual(status, 1)
            self.assertEqual(result["error"]["code"], "identity_mismatch")
            if mismatch or kind != "herdr-app":
                host.checked.assert_not_called()

    def test_non_app_and_background_terminal_requests_are_refused(self):
        for kind, execution in (("herdr-tui", "native"), ("herdr-app", "background")):
            self.record["execution"] = execution
            self.save()
            host = Mock()
            host.name = kind
            with patch.object(panel_data.hosts, "restore", return_value=(host, object())):
                status, result = self.invoke("terminal", "--crew", "Jack", "--incarnation", "inc")
            self.assertEqual(status, 1)
            self.assertEqual(result["error"]["code"], "identity_mismatch")
            host.checked.assert_not_called()
