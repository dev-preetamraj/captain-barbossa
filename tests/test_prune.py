"""Regression tests for session retention (captain memory prune)."""

import contextlib
import io
import os
import subprocess
import sys
import time
import unittest
from unittest.mock import MagicMock, patch

from captain_barbossa import cli, lifetime, memory
from captain_barbossa.commands import launch
from captain_barbossa.coordination.crew import Crew
from captain_barbossa.foundation import runtime, sessions, store
from captain_barbossa.foundation.runtime import CaptainError
from captain_barbossa.lifecycle import retention
from captain_barbossa.native import native_history
from tests.home_isolation import HERDR, SessionCase

SERVER = {"name": "cb-abc"}


def agent_list(*agents_):
    return {"agents": list(agents_)}


@contextlib.contextmanager
def patched_herdr(**kwargs):
    """One Herdr stub for both session lookup and retention's liveness query."""
    api = MagicMock(**kwargs)
    with patch.object(sessions, "herdr", api), patch.object(retention, "herdr", api):
        yield api


class PruneTests(SessionCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, HERDR))
        self.sessions = store.storage(self.project) / "sessions"

    def make_session(
        self, session_id, age_days, captain_pane=None, crew_pane=None, captain_terminal=None
    ):
        directory = self.sessions / session_id
        directory.mkdir(parents=True)
        meta = {"id": session_id, "project": str(self.project), "workspace": "w1", "crew": {}}
        if crew_pane:
            meta["crew"]["jack"] = {
                "id": "jack",
                "agent": f"c-{session_id[:8]}-jack",
                "pane": crew_pane,
            }
        store.write_json(directory / "session.json", meta)
        if captain_pane:
            captain = {"provider": "claude", "pane": captain_pane}
            if captain_terminal:
                captain["terminal_id"] = captain_terminal
            store.write_json(directory / "captain.json", captain)
        (directory / "crew-jack.sh").write_text("#!/bin/sh\nexec claude\n", encoding="utf-8")
        memory.add_memory(directory / "graph.json", "jack", "report", "done")
        stamp = time.time() - age_days * 86400
        for path in (*directory.rglob("*"), directory):
            os.utime(path, (stamp, stamp))
        return directory

    def test_prunes_stale_sessions_and_keeps_recent_current_and_project_memory(self) -> None:
        stale = self.make_session("a" * 32, 30)
        legacy = stale / "checkpoint-context.json"
        legacy.write_text("obsolete baseline")
        stamp = time.time() - 30 * 86400
        os.utime(legacy, (stamp, stamp))
        os.utime(stale, (stamp, stamp))
        recent = self.make_session("b" * 32, 1)
        current = self.make_session("c" * 32, 30)
        project_graph = store.state_storage(self.project) / "graph.json"
        memory.add_memory(project_graph, "project", "test command", "python -m unittest")
        with patched_herdr(return_value=agent_list()) as api:
            removed = retention.prune_sessions(self.project, current="c" * 32)
        api.assert_called_once_with("agent", "list", timeout=10)
        self.assertEqual(removed, [stale])
        self.assertFalse(stale.exists())
        self.assertTrue(recent.is_dir())
        self.assertTrue(current.is_dir())
        self.assertEqual(
            [(row["source"], row["relation"], row["target"]) for row in memory.rows(project_graph)],
            [("project", "test command", "python -m unittest")],
        )

    def test_prune_retries_dismissed_never_launched_history_before_unresolved_check(self):
        directory = self.make_session("a" * 32, 30)
        current = sessions.Session(directory, store.read_json(directory / "session.json"))
        record = {
            "id": "jack",
            "provider": "codex",
            "incarnation_id": "b" * 32,
            "status": "dismissed",
        }
        current.meta["crew"]["jack"] = record
        store.write_json(directory / "session.json", current.meta)
        crew = Crew("jack", record, current)
        with patch.dict(os.environ, {"CODEX_HOME": str(self.root / "codex")}):
            native_history.prepare(crew, incarnation="b" * 32, project=self.project)
        lifetime.prepare(current, record, ["codex"], {}, self.project)
        self.assertTrue(retention.unresolved(directory))
        stamp = time.time() - 30 * 86400
        for path in (*directory.rglob("*"), directory):
            os.utime(path, (stamp, stamp))
        with (
            patched_herdr(return_value=agent_list()),
            patch.object(native_history.processes, "capture") as run,
        ):
            self.assertEqual(retention.prune_sessions(self.project), [directory])
            run.assert_not_called()

    def test_prune_queries_herdr_once_for_multiple_stale_sessions(self):
        stale = [self.make_session(letter * 32, 30) for letter in ("a", "b")]
        with patched_herdr(return_value=agent_list()) as api:
            self.assertEqual(retention.prune_sessions(self.project), stale)
        api.assert_called_once_with("agent", "list", timeout=10)

    def test_keeps_stale_sessions_that_still_hold_a_live_agent(self):
        by_name = self.make_session("a" * 32, 30, crew_pane="w1:p9")
        by_terminal = self.make_session(
            "b" * 32, 30, captain_pane="w1:p4", captain_terminal="term_live"
        )
        gone = self.make_session("c" * 32, 30, captain_pane="w1:p8", captain_terminal="term_dead")
        live = agent_list(
            # Built the way create_crew names a crew, so prune cannot drift from it.
            {
                "pane_id": "w1:p2",
                "name": sessions.agent_name("a" * 32, "jack"),
                "terminal_id": "term_jack",
            },
            {"pane_id": "w1:p4", "agent": "claude", "terminal_id": "term_live"},
        )
        with patched_herdr(return_value=live):
            removed = retention.prune_sessions(self.project, days=7)
        self.assertEqual(removed, [gone])
        self.assertTrue(by_name.is_dir())
        self.assertTrue(by_terminal.is_dir())

    def test_recycled_captain_pane_id_does_not_keep_a_dead_session_alive(self):
        """Regression: Herdr reassigned pane 'w1:p4' to a new, unrelated terminal.

        Every stale session below recorded captain pane 'w1:p4' from a past captain
        that ran there; only the live terminal_id tells them apart from the current
        occupant.
        """
        recycled_a = self.make_session(
            "a" * 32, 30, captain_pane="w1:p4", captain_terminal="term_old_a"
        )
        recycled_b = self.make_session(
            "b" * 32, 30, captain_pane="w1:p4", captain_terminal="term_old_b"
        )
        no_terminal_recorded = self.make_session("c" * 32, 30, captain_pane="w1:p4")
        live = agent_list({"pane_id": "w1:p4", "agent": "claude", "terminal_id": "term_new"})
        with patched_herdr(return_value=live):
            removed = retention.prune_sessions(self.project, days=7)
        self.assertEqual(removed, [recycled_a, recycled_b, no_terminal_recorded])

    def test_prune_rechecks_session_activity_after_acquiring_the_startup_lock(self):
        resumed = self.make_session("a" * 32, 30)
        real_lock = retention.lock

        @contextlib.contextmanager
        def resumed_before_prune(path, **kwargs):
            if path == resumed / "session.lock":
                sessions.session(self.project, None, resumed.name)
            with real_lock(path, **kwargs):
                yield

        with (
            patch.object(retention, "lock", side_effect=resumed_before_prune) as acquire,
            patched_herdr(return_value=agent_list()),
        ):
            self.assertEqual(retention.prune_sessions(self.project), [])
        acquire.assert_any_call(resumed / "session.lock", timeout=0)
        self.assertTrue(resumed.is_dir())

    def test_unreachable_herdr_skips_pruning_at_any_age(self):
        young = self.make_session("a" * 32, 10)
        old = self.make_session("b" * 32, 20, captain_pane="w1:p4", captain_terminal="term_idle")
        for failure in (
            CaptainError("herdr is not installed"),
            OSError("herdr socket is gone"),
            subprocess.TimeoutExpired("herdr", 10),
        ):
            with self.subTest(failure=failure), patched_herdr(side_effect=failure):
                self.assertEqual(retention.prune_sessions(self.project, days=7), [])
                self.assertTrue(young.is_dir())
                self.assertTrue(old.is_dir())

    def test_malformed_herdr_agent_list_skips_pruning(self):
        stale = self.make_session("a" * 32, 30)
        for response in (
            {},
            {"agents": None},
            {"agents": {}},
            agent_list({}),
            agent_list({"pane_id": "w1:p4"}),
            agent_list({"terminal_id": "", "name": " "}),
            agent_list({"terminal_id": "term_live"}, {"name": []}),
            agent_list(None),
        ):
            with self.subTest(response=response), patched_herdr(return_value=response):
                self.assertEqual(retention.prune_sessions(self.project), [])
                self.assertTrue(stale.is_dir())

    def test_ignores_entries_that_are_not_session_directories(self):
        stray = self.sessions / "not-a-session"
        stray.mkdir(parents=True)
        loose = self.sessions / "graph.json"
        loose.write_text("{}", encoding="utf-8")
        stamp = time.time() - 90 * 86400
        for path in (stray, loose):
            os.utime(path, (stamp, stamp))
        with patched_herdr(return_value=agent_list()):
            self.assertEqual(retention.prune_sessions(self.project), [])
        self.assertTrue(stray.is_dir())
        self.assertTrue(loose.is_file())

    def test_missing_sessions_directory_prunes_nothing(self):
        with patched_herdr() as api:
            self.assertEqual(retention.prune_sessions(self.project), [])
        api.assert_not_called()

    def detached_session(self):
        directory = self.make_session("a" * 32, 365)
        meta = store.read_json(directory / "session.json")
        meta["crew"]["jack"] = {"incarnation_id": "i1", "status": "started", "herdr": SERVER}
        store.write_json(directory / "session.json", meta)
        store.write_json(
            directory / "crew-server.json",
            {"endpoint": SERVER, "exited": True, "workspace": "w9", "generation": "g1"},
        )
        self.enterContext(
            patch.object(retention, "newest_mtime", return_value=time.time() - 365 * 86400)
        )
        return directory

    def test_dead_server_session_deletes_its_server_session_and_is_pruned(self):
        directory = self.detached_session()
        with (
            patched_herdr(return_value=agent_list()),
            patch.object(retention.crew_server, "running", return_value=False) as running,
            patch.object(
                retention.crew_server.runtime, "herdr", return_value={"deleted": True}
            ) as server,
        ):
            self.assertEqual(retention.prune_sessions(self.project), [directory])
        running.assert_called_with(SERVER)
        server.assert_called_once_with(
            "session", "delete", SERVER["name"], "--json", envelope=False
        )
        self.assertFalse(directory.exists())

    def test_running_or_unreachable_server_blocks_pruning(self):
        directory = self.detached_session()
        for status in (
            True,
            CaptainError("unknown status"),
            OSError("unreachable"),
            subprocess.TimeoutExpired("herdr", 5),
        ):
            with (
                self.subTest(status=status),
                patched_herdr(return_value=agent_list()),
                patch.object(retention.crew_server, "running", side_effect=[status]),
            ):
                self.assertEqual(retention.prune_sessions(self.project), [])
                self.assertTrue(directory.exists())

    def test_dead_server_does_not_prune_unresolved_work(self):
        directory = self.detached_session()
        (directory / "lifetimes").mkdir()
        state = {
            "active": {"jack": "x"},
            "assignments": {"x": {"incarnation_id": "i1", "state": "working"}},
        }
        with (
            patched_herdr(return_value=agent_list()),
            patch.object(retention.crew_server, "running", return_value=False),
        ):
            self.assertFalse(retention.unresolved(directory))
            for blocker in (
                patch.object(retention.lifetime, "pending", return_value=True),
                patch.object(retention.native_history, "pending", return_value=True),
                patch.object(
                    retention.results, "inventory", return_value=[{"worktree_id": "orphan"}]
                ),
                patch.object(retention.worktrees, "inventory", return_value=[{"phase": "ready"}]),
            ):
                with blocker:
                    self.assertEqual(retention.prune_sessions(self.project), [])
                    self.assertTrue(directory.exists())
            store.write_json(directory / "protocol.json", state)
            self.assertEqual(retention.prune_sessions(self.project), [])
            self.assertTrue(directory.exists())

    def test_unresolved_work_is_kept_at_any_age_and_dismissed_work_is_not(self):
        assignment = {
            "incarnation_id": "i1",
            "state": "done",
            "pending": None,
            "ack_seq": 1,
            "notices": [{}],
        }
        cases = {
            "a" * 32: ({"status": "started"}, {"state": "working"}),
            "b" * 32: ({"status": "started"}, {"ack_seq": 0}),
            "c" * 32: ({"status": "started"}, {"pending": {"seq": 1}}),
            "d" * 32: ({"status": "dismissed"}, {"state": "working"}),
            "e" * 32: ({"status": "started"}, {}),
        }
        directories = {}
        for session_id, (record, change) in cases.items():
            directory = self.make_session(session_id, 365)
            meta = store.read_json(directory / "session.json")
            meta["crew"]["jack"] = {"incarnation_id": "i1", **record}
            store.write_json(directory / "session.json", meta)
            state = {"active": {"jack": "x"}, "assignments": {"x": {**assignment, **change}}}
            store.write_json(directory / "protocol.json", state)
            stamp = time.time() - 365 * 86400
            for path in (*directory.rglob("*"), directory):
                os.utime(path, (stamp, stamp))
            directories[session_id] = directory
        corrupt = self.make_session("f" * 32, 365)
        (corrupt / "protocol.json").write_text("{", encoding="utf-8")
        os.utime(corrupt, (time.time() - 365 * 86400,) * 2)
        with patched_herdr(return_value=agent_list()):
            removed = retention.prune_sessions(self.project)
        self.assertEqual(sorted(removed), [directories["d" * 32], directories["e" * 32]])
        self.assertTrue(corrupt.is_dir())

    def test_an_assignment_reserved_before_its_roster_entry_is_kept(self):
        orphan = self.make_session("a" * 32, 365)
        assignment = {"incarnation_id": "i1", "state": "working", "pending": None}
        state = {"active": {"jack": "x"}, "assignments": {"x": {**assignment, "notices": []}}}
        store.write_json(orphan / "protocol.json", state)
        os.utime(orphan, (time.time() - 365 * 86400,) * 2)
        os.utime(orphan / "protocol.json", (time.time() - 365 * 86400,) * 2)
        with patched_herdr(return_value=agent_list()):
            self.assertEqual(retention.prune_sessions(self.project), [])
        self.assertTrue(orphan.is_dir())

    def test_prunes_stale_sessions_in_both_the_durable_and_the_legacy_root(self):
        roots = {
            "CAPTAIN_STATE_ROOT": str(self.root / "durable"),
            "CAPTAIN_TEMP_ROOT": str(self.root / "temp"),
        }
        self.enterContext(patch.dict(os.environ, roots))
        self.sessions = store.storage(self.project) / "sessions"
        legacy = self.make_session("a" * 32, 30)
        self.sessions = store.state_storage(self.project) / "sessions"
        durable = self.make_session("b" * 32, 30)
        with patched_herdr(return_value=agent_list()):
            removed = retention.prune_sessions(self.project)
        self.assertEqual(sorted(removed), sorted([legacy, durable]))

    def test_command_reports_what_it_removed_without_an_active_session(self):
        stale = self.make_session("a" * 32, 30)
        self.make_session("b" * 32, 1)
        out = io.StringIO()
        with (
            patch.object(cli, "current_pane", return_value=self.pane),
            patch.object(cli, "active_project", return_value=self.project),
            patched_herdr(return_value=agent_list()),
            contextlib.redirect_stdout(out),
        ):
            self.assertEqual(cli.main(["memory", "prune"]), 0)
        self.assertIn("Pruned 1 session directory:", out.getvalue())
        self.assertIn(str(stale), out.getvalue())
        self.assertFalse(stale.exists())

    def test_command_honors_older_than_and_reports_an_empty_prune(self):
        recent = self.make_session("a" * 32, 3)
        out = io.StringIO()
        with (
            patch.object(cli, "current_pane", return_value=self.pane),
            patch.object(cli, "active_project", return_value=self.project),
            patched_herdr(return_value=agent_list()),
            contextlib.redirect_stdout(out),
        ):
            self.assertEqual(cli.main(["memory", "prune", "--older-than", "5"]), 0)
            self.assertIn("No session memory older than 5.0 days to prune.", out.getvalue())
            self.assertTrue(recent.is_dir())
            self.assertEqual(cli.main(["memory", "prune", "--older-than", "1"]), 0)
        self.assertFalse(recent.exists())

    def test_command_refuses_negative_and_nonfinite_retention_without_deleting(self):
        recent = self.make_session("a" * 32, 1)
        for value in ("-1", "nan", "inf"):
            with (
                self.subTest(value=value),
                patch.object(cli, "current_pane", return_value=self.pane),
                patch.object(cli, "active_project", return_value=self.project),
                patched_herdr(return_value=agent_list()),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                self.assertEqual(cli.main(["memory", "prune", "--older-than", value]), 1)
                self.assertTrue(recent.exists())

    def test_launch_schedules_prune_once_and_never_fails_on_spawn(self):
        stale = self.make_session("a" * 32, 30)
        args = cli.parser().parse_args(["--agent", "claude"])
        with (
            patch.object(runtime, "herdr"),
            patched_herdr(return_value=agent_list()),
            patch.object(launch, "executable", return_value="/bin/claude"),
            patch.object(os, "execvpe") as execute,
            patch.object(sys.stdin, "isatty", return_value=True),
            patch.object(retention.retirement, "retry_history") as retry,
            patch.object(retention.subprocess, "Popen") as spawn,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            launch.launch(args, self.pane, self.project)
        execute.assert_called_once()
        retry.assert_not_called()
        spawn.assert_called_once()
        spawn.return_value.wait.assert_not_called()
        spawn.return_value.communicate.assert_not_called()
        self.assertTrue(stale.exists())
        blocked = self.make_session("b" * 32, 30)
        with (
            patch.object(runtime, "herdr"),
            patch.object(retention.subprocess, "Popen", side_effect=OSError("spawn failed")),
            patch.object(launch, "executable", return_value="/bin/claude"),
            patch.object(os, "execvpe") as execute,
            patch.object(sys.stdin, "isatty", return_value=True),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            launch.launch(args, self.pane, self.project)
        execute.assert_called_once()
        self.assertTrue(blocked.is_dir())

    def test_backfills_a_missing_captain_terminal_id_from_the_captain_pane(self):
        directory = self.make_session("a" * 32, 30, captain_pane="w1:p1")
        sessions.session(self.project, dict(self.pane, terminal_id="term_live"), "a" * 32)
        self.assertEqual(retention.session_terminal_id(directory), "term_live")

        stamp = time.time() - 30 * 86400
        for path in (*directory.rglob("*"), directory):
            os.utime(path, (stamp, stamp))
        live = agent_list({"pane_id": "w1:p1", "agent": "claude", "terminal_id": "term_live"})
        with patched_herdr(return_value=live):
            self.assertEqual(retention.prune_sessions(self.project, days=7), [])
        self.assertTrue(directory.is_dir())

    def test_crew_pane_never_claims_the_captain_terminal_id(self):
        directory = self.make_session("a" * 32, 30, captain_pane="w1:p4")
        crew = dict(self.pane, pane_id="w1:p9", terminal_id="term_crew")
        sessions.session(self.project, crew, "a" * 32)
        self.assertIsNone(retention.session_terminal_id(directory))

    def test_launch_records_captain_terminal_id(self):
        pane = dict(self.pane, terminal_id="term_captain")
        args = cli.parser().parse_args(["--agent", "claude"])
        before = set(self.sessions.iterdir()) if self.sessions.is_dir() else set()
        with (
            patch.object(runtime, "herdr"),
            patched_herdr(return_value=agent_list()),
            patch.object(launch, "executable", return_value="/bin/claude"),
            patch.object(os, "execvpe"),
            patch.object(sys.stdin, "isatty", return_value=True),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            launch.launch(args, pane, self.project)
        (new_session,) = set(self.sessions.iterdir()) - before
        captain = store.read_json(new_session / "captain.json")
        self.assertEqual(captain["terminal_id"], "term_captain")


if __name__ == "__main__":
    unittest.main()
