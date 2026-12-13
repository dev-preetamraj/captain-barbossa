"""Side panel data is read-only, incarnation scoped, and honest about unknowns."""

import json
import os
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from captain_barbossa.coordination import protocol
from captain_barbossa.coordination.crew import Crew
from captain_barbossa.foundation import safe_read
from captain_barbossa.foundation.host import TerminalState
from captain_barbossa.foundation.runtime import CaptainError
from captain_barbossa.foundation.sessions import Session
from captain_barbossa.foundation.store import lock
from captain_barbossa.transport import protocol_state
from captain_barbossa.workspace import panel, panel_changes, panel_state

UNKNOWN = ("-", None, None, None, ())


class SidePanelSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.meta = {"project": str(self.root / "project"), "crew": {}}
        self.session = Session(self.root, self.meta)
        self.protocol = {"active": {}, "assignments": {}}
        for target, value in (("_live", {}), ("_git", ("main", 3, 1, 2, ())), ("_usage", {})):
            mock = patch.object(panel_state, target, return_value=value)
            setattr(self, target, mock.start())
            self.addCleanup(mock.stop)

    def save(self, path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value))

    def crew(self, name, **assignment):
        self.meta["crew"][name] = {
            "name": name,
            "incarnation_id": "new",
            "provider": "codex",
            "agent": name,
        }
        self.protocol["active"][name] = name
        self.protocol["assignments"][name] = {
            "incarnation_id": "new",
            "original_task": f"task {name}",
            **assignment,
        }

    def snapshot(self):
        self.save(self.session.meta_path, self.meta)
        self.save(self.root / "protocol.json", self.protocol)
        return panel_state.snapshot(self.session)

    def test_empty_and_corrupt_files_have_unknown_usage(self):
        for content in ("{", "[]", "null"):
            self.session.meta_path.write_text(content)
            (self.root / "protocol.json").write_text(content)
            result = panel_state.snapshot(self.session)
            self.assertEqual(result.crew, ())
            self.assertIsNone(result.tokens)
            self.assertIsNone(result.cost_usd)
            self.assertIsNone(result.age_s)

    def test_attention_order_questions_and_done_take_precedence(self):
        self.crew("Cotton", state="done")
        self.crew("Gibbs")
        self.crew("Jack")
        self.crew("Will", question={"text": "default width?"})
        self.crew("Elizabeth", question={"text": "grant: make test"})
        self._live.return_value = {"Jack": "working", "Will": "working", "Cotton": "working"}
        result = self.snapshot()
        self.assertEqual(
            [r.state for r in result.crew], ["grant", "asked", "working", "unknown", "done"]
        )
        self.assertEqual([row.text for row in result.crew], [f"task {r.name}" for r in result.crew])
        self.assertEqual(result.files, 2)
        header = panel.render(result, 40, None)[3]
        self.assertIn(panel.Span("2 waiting on you", "amber"), header.spans)

    def test_task_label_takes_precedence_over_raw_task(self):
        self.crew("Jack", label="Panel review")
        self.crew("Gibbs")
        self.crew("Will", label=17)

        self.assertEqual(
            {row.name: row.text for row in self.snapshot().crew},
            {"Jack": "Panel review", "Gibbs": "task Gibbs", "Will": "task Will"},
        )

    def test_app_status_uses_saved_binding_and_preserves_row_identity(self):
        self.crew("Jack", label="App work")
        record = self.meta["crew"]["Jack"]
        record["host"] = {"host": "herdr-app", "terminal_id": "saved"}
        host = Mock(name="app")
        host.name = "herdr-app"
        host.terminal_state.return_value = TerminalState(True, "working", "codex")
        saved = object()
        with patch.object(panel_state.hosts, "restore", return_value=(host, saved)) as restore:
            row = self.snapshot().crew[0]
        restore.assert_called_once_with(record)
        host.terminal_state.assert_called_once_with(saved)
        self._live.assert_not_called()
        self.assertEqual(row.state, "working")
        self.assertEqual(
            (row.incarnation_id, row.assignment_id, row.execution), ("new", "Jack", "native")
        )

    def test_app_unknown_never_falls_back_to_tui_inventory(self):
        self.crew("Jack")
        self.meta["host"] = {"host": "herdr-app"}
        record = self.meta["crew"]["Jack"]
        self._live.return_value = {"Jack": "working"}
        for binding in (None, {}, {"host": "herdr-app"}):
            record["host"] = binding
            with patch.object(panel_state.hosts, "restore", side_effect=CaptainError("stale")):
                self.assertEqual(self.snapshot().crew[0].state, "unknown")
        self._live.assert_not_called()

    def test_app_finished_or_wrong_provider_is_unknown(self):
        self.crew("Jack")
        self.meta["crew"]["Jack"]["host"] = {"host": "herdr-app"}
        host = Mock()
        host.name = "herdr-app"
        for state in (
            TerminalState(False, "idle", "codex"),
            TerminalState(True, "working", "claude"),
        ):
            host.terminal_state.return_value = state
            with patch.object(panel_state.hosts, "restore", return_value=(host, object())):
                self.assertEqual(self.snapshot().crew[0].state, "unknown")
        self._live.assert_not_called()

    def test_native_status_is_loaded_once_per_herdr_endpoint(self):
        endpoint = {"name": "hidden"}
        for name in ("Will", "Jack", "Gibbs"):
            self.crew(name)
            if name != "Gibbs":
                self.meta["crew"][name]["herdr"] = endpoint
        self._live.side_effect = [{"Will": "working", "Jack": "working"}, {}]

        result = self.snapshot()

        self.assertEqual(self._live.call_args_list, [call(endpoint, 0.5), call(None, 0.5)])
        self.assertEqual(
            {row.name: row.state for row in result.crew},
            {"Will": "working", "Jack": "working", "Gibbs": "unknown"},
        )

    def test_protocol_owner_turn_drives_status_without_herdr_status(self):
        self.crew("Jack")
        self.meta["crew"]["Jack"]["execution"] = "protocol"
        self._live.return_value = {"Jack": "idle"}
        files = protocol_state.paths(protocol_state.directory(self.session, "Jack", "new"))
        self.save(files["launch"], {"schema": protocol_state.SCHEMA, "state": "ready"})
        with lock(files["owner_lock"]), patch.object(panel_state.time, "time", return_value=100):
            for turn, expected, at in (("started", "working", 80), ("completed", "idle", 95)):
                with self.subTest(turn=turn):
                    event = {"kind": "turn", "data": {"state": turn}, "at": at}
                    protocol_state.append(
                        files["journal"], protocol_state.encode(event), protocol_state.JOURNAL_LIMIT
                    )
                    snapshot = self.snapshot()
                    self.assertEqual(snapshot.crew[0].state, expected)
                    self.assertEqual(snapshot.crew[0].age_s, 100 - at)
                    if expected == "working":
                        row = next(row for row in panel.render(snapshot, 40, None) if row.selected)
                        self.assertIn(panel.Span("working", "green"), row.spans)
        self._live.assert_not_called()
        # The owner is gone with an unfinished launch.
        self.assertEqual(self.snapshot().crew[0].state, "lost")
        for launch, expected in (
            ("failed", "failed"),
            ("stopped", "failed"),
            ("abandoned", "failed"),
            ("starting", "lost"),
        ):
            with self.subTest(launch=launch):
                self.save(files["launch"], {"schema": protocol_state.SCHEMA, "state": launch})
                self.assertEqual(self.snapshot().crew[0].state, expected)

    def test_live_owner_not_yet_ready_is_working_and_ready_without_turn_is_unknown(self):
        self.crew("Jack")
        self.meta["crew"]["Jack"]["execution"] = "protocol"
        files = protocol_state.paths(protocol_state.directory(self.session, "Jack", "new"))
        with lock(files["owner_lock"]):
            self.save(files["launch"], {"schema": protocol_state.SCHEMA, "state": "starting"})
            self.assertEqual(self.snapshot().crew[0].state, "working")
            self.save(files["launch"], {"schema": protocol_state.SCHEMA, "state": "ready"})
            self.assertEqual(self.snapshot().crew[0].state, "unknown")

    def test_stale_assignment_and_malformed_records_are_ignored(self):
        self.crew("Will", incarnation_id="old", question={"text": "stale?"})
        self.meta["crew"]["broken"] = []
        self.crew("Jack")
        self.protocol["active"]["Jack"] = []
        result = self.snapshot()
        self.assertEqual(len(result.crew), 2)
        self.assertTrue(all(row.state == "unknown" and row.text == "" for row in result.crew))

    def test_background_run_records_are_separate_and_read_only(self):
        self.crew("Anamaria")
        self.crew("Cotton", state="done")
        for name in ("Anamaria", "Cotton"):
            self.meta["crew"][name]["execution"] = "background"
        self.save(self.root / "background/Anamaria-new.json", {"state": "running"})
        result = self.snapshot()
        self.assertEqual(result.crew, ())
        self.assertEqual([r.state for r in result.background], ["running", "done"])
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        panel_state.snapshot(self.session)
        after = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        self.assertEqual(before, after)

    def test_background_end_states_use_only_current_recorded_outcomes(self):
        self.crew("Jack", state="done", outcome="failed")
        self.crew("Will", state="done", outcome="lost")
        self.crew("Cotton")
        self.crew("Anamaria")
        for name in self.meta["crew"]:
            self.meta["crew"][name]["execution"] = "background"
        for stem, run in {
            "Jack-new": {"state": "finished", "outcome": "failed", "at": 98},
            "Cotton-new": {"state": "finished", "outcome": "cancelled", "at": 95},
            "Anamaria-old": {"state": "lost", "at": 80},
        }.items():
            self.save(self.root / f"background/{stem}.json", run)

        with patch.object(panel_state.time, "time", return_value=100):
            result = self.snapshot()
        self.assertEqual(
            {row.name: (row.state, row.age_s) for row in result.background},
            {
                "Jack": ("failed", 2),
                "Will": ("lost", None),
                "Cotton": ("cancelled", 5),
                "Anamaria": ("unknown", None),
            },
        )

    def test_unreachable_native_retains_age_of_last_good_observation(self):
        self.crew("Jack")
        self._live.return_value = {"Jack": "working"}
        with patch.object(panel_state.time, "time", return_value=100):
            self.assertEqual(self.snapshot().crew[0].state, "working")
        self._live.return_value = {}
        with patch.object(panel_state.time, "time", return_value=107):
            result = self.snapshot()
        self.assertEqual(result.crew[0].state, "unknown")
        self.assertEqual(result.crew[0].observed_age_s, 7)
        self.assertIn("seen 7s", "\n".join(row.text for row in panel.render(result, 60, None)))

    def test_partial_totals_are_marked_unknown(self):
        self.crew("Jack")
        self.crew("Will")
        self._usage.side_effect = [{"cost": 0.25, "tokens": 100}, {}]
        result = self.snapshot()
        self.assertTrue(result.cost_unknown)
        self.assertTrue(result.tokens_unknown)
        self.assertIn(
            "$0.25+? · 100+? tok", "\n".join(row.text for row in panel.render(result, 60, None))
        )

    def test_detail_context_uses_last_turn_usage_not_cumulative_tokens(self):
        self.crew("Will")
        self._usage.return_value = {"context": 171000, "limit": 200000, "tokens": 800000}
        result = self.snapshot()
        self.assertEqual((result.crew[0].context, result.crew[0].limit), (171000, 200000))
        self.assertEqual(result.tokens, 800000)

    def test_totals_include_captain_retired_and_dismissed_once(self):
        self.crew("Will")
        self.crew("Jack")
        self.meta["crew"]["Jack"]["status"] = "dismissed"
        for name in ("captain", "Will-old", "Will-new"):
            self.save(self.root / "events" / f"{name}.jsonl", {})
        self.save(self.root / "events/Will-old.usage.json", {})
        self._usage.return_value = {"cost": 0.25, "tokens": 100, "model": "actual", "limit": 200000}
        result = self.snapshot()
        self.assertEqual(result.cost_usd, 1.0)
        self.assertEqual(result.tokens, 400)
        self.assertEqual(len(result.crew), 1)
        self.assertEqual(result.crew[0].model, "actual")
        self.assertFalse(any("%" in row.text for row in panel.render(result, 40, None)))

    def test_known_age_clamps_clock_skew(self):
        self.meta["created_at"] = 80
        self.crew("Will", state="done", done_at=110)
        with patch.object(panel_state.time, "time", return_value=100):
            result = self.snapshot()
        self.assertEqual(result.age_s, 20)
        self.assertEqual(result.crew[0].age_s, 0)

    def test_hook_inactivity_is_not_assignment_completion(self):
        self.crew("Will")
        self._live.return_value = {"Will": "idle"}
        self.save(
            self.root / "events/Will-new.jsonl",
            {"incarnation_id": "new", "hook_event_name": "Stop"},
        )
        self.assertEqual(self.snapshot().crew[0].state, "idle")

    def test_row_age_uses_state_evidence_not_assignment_mail(self):
        for name in ("Will", "Cotton", "Jack", "Gibbs"):
            self.crew(name, created_at=40, messages=[{"id": "mail1", "queued_at": 60}])
            self.save(self.root / f"mail/{name}/mail1.json", {"queued_at": 65})
        self.meta["crew"]["Cotton"]["execution"] = "background"
        self.protocol["assignments"]["Cotton"]["state"] = "done"
        self.save(self.root / "background/Cotton-new.json", {"state": "finished", "at": 98})
        self._live.return_value = {"Will": "working", "Jack": "idle", "Gibbs": "working"}
        events = self.root / "events"
        events.mkdir()
        for name, hooks in {
            "Will": [("UserPromptSubmit", "20"), ("PostToolUse", "30")],
            "Jack": [("Stop", "35")],
            "Gibbs": [("Stop", "38")],  # Live working, but no hook for the new turn yet.
        }.items():
            (events / f"{name}-new.jsonl").write_text(
                "".join(
                    json.dumps(
                        {
                            "incarnation_id": "new",
                            "hook_event_name": hook,
                            "timestamp": f"1970-01-01T00:01:{seconds}+00:00",
                        }
                    )
                    + "\n"
                    for hook, seconds in hooks
                )
            )
        with patch.object(panel_state.time, "time", return_value=100):
            result = self.snapshot()
        self.assertEqual(
            {row.name: (row.state, row.age_s) for row in (*result.crew, *result.background)},
            {
                "Will": ("working", 20),
                "Jack": ("idle", 5),
                "Gibbs": ("working", None),
                "Cotton": ("done", 2),
            },
        )

    def test_ask_grant_and_done_age_comes_from_recorded_transition(self):
        self.crew(
            "Will",
            state="working",
            id="Will",
            created_at=60,
            question=None,
            messages=[],
            notices=[],
        )
        self.snapshot()
        crew = Crew("Will", self.meta["crew"]["Will"], self.session)
        for command, question, expected, at in (
            ("ask", "which width?", "asked", 85),
            ("ask", "grant: make test", "grant", 90),
            ("done", None, "done", 99),
        ):
            with self.subTest(state=expected):
                args = SimpleNamespace(
                    command=command, question=question, report="finished", assignment="Will"
                )
                with (
                    patch.dict(os.environ, {"CAPTAIN_ROLE": "captain"}),
                    patch.object(panel_state.time, "time", return_value=at),
                ):
                    protocol.change(crew, args, self.root)
                with patch.object(panel_state.time, "time", return_value=100):
                    row = panel_state.snapshot(self.session).crew[0]
                self.assertEqual((row.state, row.age_s), (expected, 100 - at))
                if question:
                    with protocol.checkpoint(self.root) as state:
                        state["assignments"]["Will"]["question"] = None


class SidePanelGitTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def repository(self, name):
        root = self.root / name
        root.mkdir()
        self.git(root, "init", "-q")
        self.git(root, "branch", "-M", "main")
        self.git(root, "config", "user.name", "Panel Test")
        self.git(root, "config", "user.email", "panel@example.com")
        (root / "tracked.txt").write_text("one\n")
        self.git(root, "add", "tracked.txt")
        self.git(root, "commit", "-qm", "initial")
        return root

    def git(self, root, *args):
        subprocess.run(
            [str(safe_read.GIT), *args],
            cwd=root,
            check=True,
            capture_output=True,
            text=True,
        )

    def test_panel_git_read_reports_real_repository_changes(self):
        root = self.repository("changes")
        (root / "tracked.txt").write_text("two\nthree\n")

        self.assertEqual(
            panel_state._git(root, 0.5, 60.0),
            ("main", 2, 1, 1, (panel_changes.FileChange("M", "tracked.txt", 2, 1),)),
        )

    def test_panel_git_read_accepts_inert_repository_config(self):
        root = self.repository("inert-config")
        self.git(root, "branch", "-M", "feat/side-panel")
        for key in ("gh-merge-base", "t3-merge-base", "t3-merge-base-ref"):
            self.git(root, "config", f"branch.feat/side-panel.{key}", "refs/heads/main")
        self.git(root, "config", "push.autoSetupRemote", "true")
        (root / "tracked.txt").write_text("two\nthree\n")

        self.assertEqual(panel_state._git(root, 0.5, 60.0)[:4], ("feat/side-panel", 2, 1, 1))

    def test_panel_git_read_rejects_unsafe_repository_config(self):
        root = self.repository("unsafe")
        with (root / ".git/config").open("a") as config_file:
            config_file.write("\n[include]\n\tpath = /tmp/unsafe-panel-config\n")

        self.assertEqual(panel_state._git(root, 0.5, 60.0), UNKNOWN)
        self.assertTrue(panel_state._GIT_ERRORS[str(root)])

    def test_panel_git_read_rejects_linked_common_directory(self):
        root = self.repository("linked")
        other = self.repository("other")
        (root / ".git/commondir").write_text(str(other / ".git") + "\n")

        self.assertEqual(panel_state._git(root, 0.5, 60.0), UNKNOWN)

    def test_panel_git_read_does_not_run_filter_drivers(self):
        root = self.repository("filter")
        marker = self.root / "filter-ran"
        driver = self.root / "filter-driver"
        driver.write_text(f"#!/bin/sh\ntouch {shlex.quote(str(marker))}\ncat\n")
        driver.chmod(0o755)
        self.git(root, "config", "filter.panel.clean", str(driver))
        (root / ".gitattributes").write_text("tracked.txt filter=panel\n")
        (root / "tracked.txt").write_text("changed\n")

        self.assertEqual(panel_state._git(root, 0.5, 60.0), ("main", None, None, None, ()))
        self.assertTrue(panel_state._GIT_ERRORS[str(root)])
        self.assertFalse(marker.exists())

    def test_panel_git_failure_keeps_change_counts_unknown(self):
        self.assertEqual(panel_state._git(self.root / "missing", 0.5, 60.0), UNKNOWN)

    def test_panel_git_metadata_check_reruns_only_after_recheck_interval(self):
        accepted = self.root / "accepted"
        refused = self.root / "refused"
        accepted.mkdir()
        refused.mkdir()
        clean = panel_changes.Changes(0, 0, 0, ())
        with (
            patch.object(panel_state.time, "monotonic", side_effect=[0, 59, 61, 100, 159]),
            patch.object(
                panel_state,
                "git_metadata_and_executable",
                side_effect=[
                    safe_read.GIT,
                    safe_read.GIT,
                    panel_state.runtime.CaptainError("refused"),
                ],
            ) as check_metadata,
            patch.object(panel_changes, "head_label", return_value="main") as head_label,
            patch.object(panel_changes, "read", return_value=clean) as read,
        ):
            for _ in range(3):
                self.assertEqual(panel_state._git(accepted, 0.5, 60.0), ("main", 0, 0, 0, ()))
            self.assertEqual(panel_state._git(refused, 0.5, 60.0), UNKNOWN)
            self.assertEqual(panel_state._git(refused, 0.5, 60.0), UNKNOWN)

        self.assertEqual(
            check_metadata.call_args_list,
            [
                call(accepted.resolve(), 0.5),
                call(accepted.resolve(), 61.5),
                call(refused.resolve(), 100.5),
            ],
        )
        self.assertEqual(head_label.call_count, 3)
        self.assertEqual(read.call_count, 3)
