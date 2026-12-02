"""Regression tests for the state/temp root split (durable project-scope memory)."""

import contextlib
import hashlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from captain_barbossa import cli, memory
from captain_barbossa.foundation import sessions, store
from captain_barbossa.foundation.runtime import CaptainError


class MemoryRootTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.project = self.root / "project"
        self.project.mkdir()
        self.home = self.root / "home"
        self.home.mkdir()
        self.pane = {"workspace_id": "w1", "tab_id": "w1:t1", "pane_id": "w1:p1"}

    def clean_env(self, **extra):
        return patch.dict(os.environ, {"HOME": str(self.home), **extra}, clear=True)

    def test_state_and_temp_roots_differ_by_default(self):
        with self.clean_env():
            state = store.state_root()
            temp = store.temp_root()
        self.assertEqual(state, self.home / ".local" / "state" / "captain-barbossa")
        self.assertEqual(temp, Path(tempfile.gettempdir()) / f"captain-barbossa-{os.getuid()}")
        self.assertNotEqual(state, temp)

    def test_xdg_state_home_overrides_default_state_root_only(self):
        xdg = self.root / "xdg-state"
        with self.clean_env(XDG_STATE_HOME=str(xdg)):
            self.assertEqual(store.state_root(), xdg / "captain-barbossa")
            self.assertEqual(
                store.temp_root(), Path(tempfile.gettempdir()) / f"captain-barbossa-{os.getuid()}"
            )

    def test_captain_memory_root_overrides_both_roots(self):
        override = self.root / "override"
        with self.clean_env(CAPTAIN_MEMORY_ROOT=str(override)):
            self.assertEqual(store.state_root(), override)
            self.assertEqual(store.temp_root(), override)

    def test_warns_once_when_the_state_root_sits_inside_os_temp(self):
        stderr = io.StringIO()
        with (
            self.clean_env(CAPTAIN_STATE_ROOT=str(Path(tempfile.gettempdir()) / "captain-test")),
            patch.object(store, "_warned_temp_state_root", False),
            contextlib.redirect_stderr(stderr),
        ):
            store.state_root()
            store.state_root()
        self.assertEqual(stderr.getvalue().count("inside the OS temp directory"), 1)

        quiet = io.StringIO()
        with (
            self.clean_env(),
            # This test's HOME is itself under the OS temp dir; move the temp dir away
            # so the default state root is genuinely outside it on every platform.
            patch.object(tempfile, "gettempdir", return_value=str(self.root / "elsewhere")),
            patch.object(store, "_warned_temp_state_root", False),
            contextlib.redirect_stderr(quiet),
        ):
            store.state_root()
        self.assertEqual(quiet.getvalue(), "")

    def test_session_migrates_a_legacy_project_graph_out_of_the_temp_root(self):
        env = {
            "CAPTAIN_TEMP_ROOT": str(self.root / "temp"),
            "CAPTAIN_STATE_ROOT": str(self.root / "state"),
        }
        with self.clean_env(**env):
            legacy = store.storage(self.project) / "graph.json"
            memory.add_memory(legacy, "project", "uses", "Python")
            _, meta = sessions.session(self.project, self.pane, create=True)
            migrated = store.state_storage(self.project) / "graph.json"
            self.assertIn("Python", migrated.read_text())
            self.assertEqual(migrated.stat().st_mode & 0o777, 0o600)

            # a state root that already holds a graph is never overwritten
            memory.add_memory(migrated, "project", "runs", "unittest")
            memory.add_memory(legacy, "project", "uses", "Rust")
            sessions.session(self.project, self.pane, meta["id"])
            text = migrated.read_text()
        self.assertIn("unittest", text)
        self.assertNotIn("Rust", text)

    def test_interrupted_project_graph_migration_retries_from_legacy_bytes(self):
        with self.clean_env(
            CAPTAIN_TEMP_ROOT=str(self.root / "temp"), CAPTAIN_STATE_ROOT=str(self.root / "state")
        ):
            legacy = store.storage(self.project) / "graph.json"
            durable = store.state_storage(self.project) / "graph.json"
            store.write_json(legacy, {"fact": "長" * 4096})
            script = """
import errno, resource, signal, sys
from pathlib import Path
from captain_barbossa.foundation.sessions import migrate_project_graph

signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
resource.setrlimit(resource.RLIMIT_FSIZE, (512, 512))
try:
    migrate_project_graph(Path(sys.argv[1]))
except OSError as error:
    if error.errno != errno.EFBIG:
        raise
else:
    raise AssertionError("migration did not hit the file size limit")
"""
            subprocess.run([sys.executable, "-c", script, str(self.project)], check=True, timeout=5)
            self.assertFalse(durable.exists())
            self.assertEqual(list(durable.parent.iterdir()), [durable.parent / "graph.lock"])
            sessions.migrate_project_graph(self.project)
            self.assertEqual(durable.read_bytes(), legacy.read_bytes())
            self.assertEqual(durable.stat().st_mode & 0o777, 0o600)

    def test_new_sessions_are_durable_and_legacy_temp_sessions_open_in_place(self):
        env = {
            "CAPTAIN_TEMP_ROOT": str(self.root / "temp"),
            "CAPTAIN_STATE_ROOT": str(self.root / "state"),
        }
        with self.clean_env(**env):
            fresh, meta = sessions.session(self.project, self.pane, create=True)
            durable = store.state_storage(self.project) / "sessions"
            self.assertEqual(fresh.parent, durable)
            self.assertTrue(sessions.is_durable(fresh, self.project))
            legacy = store.storage(self.project) / "sessions" / ("a" * 32)
            legacy.mkdir(parents=True)
            store.write_json(legacy / "session.json", {**meta, "id": "a" * 32})
            # Opened where it was made, never copied or moved into the durable root.
            self.assertEqual(sessions.read_session(self.project, "a" * 32).directory, legacy)
            self.assertEqual(sessions.session(self.project, self.pane, "a" * 32)[0], legacy)
            self.assertFalse((durable / ("a" * 32)).exists())
            self.assertFalse(sessions.is_durable(legacy, self.project))
            self.assertEqual(
                sorted(sessions.session_directories(self.project)), sorted([fresh, legacy])
            )
            copy = durable / ("a" * 32)
            copy.mkdir()
            store.write_json(copy / "session.json", {**meta, "id": "a" * 32})
            with self.assertRaisesRegex(CaptainError, r"\[duplicate-session\]"):
                sessions.read_session(self.project, "a" * 32)

    def test_state_storage_rejects_root_inside_project(self):
        with self.clean_env(CAPTAIN_MEMORY_ROOT=str(self.project / ".memory")):
            with self.assertRaisesRegex(CaptainError, "outside the project"):
                store.state_storage(self.project)

    def test_project_scope_memory_lands_in_state_root_by_default(self):
        with self.clean_env():
            directory, meta = sessions.session(self.project, self.pane, create=True)
            with contextlib.redirect_stdout(io.StringIO()):
                args = cli.parser().parse_args(
                    [
                        "--session",
                        meta["id"],
                        "memory",
                        "add",
                        "project",
                        "uses",
                        "Python",
                        "--scope",
                        "project",
                    ]
                )
                memory.memory(args, self.pane, self.project)
                args = cli.parser().parse_args(
                    ["--session", meta["id"], "memory", "add", "task", "has", "secret"]
                )
                memory.memory(args, self.pane, self.project)

            state_graph = store.state_storage(self.project) / "graph.json"
            self.assertTrue(state_graph.exists())
            self.assertNotIn("secret", state_graph.read_text())
            self.assertNotIn("Python", (directory / "graph.json").read_text())

            with contextlib.redirect_stdout(io.StringIO()) as output:
                args = cli.parser().parse_args(["--session", meta["id"], "memory", "show"])
                memory.memory(args, self.pane, self.project)
        lines = output.getvalue().splitlines()
        self.assertIn('[project] ["project", "uses", "Python"]', lines)
        self.assertIn('[session] ["task", "has", "secret"]', lines)

    def test_project_memory_is_found_when_reopening_a_session(self):
        with self.clean_env():
            directory, meta = sessions.session(self.project, self.pane, create=True)
            memory.add_memory(
                store.state_storage(self.project) / "graph.json", "project", "uses", "Python"
            )
            graph = memory.read_scoped_graphs(directory, self.project)["project"]
            self.assertEqual(len(graph["links"]), 1)

            other_directory, _ = sessions.session(self.project, self.pane, meta["id"])
            graph = memory.read_scoped_graphs(other_directory, self.project)["project"]
        self.assertEqual(len(graph["links"]), 1)

    def legacy_graph(self, mode=0o700, root_mode=0o700):
        legacy = self.root / "legacy"
        legacy.mkdir()
        namespace = legacy / hashlib.sha256(os.fsencode(self.project)).hexdigest()
        namespace.mkdir()
        (namespace / "graph.json").write_text('{"nodes":[],"links":[]}', encoding="utf-8")
        namespace.chmod(mode)
        legacy.chmod(root_mode)
        return legacy, namespace

    def read_project(self, legacy):
        durable = self.root / "durable"
        with self.clean_env(CAPTAIN_STATE_ROOT=str(durable), CAPTAIN_TEMP_ROOT=str(legacy)):
            return memory.read_scoped_graphs(None, self.project, "project")

    def test_safe_legacy_root_is_read_and_missing_roots_are_empty(self):
        legacy, _ = self.legacy_graph()
        self.assertEqual(self.read_project(legacy)["project"]["nodes"], [])
        graphs = self.read_project(self.root / "absent")
        self.assertEqual(graphs["project"], memory.empty_graph())

    def test_read_rejects_foreign_owned_legacy_dirs_without_side_effects(self):
        legacy, namespace = self.legacy_graph()
        for bad in (legacy, namespace):
            with (
                self.subTest(bad=bad.name),
                patch.object(store.os, "getuid", return_value=os.getuid() + 1),
                self.assertRaisesRegex(CaptainError, "another user"),
            ):
                self.read_project(legacy)

    def test_read_rejects_writable_legacy_dirs_and_does_not_chmod(self):
        for root_mode, mode in ((0o777, 0o700), (0o700, 0o770), (0o700, 0o707)):
            with self.subTest(root=oct(root_mode), ns=oct(mode)):
                legacy, namespace = self.legacy_graph(mode, root_mode)
                try:
                    with self.assertRaisesRegex(CaptainError, "writable by others"):
                        self.read_project(legacy)
                    self.assertEqual(legacy.stat().st_mode & 0o777, root_mode)
                    self.assertEqual(namespace.stat().st_mode & 0o777, mode)
                finally:
                    legacy.chmod(0o700)
                    namespace.chmod(0o700)
                    shutil.rmtree(legacy)

    def test_read_rejects_symlinked_legacy_namespace(self):
        legacy, namespace = self.legacy_graph()
        target = self.root / "elsewhere"
        namespace.rename(target)
        namespace.symlink_to(target)
        with self.assertRaisesRegex(CaptainError, "symlink"):
            self.read_project(legacy)


if __name__ == "__main__":
    unittest.main()
