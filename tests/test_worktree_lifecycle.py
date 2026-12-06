"""Fresh pinned checkouts retain uncertain or unintegrated crew work."""

import json
import os
import signal
import subprocess
import sys
import time
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from captain_barbossa import lifetime
from captain_barbossa.checkout import execution, results, worktrees
from captain_barbossa.foundation import processes, safe_read, sessions, store
from captain_barbossa.foundation.runtime import CaptainError
from captain_barbossa.lifecycle import retirement
from tests.home_isolation import SessionCase, pane_transport
from tests.stubborn_process import alive, stubborn, wait_for_exit


class WorktreeLifecycleTests(SessionCase):
    def setUp(self):
        super().setUp()
        pane_transport(self)
        self.git("init")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        (self.project / "file").write_text("base\n")
        self.git("add", "file")
        self.git("commit", "-m", "base")
        sid = uuid.uuid4().hex
        directory = store.state_storage(self.project) / "sessions" / sid
        directory.mkdir(parents=True)
        self.session = sessions.Session(directory, {"id": sid, "project": str(self.project)})
        # The Linux sweep fails closed on any unreadable same-user /proc entry; CI hosts
        # have such unrelated processes, so a test sweeps only the processes it started.
        self.swept = set()
        listing = lifetime._pids
        sweep = patch.object(
            lifetime,
            "_pids",
            side_effect=lambda: [e for e in listing() if int(e.name) in self.swept],
        )
        sweep.start()
        self.addCleanup(sweep.stop)

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.project, stderr=subprocess.DEVNULL)

    def reserve(self):
        return worktrees.reserve(self.session, "Elizabeth", uuid.uuid4().hex, uuid.uuid4().hex)

    def verified_lifetime(self):
        verifier = patch("captain_barbossa.lifetime.check", return_value=SimpleNamespace(ok=True))
        check = verifier.start()
        self.addCleanup(verifier.stop)
        return check

    def test_worktree_git_uses_shared_hardened_environment_and_flags(self):
        with patch.object(
            processes, "capture", return_value=SimpleNamespace(returncode=0, stdout=b"ok")
        ) as run:
            self.assertEqual(worktrees.git(self.project, "status"), b"ok")
        self.assertEqual(run.call_args.args[1], [*safe_read.git_command(safe_read.GIT), "status"])
        self.assertEqual(run.call_args.kwargs["env"], safe_read.git_environment())
        for name in ("alternates", "http-alternates"):
            self.assertTrue(safe_read.unsupported_git_metadata(Path(".git") / name))
        self.assertFalse(safe_read.unsupported_git_metadata(Path(".git/config.worktree")))
        self.assertFalse(safe_read.unsupported_git_metadata(Path(".git/objects/pack/a.promisor")))
        self.assertTrue(safe_read.unsupported_git_metadata(Path(".git/commondir")))
        self.assertFalse(safe_read.unsupported_git_metadata(Path(".git/worktrees/crew/gitdir")))

    def test_active_project_accepts_only_launch_bound_registered_worktree(self):
        record = worktrees.create(self.session, self.reserve()["id"])
        self.session.meta["crew"] = {"Elizabeth": {**record, "worktree_id": record["id"]}}
        store.write_json(self.session.directory / "session.json", self.session.meta)
        root = Path(record["execution_root"])
        nested = root / "nested"
        nested.mkdir()
        env = {
            "CAPTAIN_PROJECT": str(self.project),
            "CAPTAIN_SESSION": self.session.meta["id"],
            "CAPTAIN_CREW": "Elizabeth",
            "CAPTAIN_WORKTREE_ID": record["id"],
            "CAPTAIN_INCARNATION": record["incarnation_id"],
            "CAPTAIN_ASSIGNMENT": record["assignment_id"],
        }
        with patch.dict(os.environ, env), patch.object(Path, "cwd", return_value=nested):
            self.assertEqual(execution.active_project(), self.project)
            with patch.dict(os.environ, {"CAPTAIN_ASSIGNMENT": uuid.uuid4().hex}):
                with self.assertRaisesRegex(CaptainError, "worktree-identity"):
                    execution.active_project()
            with patch.object(Path, "cwd", return_value=self.root):
                with self.assertRaisesRegex(CaptainError, "outside the active"):
                    execution.active_project()
            with patch.dict(os.environ, {"CAPTAIN_WORKTREE_ID": ""}):
                with self.assertRaisesRegex(CaptainError, "outside the active"):
                    execution.active_project()

    def test_pins_exact_commit_without_copying_dirty_inputs(self):
        record = self.reserve()
        with self.assertRaises(CaptainError):
            worktrees.read(self.session, record["id"])
        (self.project / "file").write_text("new head\n")
        self.git("commit", "-am", "advance")
        (self.project / "dirty").write_text("private")
        created = worktrees.create(self.session, record["id"])
        root = Path(created["execution_root"])
        self.assertEqual((root / "file").read_text(), "base\n")
        self.assertFalse((root / "dirty").exists())
        self.assertEqual(
            worktrees.git(root, "rev-parse", "HEAD").decode().strip(), record["base_oid"]
        )
        self.assertEqual(worktrees.git(root, "branch", "--show-current"), b"")
        second = worktrees.create(self.session, self.reserve()["id"])
        self.assertNotEqual(second["execution_root"], created["execution_root"])

    def test_creation_failure_keeps_intent(self):
        record = self.reserve()
        with patch.object(worktrees, "git", side_effect=CaptainError("interrupted")):
            with self.assertRaises(CaptainError):
                worktrees.create(self.session, record["id"])
        retained = worktrees.read(self.session, record["id"], validate=False)
        self.assertEqual(retained["phase"], "creating")
        self.assertIn("interrupted", retained["failure_reason"])

    def test_validation_pointer_reads_refuse_nonregular_and_oversized_files(self):
        record = worktrees.create(self.session, self.reserve()["id"])
        paths = [
            Path(record["execution_root"]) / ".git",
            Path(record["worktree_git_dir"]) / "gitdir",
            Path(record["worktree_git_dir"]) / "commondir",
        ]
        for pointer in paths:
            original = pointer.read_bytes()
            for kind in ("fifo", "symlink", "directory", "oversized"):
                with self.subTest(pointer=pointer.name, kind=kind):
                    pointer.unlink()
                    if kind == "fifo":
                        os.mkfifo(pointer)
                    elif kind == "symlink":
                        pointer.symlink_to(self.project / "file")
                    elif kind == "directory":
                        pointer.mkdir()
                    else:
                        pointer.write_bytes(b"x" * 4097)
                    try:
                        with self.assertRaises(CaptainError):
                            worktrees.validate_registration(record)
                    finally:
                        if kind == "directory":
                            pointer.rmdir()
                        else:
                            pointer.unlink()
                        pointer.write_bytes(original)

    def test_validation_rejects_expired_calls_but_has_no_metadata_entry_cap(self):
        record = worktrees.create(self.session, self.reserve()["id"])
        with self.assertRaises(CaptainError):
            worktrees.read(self.session, record["id"], deadline=time.monotonic() - 1)
        with patch("captain_barbossa.foundation.safe_read.MAX_ENTRIES", 1):
            worktrees.validate_registration(record)
        with patch.object(worktrees, "git", side_effect=AssertionError("validation invoked Git")):
            worktrees.validate_registration(record)

    def test_oversized_or_fifo_identity_record_fails_closed(self):
        record = self.reserve()
        path = worktrees.record_path(self.session, record["id"])
        path.write_bytes(b" " * 65537)
        with self.assertRaises(CaptainError):
            worktrees.read(self.session, record["id"], validate=False)
        path.unlink()
        os.mkfifo(path)
        with self.assertRaises(CaptainError):
            worktrees.read(self.session, record["id"], validate=False)

    def test_creation_does_not_execute_checkout_hooks(self):
        hook = self.project / ".git/hooks/post-checkout"
        hook.write_text("#!/bin/sh\nexit 77\n")
        hook.chmod(0o755)
        record = worktrees.create(self.session, self.reserve()["id"])
        self.assertEqual(record["phase"], "ready")

    def test_unknown_special_file_blocks_even_explicit_discard_cleanup(self):
        self.verified_lifetime()
        record = worktrees.create(self.session, self.reserve()["id"])
        os.mkfifo(Path(record["execution_root"]) / "pipe")
        manifest = results.collect(self.session, record["id"], ["."])
        self.assertTrue(manifest["unresolved"])
        results.discard(self.session, manifest["id"], "discard requested")
        with self.assertRaises(CaptainError):
            retirement.dispose(self.session, record["id"])

    def test_collection_validates_the_linked_checkouts_worktree_config(self):
        record = worktrees.create(self.session, self.reserve()["id"])
        root = Path(record["execution_root"])
        marker = root.parent / "filter-ran"
        self.git("config", "extensions.worktreeConfig", "true")
        (Path(record["worktree_git_dir"]) / "config.worktree").write_text(
            f'[filter "x"]\nclean = "touch \'{marker}\'; cat"\n'
        )
        (root / ".gitattributes").write_text("file filter=x\n")
        (root / "file").write_text("BASE\n")
        worktrees.validate_repository(self.project)
        with self.assertRaisesRegex(CaptainError, "unsupported section: filter"):
            results.collect(self.session, record["id"], ["."])
        self.assertFalse(marker.exists())

    def test_rejects_stale_record_and_forged_reciprocal_pointer(self):
        record = worktrees.create(self.session, self.reserve()["id"])
        pointer = Path(record["worktree_git_dir"]) / "gitdir"
        pointer.write_text(str(self.project / ".git"))
        with self.assertRaises(CaptainError):
            worktrees.read(self.session, record["id"])
        record["assignment_id"] = "invalid"
        store.write_json(worktrees.record_path(self.session, record["id"]), record)
        with self.assertRaises(CaptainError):
            worktrees.read(self.session, record["id"], validate=False)

    def test_provisional_results_cannot_authorize_cleanup(self):
        record = worktrees.create(self.session, self.reserve()["id"])
        results.collect(self.session, record["id"], ["."])
        with self.assertRaises(CaptainError):
            retirement.dispose(self.session, record["id"])
        self.assertTrue(Path(record["execution_root"]).exists())

    def test_empty_final_result_can_be_removed_and_journal_is_retained(self):
        check = self.verified_lifetime()
        record = worktrees.create(self.session, self.reserve()["id"])
        manifest = results.collect(self.session, record["id"], ["."])
        removed = retirement.dispose(self.session, record["id"])
        self.assertEqual(removed["phase"], "removed")
        self.assertFalse(Path(record["execution_root"]).exists())
        self.assertEqual(results.read(self.session, manifest["id"]), manifest)
        self.assertEqual(worktrees.inventory(self.session)[0]["phase"], "removed")
        self.assertGreaterEqual(check.call_count, 2)
        self.assertEqual(
            check.call_args.kwargs,
            {
                "crew_id": record["crew_id"],
                "incarnation_id": record["incarnation_id"],
                "root": record["execution_root"],
                "worktree": record["id"],
            },
        )

    def test_missing_lifetime_does_not_finalize_collection(self):
        record = worktrees.create(self.session, self.reserve()["id"])
        manifest = results.collect(self.session, record["id"], ["."])
        self.assertTrue(manifest["provisional"])

    def test_disposal_rechecks_authoritative_lifetime_after_collection(self):
        check = self.verified_lifetime()
        record = worktrees.create(self.session, self.reserve()["id"])
        manifest = results.collect(self.session, record["id"], ["."])
        self.assertFalse(manifest["provisional"])
        check.return_value = SimpleNamespace(ok=False)
        with self.assertRaises(CaptainError):
            retirement.dispose(self.session, record["id"])
        self.assertTrue(Path(record["execution_root"]).exists())

    def test_post_collection_edit_blocks_cleanup_even_after_discard(self):
        self.verified_lifetime()
        record = worktrees.create(self.session, self.reserve()["id"])
        manifest = results.collect(self.session, record["id"], ["."])
        results.discard(self.session, manifest["id"], "user explicitly discarded")
        (Path(record["execution_root"]) / "new").write_text("later")
        with self.assertRaises(CaptainError):
            retirement.dispose(self.session, record["id"])

    def test_interrupted_remove_is_reconciled_without_repeating_deletion(self):
        self.verified_lifetime()
        record = worktrees.create(self.session, self.reserve()["id"])
        results.collect(self.session, record["id"], ["."])
        original = worktrees.durable

        def interrupt(path, value):
            if value.get("phase") == "removed":
                raise OSError("crash after git remove")
            original(path, value)

        with patch.object(worktrees, "durable", side_effect=interrupt):
            with self.assertRaises(OSError):
                retirement.dispose(self.session, record["id"])
        self.assertEqual(
            worktrees.read(self.session, record["id"], validate=False)["phase"], "removing"
        )
        self.assertEqual(retirement.dispose(self.session, record["id"])["phase"], "removed")

    def test_dismissal_keeps_settled_final_result_and_cleans_up(self):
        self.verified_lifetime()
        for settle in ("apply", "discard"):
            with self.subTest(settle=settle):
                record = worktrees.create(self.session, self.reserve()["id"])
                (Path(record["execution_root"]) / settle).write_text("crew work\n")
                manifest = results.collect(self.session, record["id"], ["."])
                self.assertFalse(manifest["provisional"])
                if settle == "apply":
                    results.apply(self.session, manifest["id"])
                else:
                    results.discard(self.session, manifest["id"], "user discarded")
                crew = SimpleNamespace(
                    is_background=False,
                    is_protocol=False,
                    session=self.session,
                    record={"lifetime_id": record["incarnation_id"], "worktree_id": record["id"]},
                )
                with (
                    patch.object(
                        retirement,
                        "stop",
                        return_value=retirement.lifetime.Verdict(True, "stopped"),
                    ),
                    patch.object(retirement.native_history, "cleanup", return_value={}),
                    patch.object(
                        retirement.protocol, "active_assignment", return_value={"paths": ["."]}
                    ),
                ):
                    state = retirement.retire(crew)
                self.assertEqual(state["result_id"], manifest["id"])
                self.assertEqual(state["worktree"], "removed")
                collected = [
                    item["id"]
                    for item in results.inventory(self.session)
                    if item["worktree_id"] == record["id"]
                ]
                self.assertEqual(collected, [manifest["id"]])
                self.assertFalse(Path(record["execution_root"]).exists())

    def test_server_cleanup_failure_preserves_result_and_history(self):
        self.verified_lifetime()
        record = worktrees.create(self.session, self.reserve()["id"])
        crew = SimpleNamespace(
            is_background=False,
            is_protocol=False,
            crew_id="Elizabeth",
            session=self.session,
            record={
                "lifetime_id": record["incarnation_id"],
                "worktree_id": record["id"],
                "herdr": "crew-server",
            },
        )
        history = {"state": "complete"}
        with (
            patch.object(retirement, "stop", return_value=lifetime.Verdict(True, "stopped")),
            patch.object(retirement.native_history, "cleanup", return_value=history),
            patch.object(retirement.protocol, "active_assignment", return_value={"paths": ["."]}),
            patch.object(retirement.crew_server, "finish", side_effect=CaptainError("stop failed")),
        ):
            state = retirement.retire(crew)
        self.assertEqual(state["lifetime"], {"ok": True, "reason": "stopped"})
        self.assertEqual(state["history"], history)
        self.assertEqual(state["worktree"], "removed")
        self.assertEqual(
            results.read(self.session, state["result_id"])["worktree_id"], record["id"]
        )
        self.assertEqual(state["server"], {"ok": False, "reason": "stop failed"})
        self.assertFalse(Path(record["execution_root"]).exists())

    def retire(self, record):
        crew = SimpleNamespace(
            is_background=False,
            is_protocol=False,
            session=self.session,
            record={"lifetime_id": record["incarnation_id"], "worktree_id": record["id"]},
        )
        with (
            patch.object(retirement, "stop", return_value=retirement.lifetime.Verdict(True, "ok")),
            patch.object(retirement.native_history, "cleanup", return_value={}),
            patch.object(retirement.protocol, "active_assignment", return_value={"paths": ["."]}),
        ):
            return retirement.retire(crew)

    def test_process_working_inside_worktree_retains_it_alive(self):
        self.verified_lifetime()
        record = worktrees.create(self.session, self.reserve()["id"])
        results.collect(self.session, record["id"], ["."])
        holder = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"], cwd=record["execution_root"]
        )
        self.addCleanup(holder.wait)
        self.addCleanup(holder.kill)
        self.swept.add(holder.pid)
        state = self.retire(record)
        self.assertIn(str(holder.pid), state["worktree"])
        self.assertTrue(state["worktree"].startswith("retained:"))
        self.assertIsNone(holder.poll())
        self.assertTrue(Path(record["execution_root"]).exists())
        with patch.object(retirement.lifetime, "cwd_holders", side_effect=CaptainError("no lsof")):
            self.assertEqual(self.retire(record)["worktree"], "retained: no lsof")

    def test_timed_out_worktree_remove_reaps_its_group_and_stays_retryable(self):
        self.verified_lifetime()
        record = worktrees.create(self.session, self.reserve()["id"])
        results.collect(self.session, record["id"], ["."])
        stub, evidence = self.root / "git", self.root / "evidence.json"
        stubborn(
            stub,
            evidence,
            preamble=f"if 'remove' not in sys.argv: os.execv({str(safe_read.GIT)!r}, sys.argv)\n",
        )
        capture = processes.capture

        def shortened(root, command, **kwargs):
            return capture(
                root, command, **{**kwargs, "timeout": 2} if "remove" in command else kwargs
            )

        with (
            patch.dict(os.environ, {"CAPTAIN_INHERITED": "1"}),
            patch.object(safe_read, "GIT", stub),
            patch.object(processes, "GROUP_TERMINATE_TIMEOUT", 0.1),
            patch.object(processes, "capture", side_effect=shortened),
            self.assertRaisesRegex(CaptainError, "Worktree Git failed"),
        ):
            retirement.dispose(self.session, record["id"])
        pid, child, environment = json.loads(evidence.read_text())

        self.addCleanup(lambda: [os.kill(p, signal.SIGKILL) for p in (pid, child) if alive(p)])
        self.assertFalse(wait_for_exit([pid, child]))
        self.assertNotIn("CAPTAIN_INHERITED", environment)
        self.assertEqual(environment["PATH"], safe_read.git_environment()["PATH"])
        self.assertEqual(
            worktrees.read(self.session, record["id"], validate=False)["phase"], "removing"
        )
        self.assertEqual(retirement.dispose(self.session, record["id"])["phase"], "removed")

    def test_leftover_after_removal_is_a_failure_not_clean_removal(self):
        self.verified_lifetime()
        record = worktrees.create(self.session, self.reserve()["id"])
        results.collect(self.session, record["id"], ["."])
        git = worktrees.git

        def remove_nothing(root, *args):
            return b"" if args[:2] == ("worktree", "remove") else git(root, *args)

        with patch.object(worktrees, "git", side_effect=remove_nothing):
            state = self.retire(record)
        self.assertIn("removal incomplete", state["worktree"])
        self.assertEqual(
            worktrees.read(self.session, record["id"], validate=False)["phase"], "removing"
        )


if __name__ == "__main__":
    unittest.main()
