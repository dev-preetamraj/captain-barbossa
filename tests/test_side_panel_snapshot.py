"""Side panel data is read-only, incarnation scoped, and honest about unknowns."""

import json
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import call, patch

from captain_barbossa.foundation import safe_read
from captain_barbossa.foundation.sessions import Session
from captain_barbossa.foundation.store import lock
from captain_barbossa.transport import protocol_state
from captain_barbossa.workspace import panel, panel_state


class SidePanelSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.meta = {"project": str(self.root / "project"), "crew": {}}
        self.session = Session(self.root, self.meta)
        self.protocol = {"active": {}, "assignments": {}}
        for target, value in (("_live", {}), ("_git", ("main", 3, 1)), ("_usage", {})):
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
            [r.state for r in result.crew], ["grant", "asked", "working", "idle", "done"]
        )
        self.assertEqual([row.text for row in result.crew], [f"task {r.name}" for r in result.crew])

    def test_task_label_takes_precedence_over_raw_task(self):
        self.crew("Jack", label="Panel review")
        self.crew("Gibbs")
        self.crew("Will", label=17)

        self.assertEqual(
            {row.name: row.text for row in self.snapshot().crew},
            {"Jack": "Panel review", "Gibbs": "task Gibbs", "Will": "task Will"},
        )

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
            {"Will": "working", "Jack": "working", "Gibbs": "idle"},
        )

    def test_protocol_owner_turn_drives_status_without_herdr_status(self):
        self.crew("Jack")
        self.meta["crew"]["Jack"]["execution"] = "protocol"
        self._live.return_value = {"Jack": "idle"}
        files = protocol_state.paths(protocol_state.directory(self.session, "Jack", "new"))
        self.save(files["launch"], {"schema": protocol_state.SCHEMA, "state": "ready"})
        with lock(files["owner_lock"]):
            for turn, expected in (("started", "working"), ("completed", "idle")):
                with self.subTest(turn=turn):
                    event = {"kind": "turn", "data": {"state": turn}}
                    protocol_state.append(
                        files["journal"], protocol_state.encode(event), protocol_state.JOURNAL_LIMIT
                    )
                    snapshot = self.snapshot()
                    self.assertEqual(snapshot.crew[0].state, expected)
                    if expected == "working":
                        row = next(row for row in panel.render(snapshot, 40, None) if row.selected)
                        self.assertIn(panel.Span("working", "green"), row.spans)
        self._live.assert_not_called()

    def test_stale_assignment_and_malformed_records_are_ignored(self):
        self.crew("Will", incarnation_id="old", question={"text": "stale?"})
        self.meta["crew"]["broken"] = []
        self.crew("Jack")
        self.protocol["active"]["Jack"] = []
        result = self.snapshot()
        self.assertEqual(len(result.crew), 2)
        self.assertTrue(all(row.state == "idle" and row.text == "" for row in result.crew))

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
        self.crew("Will", created_at=110)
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

    def test_mail_timestamp_and_finished_background_record(self):
        self.crew("Will", messages=[{"id": "mail1"}])
        self.save(self.root / "mail/Will/mail1.json", {"queued_at": 60})
        self.crew("Cotton")
        self.meta["crew"]["Cotton"]["execution"] = "background"
        self.save(self.root / "background/Cotton-new.json", {"state": "finished"})
        with patch.object(panel_state.time, "time", return_value=100):
            result = self.snapshot()
        self.assertEqual(result.crew[0].age_s, 40)
        self.assertEqual(result.background[0].state, "done")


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

        self.assertEqual(panel_state._git(root, 0.5, 60.0), ("main", 2, 1))

    def test_panel_git_read_rejects_unsafe_repository_config(self):
        root = self.repository("unsafe")
        with (root / ".git/config").open("a") as config_file:
            config_file.write("\n[include]\n\tpath = /tmp/unsafe-panel-config\n")

        self.assertEqual(panel_state._git(root, 0.5, 60.0), ("-", None, None))

    def test_panel_git_read_rejects_linked_common_directory(self):
        root = self.repository("linked")
        other = self.repository("other")
        (root / ".git/commondir").write_text(str(other / ".git") + "\n")

        self.assertEqual(panel_state._git(root, 0.5, 60.0), ("-", None, None))

    def test_panel_git_read_does_not_run_filter_drivers(self):
        root = self.repository("filter")
        marker = self.root / "filter-ran"
        driver = self.root / "filter-driver"
        driver.write_text(f"#!/bin/sh\ntouch {shlex.quote(str(marker))}\ncat\n")
        driver.chmod(0o755)
        self.git(root, "config", "filter.panel.clean", str(driver))
        (root / ".gitattributes").write_text("tracked.txt filter=panel\n")
        (root / "tracked.txt").write_text("changed\n")

        self.assertEqual(panel_state._git(root, 0.5, 60.0), ("-", None, None))
        self.assertFalse(marker.exists())

    def test_panel_git_failure_keeps_change_counts_unknown(self):
        self.assertEqual(panel_state._git(self.root / "missing", 0.5, 60.0), ("-", None, None))

    def test_panel_git_check_reruns_only_after_recheck_interval(self):
        accepted = self.root / "accepted"
        refused = self.root / "refused"
        accepted.mkdir()
        refused.mkdir()
        completed = subprocess.CompletedProcess([], 0, "main\n")
        with (
            patch.object(panel_state.time, "monotonic", side_effect=[0, 59, 61, 100, 159]),
            patch.object(
                panel_state,
                "hardened_git",
                side_effect=[
                    safe_read.GIT,
                    safe_read.GIT,
                    panel_state.runtime.CaptainError("refused"),
                ],
            ) as hardened_git,
            patch.object(panel_state.subprocess, "run", return_value=completed) as run,
        ):
            self.assertEqual(panel_state._git(accepted, 0.5, 60.0), ("main", 0, 0))
            self.assertEqual(panel_state._git(accepted, 0.5, 60.0), ("main", 0, 0))
            self.assertEqual(panel_state._git(accepted, 0.5, 60.0), ("main", 0, 0))
            self.assertEqual(panel_state._git(refused, 0.5, 60.0), ("-", None, None))
            self.assertEqual(panel_state._git(refused, 0.5, 60.0), ("-", None, None))

        self.assertEqual(
            hardened_git.call_args_list,
            [
                call(accepted.resolve(), 0.5),
                call(accepted.resolve(), 61.5),
                call(refused.resolve(), 100.5),
            ],
        )
        self.assertEqual(run.call_count, 6)
