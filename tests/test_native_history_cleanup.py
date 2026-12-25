import json
import os
import shutil
import signal
import subprocess
import tempfile
import threading
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from home_isolation import SessionCase
from stubborn_process import alive, stubborn, wait_for_exit

from captain_barbossa import lifetime
from captain_barbossa.coordination.crew import Crew
from captain_barbossa.foundation import processes, sessions, store
from captain_barbossa.foundation.runtime import CaptainError
from captain_barbossa.lifecycle import retirement
from captain_barbossa.native import codex_history, native_history, pi_history, usage
from captain_barbossa.native.instructions import hook_command
from captain_barbossa.transport import protocol_state


class NativeHistoryCleanupTests(unittest.TestCase):
    def setUp(self):
        self.zstd = shutil.which("zstd")
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.session = SimpleNamespace(directory=self.root / "session")
        self.session.directory.mkdir()
        self.session.events = lambda name: self.session.directory / "events" / f"{name}.jsonl"
        self.incarnation = uuid.uuid4().hex
        self.crew = Crew(
            "jack", {"provider": "codex", "incarnation_id": self.incarnation}, self.session
        )
        self.addCleanup(patch.stopall)
        patch("pathlib.Path.home", return_value=self.home).start()
        patch.dict(
            "os.environ",
            {
                "CODEX_HOME": str(self.home / ".codex"),
                "CLAUDE_CONFIG_DIR": str(self.home / ".claude"),
                "GROK_HOME": str(self.home / ".grok"),
            },
        ).start()
        patch.object(native_history.shutil, "which", return_value="/mock/native").start()
        patch.object(usage, "_prices", return_value={}).start()
        self.lifetime_check = patch.object(
            lifetime, "check", return_value=lifetime.Verdict(True, "stopped")
        ).start()
        self.lifetime_read = patch.object(
            lifetime, "read", return_value={"argv": ["/mock/native", "exec", "--ephemeral", "task"]}
        ).start()

    def prepare(self, provider="codex", background=False):
        self.crew.record["provider"] = provider
        return native_history.prepare(
            self.crew, incarnation=self.incarnation, project=self.root, background=background
        )

    def record(self):
        return store.read_json(native_history._path(self.crew))

    def observe(self, session_id=None, **extra):
        session_id = session_id or str(uuid.uuid4())
        native_history.observe(
            self.crew,
            {
                "hook_event_name": "SessionStart",
                "incarnation_id": self.incarnation,
                "session_id": session_id,
                **extra,
            },
        )
        return session_id

    def test_prelaunch_policy_is_crew_only_and_does_not_replace_native_home(self):
        policy = self.prepare()
        self.assertEqual(policy["argv"], ["-c", 'history.persistence="none"'])
        self.assertEqual(policy["env"]["CODEX_HOME"], str(self.home / ".codex"))
        self.assertEqual(self.record()["state"], "pending")
        self.assertTrue(native_history.pending(self.session.directory))
        with self.assertRaises(CaptainError):
            self.prepare()
        self.crew.crew_id = "captain"
        with self.assertRaises(CaptainError):
            self.prepare()

    def test_brief_hook_history_lock_contention_still_completes_cleanup(self):
        self.prepare()
        self.observe()
        blocked = threading.Event()
        results = []
        original_flock = store.fcntl.flock

        def flock(fd, flags):
            try:
                return original_flock(fd, flags)
            except BlockingIOError:
                blocked.set()
                raise

        def cleanup():
            results.append(native_history.cleanup(self.crew))

        with (
            patch.object(store.fcntl, "flock", side_effect=flock),
            patch.object(processes, "capture", return_value=SimpleNamespace(returncode=0)),
        ):
            thread = threading.Thread(target=cleanup, daemon=True)
            try:
                with store.lock(native_history._path(self.crew).parent / "history.lock"):
                    thread.start()
                    self.assertTrue(blocked.wait(2), "cleanup did not reach the hook lock")
            finally:
                thread.join(7)
            self.assertFalse(thread.is_alive())
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["state"], "complete")

    def test_contended_history_lock_returns_pending_without_rewriting_manifest(self):
        self.prepare()
        before = self.record()
        with store.lock(native_history._path(self.crew).parent / "history.lock"):
            self.assertEqual(
                native_history.cleanup(self.crew),
                {"state": "pending", "reason": "cleanup already in progress"},
            )
        self.assertEqual(self.record(), before)

    def test_usage_freezing_does_not_hold_the_history_lock(self):
        self.prepare()
        self.observe()

        def freeze(*args, **kwargs):
            with store.lock(native_history._path(self.crew).parent / "history.lock", timeout=0):
                pass

        with (
            patch.object(usage, "freeze", side_effect=freeze) as frozen,
            patch.object(processes, "capture", return_value=SimpleNamespace(returncode=0)),
        ):
            self.assertEqual(native_history.cleanup(self.crew)["state"], "complete")
        frozen.assert_called_once()

    def test_running_owner_cannot_delete(self):
        self.prepare()
        self.observe()
        self.lifetime_check.return_value = lifetime.Verdict(False, "owner-running")
        with patch.object(processes, "capture") as run:
            self.assertEqual(native_history.cleanup(self.crew)["state"], "pending")
            run.assert_not_called()
        self.assertFalse(self.crew.events.with_suffix(".usage.json").exists())

    def test_missing_lifetime_cannot_delete(self):
        self.prepare()
        self.observe()
        with patch.object(lifetime, "check", return_value=lifetime.Verdict(False, "missing")):
            with patch.object(processes, "capture") as run:
                result = native_history.cleanup(self.crew)
                self.assertEqual(result["state"], "pending")
                run.assert_not_called()

    def test_legacy_observe_is_a_noop_without_creating_state(self):
        self.crew.record.pop("incarnation_id")
        native_history.observe(self.crew, {"hook_event_name": "SessionStart"})
        self.assertFalse((self.session.directory / "native-history").exists())

    def test_foreground_never_accepts_background_evidence(self):
        self.prepare(background=False)
        self.observe()
        self.lifetime_check.return_value = lifetime.Verdict(False, "unresolved-close")
        with patch.object(processes, "capture") as run:
            result = native_history.cleanup(self.crew)
            self.assertEqual(result["state"], "pending")
            run.assert_not_called()

    def test_codex_freezes_before_exact_native_delete_and_retry_is_idempotent(self):
        self.prepare()
        identity = self.observe()

        def delete(root, argv, **kwargs):
            self.assertTrue(self.crew.events.with_suffix(".usage.json").exists())
            self.assertEqual(argv, ["/mock/native", "delete", identity, "--force"])
            self.assertEqual(kwargs["env"]["CODEX_HOME"], str(self.home / ".codex"))
            return SimpleNamespace(returncode=0)

        with patch.object(processes, "capture", side_effect=delete) as run:
            self.assertEqual(
                native_history.cleanup(self.crew)["state"],
                "complete",
            )
            native_history.cleanup(self.crew)
            self.assertEqual(run.call_count, 1)
        self.lifetime_check.assert_called_once_with(
            self.session,
            self.incarnation,
            crew_id="jack",
            incarnation_id=self.incarnation,
            root=str(self.root),
            worktree=None,
            closure=False,
            scope="native",
        )
        self.assertFalse(native_history.pending(self.session.directory))

    def test_failed_native_delete_remains_retryable(self):
        self.prepare()
        self.observe()
        with patch.object(processes, "capture", return_value=SimpleNamespace(returncode=1)):
            self.assertEqual(
                native_history.cleanup(self.crew)["state"],
                "partial",
            )
        self.assertTrue(native_history.pending(self.session.directory))
        self.assertEqual(self.record()["deleted_ids"], [])

    def test_timed_out_native_delete_reaps_its_group_and_stays_retryable(self):
        binary, evidence = self.root / "codex", self.root / "evidence.json"
        stubborn(binary, evidence)
        with patch.object(native_history.shutil, "which", return_value=str(binary)):
            self.prepare()
        self.observe()
        capture = processes.capture
        with (
            patch.object(processes, "GROUP_TERMINATE_TIMEOUT", 0.1),
            patch.object(
                processes,
                "capture",
                side_effect=lambda root, command, **kwargs: capture(
                    root, command, **{**kwargs, "timeout": 2}
                ),
            ),
        ):
            result = native_history.cleanup(self.crew)
        pids = json.loads(evidence.read_text())
        self.addCleanup(lambda: [os.kill(pid, signal.SIGKILL) for pid in pids[:2] if alive(pid)])
        self.assertEqual(
            (result["state"], result["reason"], result["deleted_ids"]),
            ("pending", "native-delete-timeout-unconfirmed", []),
        )
        self.assertEqual(pids[2]["CODEX_HOME"], str(self.home / ".codex"))
        self.assertFalse(wait_for_exit(pids[:2]))
        binary.write_text("#!/bin/sh\nexit 0\n")
        self.assertEqual(native_history.cleanup(self.crew)["state"], "complete")

    def test_ignored_and_repeated_session_starts_leave_the_manifest_in_place(self):
        self.prepare()
        identity = self.observe()
        manifest = native_history._path(self.crew)
        before = (manifest.stat().st_ino, manifest.read_bytes())
        self.observe(identity)
        self.observe(identity, hook_event_name="Stop")
        self.observe(identity, incarnation_id=uuid.uuid4().hex)
        self.assertEqual((manifest.stat().st_ino, manifest.read_bytes()), before)

    def test_new_identity_transcript_and_ambiguity_are_persisted(self):
        self.prepare()
        identity = self.observe()
        self.assertEqual(self.record()["session_ids"], [identity])
        transcript = self.home / ".codex" / "sessions" / f"rollout-{identity}.jsonl"
        transcript.parent.mkdir(parents=True)
        transcript.write_text("{}\n")
        self.observe(identity, transcript_path=str(transcript))
        self.assertEqual(self.record()["transcripts"], [str(transcript)])
        self.assertFalse(self.record()["ambiguous"])
        self.observe(source="resume")
        self.assertTrue(self.record()["ambiguous"])

    def test_resumed_or_changed_identity_is_not_owned(self):
        self.prepare()
        self.observe(source="resume")
        with patch.object(processes, "capture") as run:
            native_history.cleanup(self.crew)
            run.assert_not_called()
        self.assertTrue(self.record()["ambiguous"])

    def test_external_resume_never_enters_deletion_ownership(self):
        self.prepare()
        external_id = str(uuid.uuid4())
        transcript = self.home / ".codex" / "sessions" / "external" / f"{external_id}.jsonl"
        transcript.parent.mkdir(parents=True)
        transcript.write_text("unrelated session")
        self.observe(external_id, source="resume", transcript_path=str(transcript))
        self.assertEqual(self.record()["session_ids"], [])
        self.assertEqual(self.record()["transcripts"], [])
        with patch.object(processes, "capture") as run:
            result = native_history.cleanup(self.crew)
            self.assertIn(result["state"], {"pending", "partial"})
            run.assert_not_called()
        self.assertEqual(transcript.read_text(), "unrelated session")

    def test_trusted_root_aliases_are_pinned_before_subtree_checks(self):
        alias = self.root / "var-alias"
        alias.symlink_to(self.root, target_is_directory=True)
        self.session.directory = alias / "session"
        with patch.dict("os.environ", {"CODEX_HOME": str(alias / "home" / ".codex")}):
            policy = self.prepare()
        self.assertEqual(policy["env"]["CODEX_HOME"], str(self.home / ".codex"))
        self.assertEqual(Path(self.record()["events"]).parent, self.root / "session" / "events")
        self.assertTrue(native_history.pending(self.session.directory))
        identity = str(uuid.uuid4())
        transcript = alias / "home" / ".codex" / "sessions" / f"rollout-{identity}.jsonl"
        transcript.parent.mkdir(parents=True)
        transcript.write_text("{}\n")
        self.observe(identity, source="startup", transcript_path=str(transcript))
        self.assertEqual(self.record()["transcripts"], [str(transcript.resolve())])
        self.assertFalse(self.record()["ambiguous"])

    def test_symlink_inside_pinned_native_root_is_not_an_alias(self):
        self.prepare()
        native_root = self.home / ".codex"
        native_root.mkdir()
        outside = self.root / "unrelated"
        outside.mkdir()
        (native_root / "sessions").symlink_to(outside, target_is_directory=True)
        identity = str(uuid.uuid4())
        external = outside / f"rollout-{identity}.jsonl"
        external.write_text("unrelated")
        self.observe(
            identity,
            source="startup",
            transcript_path=str(native_root / "sessions" / external.name),
        )
        self.assertTrue(self.record()["ambiguous"])
        with patch.object(processes, "capture") as run:
            native_history.cleanup(self.crew)
            run.assert_not_called()
        self.assertEqual(external.read_text(), "unrelated")

    def test_observe_does_not_duplicate_anchors_after_device_change(self):
        transcript_dir = self.home / ".codex" / "sessions"
        transcript_dir.mkdir(parents=True)
        identity = str(uuid.uuid4())
        transcript = transcript_dir / f"rollout-{identity}.jsonl"
        transcript.write_text("{}\n")
        self.prepare()
        self.observe(identity, transcript_path=str(transcript))
        record = self.record()
        for anchor in record["anchors"]:
            anchor["device"] += 1
        store.write_json(native_history._path(self.crew), record)

        self.observe(identity, transcript_path=str(transcript))
        self.assertEqual(self.record()["anchors"], record["anchors"])

    def test_anchor_device_change_allows_native_delete(self):
        self.prepare()
        identity = self.observe()
        record = self.record()
        record["anchors"][0]["device"] += 1
        store.write_json(native_history._path(self.crew), record)

        with patch.object(processes, "capture", return_value=SimpleNamespace(returncode=0)) as run:
            result = native_history.cleanup(self.crew)
        run.assert_called_once()
        self.assertEqual(result["state"], "complete")
        self.assertEqual(result["deleted_ids"], [identity])

    def test_anchor_inode_change_blocks_native_delete(self):
        self.prepare()
        self.observe()
        record = self.record()
        record["anchors"][0]["inode"] += 1
        store.write_json(native_history._path(self.crew), record)

        with patch.object(processes, "capture") as run:
            result = native_history.cleanup(self.crew)
        run.assert_not_called()
        self.assertEqual(result["state"], "partial")
        self.assertEqual(result["reason"], "Native history root was replaced.")

    def test_symlink_root_substitution_blocks_native_delete(self):
        self.prepare()
        self.observe()
        other = self.root / "other"
        other.mkdir()
        (self.home / ".codex").symlink_to(other, target_is_directory=True)
        with patch.object(processes, "capture") as run:
            self.assertEqual(
                native_history.cleanup(self.crew)["state"],
                "partial",
            )
            run.assert_not_called()

    def test_claude_removes_owned_files_and_reports_retained_shared_recall(self):
        self.prepare("claude")
        identity = self.record()["session_ids"][0]
        directory = self.home / ".claude" / "projects" / "project"
        directory.mkdir(parents=True)
        transcript = directory / f"{identity}.jsonl"
        transcript.write_text("{}\n")
        unrelated = directory / "other.jsonl"
        unrelated.write_text("private")
        recall = self.home / ".claude" / "history.jsonl"
        recall.write_text("shared prompt recall")
        sidecar = transcript.with_suffix("")
        sidecar.mkdir()
        self.observe(identity, transcript_path=str(transcript))
        result = native_history.cleanup(self.crew)
        self.assertEqual(result["state"], "complete")
        self.assertFalse(transcript.exists())
        self.assertEqual(unrelated.read_text(), "private")
        self.assertEqual(result["conversation_cleanup"], "removed")
        self.assertEqual(result["remaining_artifacts"]["shared_prompt_recall"], str(recall))
        self.assertEqual(
            result["remaining_artifacts"]["shared_prompt_recall_status"], "retained-not-rewritten"
        )
        self.assertEqual(recall.read_text(), "shared prompt recall")
        self.assertFalse(sidecar.exists())
        self.assertFalse(native_history.pending(self.session.directory))

    def test_claude_retry_removes_uuid_sidecars_after_transcript_already_gone(self):
        self.prepare("claude")
        record = self.record()
        identity = record["session_ids"][0]
        root = Path(record["native_root"])
        owned = [root / name / identity for name in ("file-history", "tasks", "session-env")]
        owned.append(root / "projects" / "p" / identity)
        for directory in owned:
            directory.mkdir(parents=True)
            (directory / "private.txt").write_text("crew")
            other = directory.with_name(str(uuid.uuid4()))
            other.mkdir()
            (other / "keep").write_text("user")
        record.update(
            state="partial", reason="shared-history-or-sidecars-unverified", observed=True
        )
        store.write_json(native_history._path(self.crew), record)
        result = native_history.cleanup(self.crew)
        self.assertEqual(result["state"], "complete")
        self.assertTrue(all(not directory.exists() for directory in owned))
        self.assertEqual(len(list(root.glob("**/keep"))), 4)

    def test_claude_missing_transcript_parent_is_already_removed_not_error(self):
        self.prepare("claude")
        identity = self.record()["session_ids"][0]
        transcript = self.home / ".claude" / "projects" / "gone" / f"{identity}.jsonl"
        transcript.parent.mkdir(parents=True)
        transcript.write_text("{}\n")
        self.observe(identity, transcript_path=str(transcript))
        transcript.unlink()
        transcript.parent.rmdir()
        self.assertEqual(native_history.cleanup(self.crew)["state"], "complete")

    def test_claude_sidecar_symlink_never_removes_target(self):
        self.prepare("claude")
        identity = self.record()["session_ids"][0]
        target = self.root / "user"
        target.mkdir()
        (target / "keep").write_text("private")
        link = self.home / ".claude" / "file-history" / identity
        link.parent.mkdir(parents=True)
        link.symlink_to(target, target_is_directory=True)
        self.assertEqual(native_history.cleanup(self.crew)["state"], "partial")
        self.assertEqual((target / "keep").read_text(), "private")

    def test_missing_hook_recovers_only_reserved_claude_and_pi_transcripts(self):
        for provider in ("claude", "pi"):
            with self.subTest(provider=provider):
                self.incarnation = uuid.uuid4().hex
                self.crew.record["incarnation_id"] = self.incarnation
                self.prepare(provider)
                record = self.record()
                identity = record["session_ids"][0]
                directory = Path(record["native_root"])
                if provider == "claude":
                    directory = directory / "projects" / "p"
                directory.mkdir(parents=True, exist_ok=True)
                transcript = directory / f"{identity}.jsonl"
                transcript.write_text("{}\n")
                self.assertEqual(native_history.cleanup(self.crew)["state"], "complete")
                self.assertFalse(transcript.exists())

    def test_pi_unrecorded_uuid_is_not_swept_up_by_exclusive_directory(self):
        self.prepare("pi")
        path = Path(self.record()["native_root"]) / f"{uuid.uuid4()}.jsonl"
        path.write_text("private")
        result = native_history.cleanup(self.crew)
        self.assertEqual(result["reason"], "unobserved-files")
        self.assertTrue(path.exists())

    def test_claude_recall_is_unchanged_with_concurrent_appender(self):
        self.prepare("claude")
        root = Path(self.record()["native_root"])
        root.mkdir()
        recall = root / "history.jsonl"
        initial = json.dumps({"sessionId": self.record()["session_ids"][0]}) + "\n"
        recall.write_text(initial)
        start = threading.Event()

        def append():
            with recall.open("a") as stream:
                start.set()
                for index in range(1000):
                    stream.write(json.dumps({"sessionId": "user", "index": index}) + "\n")
                    stream.flush()

        worker = threading.Thread(target=append)
        worker.start()
        self.assertTrue(start.wait(2))
        try:
            self.assertEqual(native_history.cleanup(self.crew)["state"], "complete")
        finally:
            worker.join(5)
        self.assertFalse(worker.is_alive())
        lines = recall.read_text().splitlines()
        self.assertEqual(lines[0], initial.rstrip())
        self.assertEqual([json.loads(line)["index"] for line in lines[1:]], list(range(1000)))

    def test_claude_absent_config_dir_is_not_synthesized(self):
        with patch.dict("os.environ"):
            native_history.os.environ.pop("CLAUDE_CONFIG_DIR")
            policy = self.prepare("claude")
        self.assertEqual(policy["argv"], ["--session-id", self.record()["session_ids"][0]])
        self.assertNotIn("CLAUDE_CONFIG_DIR", policy["env"])
        self.assertEqual(self.record()["native_root"], str(self.home / ".claude"))

    def test_claude_explicit_config_dir_is_passed_unchanged(self):
        real = self.root / "real-claude"
        real.mkdir()
        link = self.root / "claude-link"
        link.symlink_to(real, target_is_directory=True)
        for value in (f"{self.root}/real-claude/../real-claude", str(link)):
            with self.subTest(value=value):
                self.incarnation = uuid.uuid4().hex
                self.crew.record["incarnation_id"] = self.incarnation
                with patch.dict("os.environ", {"CLAUDE_CONFIG_DIR": value}):
                    policy = self.prepare("claude")
                self.assertEqual(policy["env"], {"CLAUDE_CONFIG_DIR": value})
                self.assertEqual(policy["argv"], ["--session-id", self.record()["session_ids"][0]])
                self.assertEqual(self.record()["native_root"], str(real))

    def test_claude_relative_config_dir_is_bookkept_at_launch_cwd(self):
        launch = self.root / "worktree"
        launch.mkdir()
        self.crew.record["execution_root"] = str(launch)
        with patch.dict("os.environ", {"CLAUDE_CONFIG_DIR": "relative-claude"}):
            policy = self.prepare("claude")
        self.assertEqual(policy["env"], {"CLAUDE_CONFIG_DIR": "relative-claude"})
        self.assertEqual(self.record()["native_root"], str(launch / "relative-claude"))
        identity = self.record()["session_ids"][0]
        transcript = launch / "relative-claude" / "projects" / "p" / f"{identity}.jsonl"
        transcript.parent.mkdir(parents=True)
        transcript.write_text("{}\n")
        self.observe(identity, transcript_path=str(transcript))
        self.assertFalse(self.record()["ambiguous"])
        self.assertEqual(self.record()["transcripts"], [str(transcript)])

    def test_claude_clear_records_new_owned_session_and_freezes_usage(self):
        self.prepare("claude")
        identity = self.record()["session_ids"][0]
        directory = self.home / ".claude" / "projects" / "p"
        directory.mkdir(parents=True)
        cleared_id = str(uuid.uuid4())
        first, cleared = directory / f"{identity}.jsonl", directory / f"{cleared_id}.jsonl"
        for path, tokens in ((first, 7), (cleared, 5)):
            turn = {"id": str(path), "model": "m", "usage": {"input_tokens": tokens}}
            path.write_text(json.dumps({"type": "assistant", "message": turn}) + "\n")
        self.observe(identity, source="startup", transcript_path=str(first))
        self.observe(cleared_id, source="clear", transcript_path=str(cleared))
        record = self.record()
        self.assertEqual(record["session_ids"], [identity, cleared_id])
        self.assertEqual(record["transcripts"], [str(first), str(cleared)])
        self.assertEqual(usage.usage_for_events(self.crew.events)["tokens"], 12)
        result = native_history.cleanup(self.crew)
        self.assertEqual(result["state"], "complete")
        self.assertFalse(cleared.exists())
        self.assertEqual(usage.usage_for_events(self.crew.events)["tokens"], 12)

    def test_malformed_or_fifo_evidence_fails_closed_without_rewrite(self):
        self.prepare("pi")
        manifest = native_history._path(self.crew)
        identities = manifest.with_suffix(".pi.jsonl")
        os.mkfifo(identities)
        self.assertEqual(native_history.cleanup(self.crew)["state"], "partial")
        self.assertIsNone(usage.usage_for_events(self.crew.events))
        identities.unlink()
        identities.write_text("[]\n")
        self.assertIsNone(usage.usage_for_events(self.crew.events))
        for body in ("[]", "{}", json.dumps({**self.record(), "anchors": "x"}), None):
            with self.subTest(body=body):
                manifest.unlink()
                if body is None:
                    os.mkfifo(manifest)
                else:
                    manifest.write_text(body)
                result = native_history.cleanup(self.crew)
                self.assertEqual(result["state"], "partial")
                self.assertTrue(native_history.pending(self.session.directory))
                self.assertIsNone(usage.usage_for_events(self.crew.events))
                with self.assertRaises(CaptainError):
                    self.observe()
                if body is not None:
                    self.assertEqual(manifest.read_text(), body)

    def test_pi_background_preserves_no_session_and_unknown_usage(self):
        self.lifetime_read.return_value = {"argv": ["/mock/native", "-p", "--no-session", "task"]}
        self.assertEqual(self.prepare("pi", background=True)["argv"], [])
        self.assertEqual(native_history.cleanup(self.crew)["state"], "complete")
        self.assertIsNone(usage.usage_for_events(self.crew.events))

    def test_ephemeral_codex_without_hooks_settles_after_lifecycle_and_accounting(self):
        self.prepare(background=True)
        with patch.object(processes, "capture") as run:
            result = native_history.cleanup(self.crew)
            run.assert_not_called()
        self.assertEqual(result["state"], "complete")
        self.assertEqual(result["history_policy"], "ephemeral")
        self.assertEqual(result["accounting"], "unknown")
        self.assertEqual(result["session_ids"], [])
        self.assertTrue(self.crew.events.with_suffix(".usage.json").exists())
        self.assertFalse(native_history.pending(self.session.directory))

    def test_ephemeral_policy_is_verified_from_actual_argv(self):
        self.prepare(background=True)
        self.lifetime_read.return_value = {"argv": ["/mock/native", "exec", "--ephemeral"]}
        result = native_history.cleanup(self.crew)
        self.assertEqual(result["state"], "pending")
        self.assertFalse(self.crew.events.with_suffix(".usage.json").exists())

    def test_legacy_background_manifest_can_verify_actual_no_history_launch(self):
        self.prepare(background=True)
        record = self.record()
        del record["history_policy"]
        store.write_json(native_history._path(self.crew), record)
        result = native_history.cleanup(self.crew)
        self.assertEqual(result["state"], "complete")
        self.assertEqual(result["session_ids"], [])

    def grok_launch(self):
        self.prepare("grok")
        identity = self.record()["session_ids"][0]
        self.lifetime_read.return_value = {
            "argv": ["/mock/native", "--no-subagents", "--session-id", identity, "task"],
            "state": "exited",
            "receipt_version": 2,
            "native_returncode": 0,
        }
        return identity

    def test_grok_deletes_only_initial_proven_uuid_in_recorded_context(self):
        native_home = self.root / "custom-grok"
        with patch.dict("os.environ", {"GROK_HOME": str(native_home)}):
            identity = self.grok_launch()

            def delete(root, argv, **kwargs):
                self.assertEqual(argv, ["/mock/native", "sessions", "delete", identity])
                self.assertEqual(kwargs["env"]["GROK_HOME"], str(native_home))
                self.assertEqual(root, str(self.root))
                self.assertEqual(kwargs["timeout"], 30)
                self.assertTrue(self.crew.events.with_suffix(".usage.json").exists())
                return SimpleNamespace(returncode=0)

            with patch.object(processes, "capture", side_effect=delete) as run:
                result = native_history.cleanup(self.crew)
                native_history.cleanup(self.crew)
                self.assertEqual(run.call_count, 1)
        self.assertEqual(result["deleted_ids"], [identity])
        self.assertEqual(result["state"], "complete")
        self.assertEqual(result["conversation_cleanup"], "native-reported-success")
        self.assertFalse(native_history.pending(self.session.directory))

    def test_grok_preserves_explicit_original_leader_socket(self):
        identity = self.grok_launch()
        self.lifetime_read.return_value["argv"][1:1] = ["--leader-socket", "local/leader.sock"]
        with patch.object(processes, "capture", return_value=SimpleNamespace(returncode=0)) as run:
            result = native_history.cleanup(self.crew)
        self.assertEqual(
            run.call_args.args[1],
            [
                "/mock/native",
                "sessions",
                "delete",
                "--leader-socket",
                "local/leader.sock",
                identity,
            ],
        )
        self.assertEqual(run.call_args.args[0], str(self.root))
        self.assertEqual(result["state"], "complete")

    def test_grok_ambiguous_leader_socket_refuses_deletion(self):
        self.grok_launch()
        self.lifetime_read.return_value["argv"][1:1] = [
            "--leader-socket",
            "first.sock",
            "--leader-socket=second.sock",
        ]
        with patch.object(processes, "capture") as run:
            self.assertEqual(native_history.cleanup(self.crew)["state"], "pending")
            run.assert_not_called()

    def test_grok_resumed_launch_does_not_authorize_deletion(self):
        self.grok_launch()
        self.lifetime_read.return_value["argv"].insert(1, "--resume")
        with patch.object(processes, "capture") as run:
            result = native_history.cleanup(self.crew)
            run.assert_not_called()
        self.assertEqual(result["state"], "pending")
        self.assertEqual(result["deleted_ids"], [])

    def test_grok_nonzero_exit_still_cleans_reserved_session_after_proven_shutdown(self):
        identity = self.grok_launch()
        self.lifetime_read.return_value["native_returncode"] = 1
        with patch.object(processes, "capture", return_value=SimpleNamespace(returncode=0)):
            result = native_history.cleanup(self.crew)
        self.assertEqual(result["state"], "complete")
        self.assertEqual(result["deleted_ids"], [identity])

    def test_grok_changed_home_context_does_not_authorize_deletion(self):
        self.grok_launch()
        with patch.dict("os.environ", {"GROK_HOME": str(self.root / "different")}):
            with patch.object(processes, "capture") as run:
                result = native_history.cleanup(self.crew)
                run.assert_not_called()
        self.assertEqual(result["state"], "pending")

    def test_grok_nonzero_and_timeout_remain_pending_without_inferred_absence(self):
        self.grok_launch()
        with patch.object(processes, "capture", return_value=SimpleNamespace(returncode=1)):
            self.assertEqual(native_history.cleanup(self.crew)["state"], "pending")
        timeout = CaptainError("grok exceeded 30s.")
        timeout.__cause__ = subprocess.TimeoutExpired("grok", 30)
        with patch.object(processes, "capture", side_effect=timeout):
            self.assertEqual(native_history.cleanup(self.crew)["state"], "pending")
        self.assertEqual(self.record()["deleted_ids"], [])

    def test_grok_changed_observed_identity_is_not_adopted(self):
        identity = self.grok_launch()
        self.observe(str(uuid.uuid4()), source="resume")
        with patch.object(processes, "capture") as run:
            result = native_history.cleanup(self.crew)
            run.assert_not_called()
        self.assertEqual(result["session_ids"], [identity])
        self.assertEqual(result["state"], "partial")

    def test_pi_extension_records_identity_and_blocks_outside_resume(self):
        policy = self.prepare("pi", background=False)
        self.assertIn("--session-dir", policy["argv"])
        extension = native_history._path(self.crew).with_suffix(".ts").read_text()
        self.assertIn("session_start", extension)
        self.assertIn("session_before_switch", extension)
        self.assertIn("return { cancel: true }", extension)
        self.assertIn(json.dumps(self.incarnation), extension)
        self.assertEqual(
            extension,
            pi_history.extension(
                self.record()["native_root"],
                native_history._path(self.crew).with_suffix(".pi.jsonl"),
                self.incarnation,
                hook=hook_command(
                    native_history._path(self.crew).parent.parent
                    / "events"
                    / f"{self.crew.crew_id}-{self.incarnation}.jsonl"
                ),
            ),
        )

    def test_pi_boundary_handlers_with_mock_native_context(self):
        self.prepare("pi", background=False)
        path = native_history._path(self.crew)
        script = """
import assert from 'node:assert/strict';
import { readFileSync, symlinkSync, unlinkSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
const [extension, root, events] = process.argv.slice(1);
const mod = await import('data:text/javascript,' + encodeURIComponent(readFileSync(extension, 'utf8')));
const handlers = {};
mod.default({ on: (kind, handler) => { handlers[kind] = handler; } });
const inside = join(root, 'inside.jsonl');
writeFileSync(inside, '');
assert.deepEqual(await handlers.session_before_switch({reason:'resume', targetSessionFile:extension}), {cancel:true});
assert.equal(await handlers.session_before_switch({reason:'resume', targetSessionFile:inside}), undefined);
assert.equal(await handlers.session_before_switch({reason:'new'}), undefined);
await handlers.session_start({}, {sessionManager: {
  getSessionId: () => 'owned', getSessionFile: () => inside
}});
const event = JSON.parse(readFileSync(events, 'utf8'));
assert.equal(event.provider, 'pi');
assert.equal(event.session_id, 'owned');
assert.equal(event.transcript_path, inside);
const ctx = {sessionManager: {getSessionId: () => 'again', getSessionFile: () => null}};
await handlers.session_start({}, ctx);
assert.equal(readFileSync(events, 'utf8').trim().split('\\n').length, 2);
const target = join(root, 'target');
writeFileSync(target, 'kept');
unlinkSync(events);
symlinkSync(target, events);
await assert.rejects(handlers.session_start({}, ctx), {code: 'ELOOP'});
assert.equal(readFileSync(target, 'utf8'), 'kept');
"""
        try:
            subprocess.run(
                [
                    "node",
                    "--input-type=module",
                    "-e",
                    script,
                    str(path.with_suffix(".ts")),
                    self.record()["native_root"],
                    str(path.with_suffix(".pi.jsonl")),
                ],
                check=True,
                capture_output=True,
                text=True,
                timeout=10,
            )
        except FileNotFoundError:
            self.skipTest("Node is unavailable for the isolated pi extension fixture")

    def codex_launch(self, *, marker=True):
        self.prepare()
        text = "You are crew member Jack in a Captain Barbossa session inside Herdr.\n"
        text += f"Session: {self.session.directory.name}\n"
        if marker:
            text += codex_history.marker(self.incarnation) + "\n"
        self.lifetime_read.return_value = {
            "argv": ["/mock/native", "-c", "developer_instructions=" + json.dumps(text)],
            "state": "claimed",
            "crew_id": "jack",
            "incarnation_id": self.incarnation,
            "root": str(self.root),
            "worktree_id": None,
            "revoked": True,
        }
        return text

    def codex_message(self, role, *parts):
        return {
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": role,
                "content": [{"type": "input_text", "text": text} for text in parts],
            },
        }

    def rollout(
        self,
        identity,
        *,
        developer=None,
        parent=None,
        archived=False,
        legacy=False,
        tools_bytes=0,
        **metadata,
    ):
        directory = self.home / ".codex" / ("archived_sessions" if archived else "sessions")
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"rollout-{identity}.jsonl"
        meta = {
            "id": identity,
            "session_id": parent or identity,
            "cwd": str(self.root),
            "source": {"subagent": {"other": "guardian"}} if parent else "cli",
            "thread_source": "guardian_review" if parent else "user",
            "base_instructions": {"text": "x" * (24 * 1024)},
            **metadata,
        }
        if parent:
            meta["parent_thread_id"] = parent
        rows = [{"type": "session_meta", "payload": meta}]
        if not legacy:
            rows.extend(
                [
                    {"type": "event_msg", "payload": {"type": "task_started"}},
                    {
                        "type": "response_item",
                        "payload": {
                            "type": "additional_tools",
                            "role": "developer",
                            "tools": [{"description": "x" * tools_bytes}],
                        },
                    },
                    self.codex_message("developer", "You are Codex, an agent based on GPT-6"),
                ]
            )
        if developer is not None:
            parts = [developer] if isinstance(developer, str) else developer
            if not legacy:
                parts = [
                    *parts,
                    "<skills_instructions>Skills</skills_instructions>",
                    "<permissions instructions>Permissions</permissions instructions>",
                ]
            rows.append(self.codex_message("developer", *parts))
        if not legacy:
            rows.append(self.codex_message("developer", "Other startup instructions"))
        rows.append(self.codex_message("user", "Assignment"))
        path.write_text("".join(json.dumps(row) + "\n" for row in rows))
        return path

    def notify(self, *identities, incarnation=None):
        self.crew.events.parent.mkdir(parents=True, exist_ok=True)
        self.crew.events.write_text(
            "".join(
                json.dumps(
                    {
                        "type": "agent-turn-complete",
                        "thread-id": identity,
                        "incarnation_id": incarnation or self.incarnation,
                    }
                )
                + "\n"
                for identity in identities
            )
        )

    def test_legacy_notify_recovers_only_matching_initial_crew_instructions(self):
        text = self.codex_launch(marker=False)
        root, captain = str(uuid.uuid4()), str(uuid.uuid4())
        self.rollout(root, developer=text)
        captain_path = self.rollout(captain, developer="You are the captain.")
        self.notify(root, captain)
        with patch.object(processes, "capture", return_value=SimpleNamespace(returncode=0)) as run:
            result = native_history.cleanup(self.crew)
        self.assertEqual(result["state"], "complete")
        self.assertEqual(result["deleted_ids"], [root])
        self.assertEqual(run.call_args.args[1], ["/mock/native", "delete", root, "--force"])
        self.assertTrue(captain_path.exists())

    def test_auxiliary_notify_requires_recorded_parent_and_never_owns_notify_id(self):
        text = self.codex_launch(marker=False)
        root, title = str(uuid.uuid4()), str(uuid.uuid4())
        self.rollout(root, developer=text)
        self.rollout(
            title, parent=root, source={"subagent": {"other": "title"}}, thread_source="title"
        )
        self.notify(title)
        with patch.object(processes, "capture", return_value=SimpleNamespace(returncode=0)):
            result = native_history.cleanup(self.crew)
        self.assertEqual(result["deleted_ids"], [root])
        self.assertEqual(result["guardian_parents"], {})

    def test_notify_without_rollout_parent_or_initial_instructions_stays_pending(self):
        text = self.codex_launch(marker=False)
        self.rollout(str(uuid.uuid4()), developer=text)
        self.notify(str(uuid.uuid4()))
        with patch.object(processes, "capture") as run:
            self.assertEqual(
                native_history.cleanup(self.crew)["reason"], "native-identity-unobserved"
            )
            run.assert_not_called()

    def test_incarnation_marker_recovers_when_no_hooks_ran(self):
        text = self.codex_launch()
        identity = str(uuid.uuid4())
        self.rollout(identity, developer=text)
        self.rollout(str(uuid.uuid4()), developer=text.replace(self.incarnation, uuid.uuid4().hex))
        with patch.object(processes, "capture", return_value=SimpleNamespace(returncode=0)):
            result = native_history.cleanup(self.crew)
        self.assertEqual(result["deleted_ids"], [identity])

    def test_old_layout_with_crew_instructions_first_still_recovers(self):
        text = self.codex_launch(marker=False)
        identity = str(uuid.uuid4())
        self.rollout(identity, developer=text, legacy=True)
        self.notify(identity)
        with patch.object(processes, "capture", return_value=SimpleNamespace(returncode=0)):
            self.assertEqual(native_history.cleanup(self.crew)["deleted_ids"], [identity])

    def test_crew_instructions_in_a_later_content_part_recovers(self):
        text = self.codex_launch()
        identity = str(uuid.uuid4())
        self.rollout(identity, developer=["Other instructions", text])
        with patch.object(processes, "capture", return_value=SimpleNamespace(returncode=0)):
            self.assertEqual(native_history.cleanup(self.crew)["deleted_ids"], [identity])

    def test_current_layout_with_large_prefix_recovers_inside_bounded_read(self):
        text = self.codex_launch()
        identity = str(uuid.uuid4())
        path = self.rollout(identity, developer=text, tools_bytes=300 * 1024)
        data = path.read_bytes()
        self.assertGreater(len(data.splitlines()[0]), 19 * 1024)
        self.assertLess(len(data.splitlines()[0]), 29 * 1024)
        self.assertGreater(data.index(text.splitlines()[0].encode()), 256 * 1024)
        self.assertLess(len(data), codex_history.PREFIX_BYTES)
        with patch.object(processes, "capture", return_value=SimpleNamespace(returncode=0)):
            self.assertEqual(native_history.cleanup(self.crew)["deleted_ids"], [identity])

    def test_crew_instructions_beyond_prefix_limit_never_prove_ownership(self):
        text = self.codex_launch()
        self.rollout(str(uuid.uuid4()), developer=text, tools_bytes=codex_history.PREFIX_BYTES)
        with patch.object(processes, "capture") as run:
            self.assertEqual(native_history.cleanup(self.crew)["state"], "pending")
            run.assert_not_called()

    def test_marker_in_user_or_after_conversation_start_never_proves_ownership(self):
        text = self.codex_launch()
        cases = {
            "user": [self.codex_message("user", text)],
            "after_user": [
                self.codex_message("user", "Task"),
                self.codex_message("developer", text),
            ],
            "after_assistant": [
                self.codex_message("assistant", "Reply"),
                self.codex_message("developer", text),
            ],
        }
        for name, rows in cases.items():
            with self.subTest(name=name):
                path = self.rollout(str(uuid.uuid4()))
                # Replace only the fixture's final user row to test each boundary independently.
                prefix = path.read_text().rsplit("\n", 2)[0] + "\n"
                path.write_text(prefix + "".join(json.dumps(row) + "\n" for row in rows))
                with patch.object(processes, "capture") as run:
                    self.assertEqual(native_history.cleanup(self.crew)["state"], "pending")
                    run.assert_not_called()

    def test_marker_mid_part_or_split_across_parts_never_proves_ownership(self):
        text = self.codex_launch()
        for parts in (["Quoted instructions: " + text], text.splitlines(keepends=True)):
            with self.subTest(parts=parts):
                self.rollout(str(uuid.uuid4()), developer=parts)
                with patch.object(processes, "capture") as run:
                    self.assertEqual(native_history.cleanup(self.crew)["state"], "pending")
                    run.assert_not_called()

    def test_fork_or_resume_launch_and_multiple_marker_matches_are_not_owned(self):
        text = self.codex_launch()
        self.rollout(str(uuid.uuid4()), developer=text)
        self.rollout(str(uuid.uuid4()), developer=text)
        with patch.object(processes, "capture") as run:
            self.assertNotEqual(native_history.cleanup(self.crew)["state"], "complete")
            run.assert_not_called()
        self.assertTrue(self.record()["ambiguous"])
        for option in ("resume", "fork", "--resume=external"):
            with self.subTest(option=option):
                launch = {"argv": [*self.lifetime_read.return_value["argv"], option]}
                self.assertIsNone(codex_history._fresh_instructions(launch))

    def test_session_start_is_replayed_after_failed_live_observation(self):
        self.prepare()
        identity = str(uuid.uuid4())
        self.crew.events.parent.mkdir()
        self.crew.events.write_text(
            json.dumps(
                {
                    "hook_event_name": "SessionStart",
                    "session_id": identity,
                    "source": "startup",
                    "incarnation_id": self.incarnation,
                }
            )
            + "\n"
        )
        with patch.object(processes, "capture", return_value=SimpleNamespace(returncode=0)):
            self.assertEqual(native_history.cleanup(self.crew)["deleted_ids"], [identity])

    def test_protocol_fresh_thread_reply_recovers_without_hooks_including_legacy_journal(self):
        self.prepare()
        identity = str(uuid.uuid4())
        base = protocol_state.directory(self.session, "jack", self.incarnation)
        base.mkdir(parents=True)
        launch = {
            "schema": protocol_state.SCHEMA,
            "session": self.session.directory.name,
            "crew": "jack",
            "incarnation": self.incarnation,
            "lifetime_id": self.incarnation,
            "provider": "codex",
            "cwd": str(self.root),
            "resume": False,
            "native_id": identity,
            "epoch": "epoch",
            "native_history_origin": "thread/start",
        }
        protocol_state.write_launch(base, launch)
        self.lifetime_read.return_value = {"argv": ["/mock/native", "app-server"]}
        with patch.object(processes, "capture", return_value=SimpleNamespace(returncode=1)):
            result = native_history.cleanup(self.crew)
        self.assertEqual(result["session_ids"], [identity])
        launch.pop("native_history_origin")
        protocol_state.write_launch(base, launch)
        protocol_state.paths(base)["journal"].write_text(
            json.dumps(
                {
                    "kind": "ready",
                    "epoch": "epoch",
                    "data": {"native_id": identity},
                }
            )
            + "\n"
        )
        self.assertEqual(
            codex_history.protocol_start(self.session, self.record())["session_id"], identity
        )
        for field, value in (("resume", True), ("native_id", None)):
            protocol_state.write_launch(base, {**launch, field: value})
            self.assertIsNone(codex_history.protocol_start(self.session, self.record()))
        protocol_state.write_launch(base, {**launch, "crew": "captain"})
        with patch.object(processes, "capture", return_value=SimpleNamespace(returncode=0)) as run:
            self.assertEqual(native_history.cleanup(self.crew)["state"], "complete")
            self.assertEqual(run.call_args.args[1][2], identity)

    def test_guardians_require_exact_parent_proof_and_captain_guardians_stay(self):
        self.prepare()
        root = self.observe()
        guardian, captain, unrelated, unparented = (str(uuid.uuid4()) for _ in range(4))
        self.rollout(guardian, parent=root, archived=True)
        keep = [self.rollout(captain), self.rollout(unrelated, parent=captain)]
        keep.append(
            self.rollout(
                unparented,
                source={"subagent": {"other": "guardian"}},
                thread_source="guardian_review",
            )
        )

        def delete(_root, argv, **kwargs):
            self.assertEqual(self.record()["guardian_parents"], {guardian: root})
            return SimpleNamespace(returncode=0)

        with patch.object(processes, "capture", side_effect=delete):
            result = native_history.cleanup(self.crew)
        self.assertEqual(result["deleted_ids"], [guardian, root])
        self.assertTrue(all(path.exists() for path in keep))

    def test_old_complete_manifest_is_upgraded_and_child_retry_keeps_proof(self):
        self.prepare()
        root = self.observe()
        child = str(uuid.uuid4())
        self.rollout(child, parent=root)
        record = self.record()
        record.update(state="complete", reason="native-delete-succeeded", deleted_ids=[root])
        store.write_json(native_history._path(self.crew), record)
        with patch.object(processes, "capture", return_value=SimpleNamespace(returncode=1)):
            self.assertEqual(native_history.cleanup(self.crew)["state"], "complete")
        self.assertEqual(self.record()["guardian_coverage"]["state"], "incomplete")
        self.assertEqual(self.record()["guardian_parents"], {child: root})
        with patch.object(processes, "capture", return_value=SimpleNamespace(returncode=0)) as run:
            result = native_history.cleanup(self.crew)
            native_history.cleanup(self.crew)
        self.assertEqual(run.call_count, 1)
        self.assertEqual(result["deleted_ids"], [root, child])
        self.assertEqual(result["codex_cleanup_version"], 1)

    def test_guardian_parent_change_after_failed_delete_retains_everything(self):
        self.prepare()
        root = self.observe()
        child = str(uuid.uuid4())
        self.rollout(child, parent=root)
        with patch.object(processes, "capture", return_value=SimpleNamespace(returncode=1)):
            native_history.cleanup(self.crew)
        self.rollout(child, parent=str(uuid.uuid4()))
        with patch.object(processes, "capture") as run:
            self.assertEqual(
                native_history.cleanup(self.crew)["reason"], "ambiguous-native-identity"
            )
            run.assert_not_called()

    def test_compressed_archived_guardian_metadata_uses_bounded_read_only_decompressor(self):
        if not self.zstd:
            self.skipTest("zstd unavailable")
        self.prepare()
        root = self.observe()
        child = str(uuid.uuid4())
        path = self.rollout(child, parent=root, archived=True)
        compressed = subprocess.run(
            [self.zstd, "-c", str(path)], check=True, capture_output=True
        ).stdout
        path.with_suffix(".jsonl.zst").write_bytes(compressed)
        path.unlink()
        with (
            patch.object(codex_history.shutil, "which", return_value=self.zstd),
            patch.object(processes, "capture", return_value=SimpleNamespace(returncode=0)),
        ):
            self.assertEqual(native_history.cleanup(self.crew)["deleted_ids"], [child, root])

    def test_inventory_errors_delete_observed_root_once_and_retry_only_coverage(self):
        self.prepare()
        identity = self.observe()
        errors = (
            OSError("denied"),
            CaptainError("scan budget"),
            subprocess.TimeoutExpired("zstd", 5),
        )
        with patch.object(processes, "capture", return_value=SimpleNamespace(returncode=0)) as run:
            for error in errors:
                with (
                    self.subTest(error=error),
                    patch.object(codex_history, "inventory", side_effect=error),
                ):
                    result = native_history.cleanup(self.crew)
                    self.assertEqual(result["state"], "complete")
                    self.assertEqual(result["guardian_coverage"]["state"], "incomplete")
                    self.assertTrue(result["guardian_coverage"]["reason"])
                    self.assertFalse(native_history.pending(self.session.directory))
                    self.assertEqual(result["deleted_ids"], [identity])
                    self.assertEqual(run.call_count, 1)
            self.assertEqual(native_history.cleanup(self.crew)["state"], "complete")
            self.assertEqual(run.call_count, 1)

    def test_missing_zstd_does_not_block_root_and_guardian_retry_does_not_repeat_it(self):
        self.prepare()
        root = self.observe()
        child = str(uuid.uuid4())
        path = self.rollout(child, parent=root, archived=True)
        compressed = path.with_suffix(".jsonl.zst")
        path.rename(compressed)
        with patch.object(processes, "capture", return_value=SimpleNamespace(returncode=0)) as run:
            with patch.object(codex_history.shutil, "which", return_value=None):
                result = native_history.cleanup(self.crew)
            self.assertEqual(result["state"], "complete")
            self.assertEqual(result["guardian_coverage"]["state"], "incomplete")
            self.assertEqual(result["deleted_ids"], [root])
            self.assertEqual(result["guardian_parents"], {})
            # Make the fixture readable without depending on zstd being installed.
            compressed.rename(path)
            result = native_history.cleanup(self.crew)
            self.assertEqual(result["state"], "complete")
            self.assertEqual(result["deleted_ids"], [root, child])
            self.assertEqual([call.args[1][2] for call in run.call_args_list], [root, child])

    def test_scan_deadline_does_not_block_observed_root_and_retry_finishes_guardians(self):
        self.prepare()
        root = self.observe()
        child = str(uuid.uuid4())
        self.rollout(child, parent=root)
        with patch.object(processes, "capture", return_value=SimpleNamespace(returncode=0)) as run:
            with patch.object(codex_history.safe_read, "TIMEOUT", 0):
                result = native_history.cleanup(self.crew)
            self.assertEqual(result["state"], "complete")
            self.assertEqual(result["guardian_coverage"]["state"], "incomplete")
            self.assertEqual(result["deleted_ids"], [root])
            result = native_history.cleanup(self.crew)
            self.assertEqual(result["state"], "complete")
            self.assertEqual([call.args[1][2] for call in run.call_args_list], [root, child])

    def test_corrupt_unrelated_rollout_is_skipped_without_losing_valid_guardians(self):
        self.prepare()
        root = self.observe()
        child, unrelated = str(uuid.uuid4()), str(uuid.uuid4())
        self.rollout(child, parent=root)
        path = self.rollout(unrelated)
        with patch.object(processes, "capture", return_value=SimpleNamespace(returncode=0)) as run:
            for text in ("[]\n", "{}\n", "not json\n"):
                with self.subTest(text=text):
                    path.write_text(text)
                    result = native_history.cleanup(self.crew)
                    self.assertEqual(result["state"], "complete")
                    self.assertEqual(result["guardian_coverage"]["state"], "incomplete")
                    self.assertEqual(result["deleted_ids"], [child, root])
                    self.assertEqual(result["guardian_parents"], {child: root})
            self.rollout(unrelated)
            self.assertEqual(native_history.cleanup(self.crew)["state"], "complete")
            self.assertEqual([call.args[1][2] for call in run.call_args_list], [child, root])

    def test_unreadable_unrelated_rollout_is_skipped_without_losing_valid_guardians(self):
        self.prepare()
        root = self.observe()
        child, unrelated = str(uuid.uuid4()), str(uuid.uuid4())
        self.rollout(child, parent=root)
        path = self.rollout(unrelated)
        prefix = codex_history._prefix

        def read(root, relative, deadline):
            if relative.name == path.name:
                raise PermissionError("unrelated rollout unreadable")
            return prefix(root, relative, deadline)

        with (
            patch.object(codex_history, "_prefix", side_effect=read),
            patch.object(processes, "capture", return_value=SimpleNamespace(returncode=0)) as run,
        ):
            result = native_history.cleanup(self.crew)
        self.assertEqual(result["state"], "complete")
        self.assertEqual(result["guardian_coverage"]["state"], "incomplete")
        self.assertEqual(result["deleted_ids"], [child, root])
        self.assertEqual([call.args[1][2] for call in run.call_args_list], [child, root])
        self.assertTrue(path.exists())

    def test_malformed_event_lines_do_not_hide_recoverable_identity(self):
        text = self.codex_launch(marker=False)
        root = str(uuid.uuid4())
        self.rollout(root, developer=text)
        self.notify(root)
        with self.crew.events.open("a") as stream:
            stream.write("\x00\nnot json\n[]\n")
        with patch.object(processes, "capture", return_value=SimpleNamespace(returncode=0)):
            self.assertEqual(native_history.cleanup(self.crew)["deleted_ids"], [root])

    def test_oversized_events_only_skip_recovery_not_observed_root(self):
        self.prepare()
        root = self.observe()
        self.crew.events.parent.mkdir(exist_ok=True)
        self.crew.events.write_bytes(b"\x00\n" * ((8 << 20) + 1))
        with patch.object(processes, "capture", return_value=SimpleNamespace(returncode=0)):
            result = native_history.cleanup(self.crew)
        self.assertEqual(result["deleted_ids"], [root])
        self.assertEqual(result["state"], "complete")
        self.assertEqual(result["guardian_coverage"]["state"], "incomplete")

    def test_complete_manifest_survives_failed_lifetime_and_anchor_rechecks(self):
        self.prepare()
        root = self.observe()
        record = self.record()
        record.update(state="complete", reason="native-delete-succeeded", deleted_ids=[root])
        store.write_json(native_history._path(self.crew), record)
        with patch.object(processes, "capture") as run:
            self.lifetime_check.return_value = lifetime.Verdict(False, "exit-unknown")
            result = native_history.cleanup(self.crew)
            self.assertEqual(result["state"], "complete")
            self.assertEqual(result["guardian_coverage"]["reason"], "exit-unknown")
            self.lifetime_check.return_value = lifetime.Verdict(True, "stopped")
            with patch.object(native_history, "_validate", side_effect=CaptainError("anchor")):
                result = native_history.cleanup(self.crew)
            self.assertEqual(result["state"], "complete")
            self.assertEqual(result["guardian_coverage"]["reason"], "anchor")
            self.assertFalse(native_history.pending(self.session.directory))
            run.assert_not_called()

    def test_recorded_guardian_absent_from_complete_inventory_is_already_gone(self):
        self.prepare()
        root = self.observe()
        child = str(uuid.uuid4())
        record = self.record()
        record["guardian_parents"] = {child: root}
        store.write_json(native_history._path(self.crew), record)
        with patch.object(processes, "capture", return_value=SimpleNamespace(returncode=0)) as run:
            result = native_history.cleanup(self.crew)
        self.assertEqual(result["deleted_ids"], [child, root])
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.args[1][2], root)

    def test_guardian_delete_budget_does_not_delay_root_or_block_pruning(self):
        self.prepare()
        root = self.observe()
        children = [str(uuid.uuid4()) for _ in range(3)]
        for child in children:
            self.rollout(child, parent=root)
        clock = [0]

        def delete(_root, argv, **kwargs):
            if argv[2] != root:
                self.assertLessEqual(kwargs["timeout"], 30)
                clock[0] += 31
            return SimpleNamespace(returncode=0)

        with (
            patch.object(native_history.time, "monotonic", side_effect=lambda: clock[0]),
            patch.object(processes, "capture", side_effect=delete) as run,
        ):
            result = native_history.cleanup(self.crew)
        self.assertEqual(run.call_count, 2)
        self.assertIn(root, result["deleted_ids"])
        self.assertEqual(result["state"], "complete")
        self.assertEqual(result["guardian_coverage"]["reason"], "guardian-delete-budget-exhausted")

    def test_inventory_entry_limit_keeps_root_complete(self):
        self.prepare()
        root = self.observe()
        self.rollout(str(uuid.uuid4()))
        with (
            patch.object(codex_history.safe_read, "MAX_ENTRIES", 0),
            patch.object(processes, "capture", return_value=SimpleNamespace(returncode=0)),
        ):
            result = native_history.cleanup(self.crew)
        self.assertEqual(result["state"], "complete")
        self.assertEqual(result["deleted_ids"], [root])
        self.assertEqual(result["guardian_coverage"]["state"], "incomplete")
        self.assertFalse(native_history.pending(self.session.directory))

    def test_observation_during_scan_is_revalidated_before_deletion(self):
        self.prepare()
        self.observe()

        def inventory(record):
            self.observe(str(uuid.uuid4()))
            return {}, 0

        with (
            patch.object(codex_history, "inventory", side_effect=inventory),
            patch.object(processes, "capture") as run,
        ):
            result = native_history.cleanup(self.crew)
        self.assertEqual(result["reason"], "ambiguous-native-identity")
        run.assert_not_called()

    def test_observe_is_not_blocked_by_inventory_or_native_delete(self):
        self.prepare()
        root = self.observe()
        original = codex_history.inventory
        threads = []

        def observe_now():
            finished = threading.Event()

            def hook():
                self.observe(root)
                finished.set()

            thread = threading.Thread(target=hook, daemon=True)
            threads.append(thread)
            thread.start()
            self.assertTrue(finished.wait(2), "observe blocked on history.lock")

        def inventory(record):
            observe_now()
            return original(record)

        def delete(*args, **kwargs):
            observe_now()
            return SimpleNamespace(returncode=0)

        try:
            with (
                patch.object(codex_history, "inventory", side_effect=inventory),
                patch.object(processes, "capture", side_effect=delete),
            ):
                self.assertEqual(native_history.cleanup(self.crew)["state"], "complete")
        finally:
            for thread in threads:
                thread.join(3)

    def test_concurrent_cleanups_delete_each_identity_once(self):
        self.prepare()
        root = self.observe()
        entered, release = threading.Event(), threading.Event()
        results = []

        def delete(*args, **kwargs):
            entered.set()
            self.assertTrue(release.wait(3))
            return SimpleNamespace(returncode=0)

        def cleanup():
            results.append(native_history.cleanup(self.crew))

        with patch.object(processes, "capture", side_effect=delete) as run:
            first = threading.Thread(target=cleanup, daemon=True)
            second = threading.Thread(target=cleanup, daemon=True)
            first.start()
            try:
                self.assertTrue(entered.wait(3))
                second.start()
                second.join(2)
                self.assertFalse(second.is_alive(), "cleanup must not wait for another retry")
                self.assertEqual(
                    results, [{"state": "pending", "reason": "cleanup already in progress"}]
                )
            finally:
                release.set()
                first.join(3)
                if second.ident is not None:
                    second.join(3)
            self.assertEqual(run.call_count, 1)
        self.assertEqual(len(results), 2)
        self.assertEqual(results[-1]["deleted_ids"], [root])

    def test_malformed_guardian_coverage_is_retained_without_deletion(self):
        self.prepare()
        self.observe()
        record = self.record()
        for coverage in (None, "done", {"state": "done"}, {"state": [], "reason": "bad"}):
            with self.subTest(coverage=coverage), patch.object(processes, "capture") as run:
                record["guardian_coverage"] = coverage
                store.write_json(native_history._path(self.crew), record)
                self.assertEqual(native_history.cleanup(self.crew)["state"], "partial")
                self.assertEqual(self.record(), record)
                self.assertTrue(native_history.pending(self.session.directory))
                run.assert_not_called()

    def test_incomplete_scan_still_detects_conflicting_observed_root(self):
        text = self.codex_launch()
        root = self.observe()
        self.rollout(root, developer=text)
        self.rollout(str(uuid.uuid4()), developer=text)
        self.rollout(str(uuid.uuid4())).write_text("not json\n")
        with patch.object(processes, "capture") as run:
            result = native_history.cleanup(self.crew)
        self.assertEqual(result["reason"], "ambiguous-native-identity")
        run.assert_not_called()

    def test_retirement_retries_incomplete_coverage_on_a_complete_root(self):
        self.codex_launch()
        root = self.observe()
        child = str(uuid.uuid4())
        self.rollout(child, parent=root)
        self.session.meta = {
            "crew": {"jack": {"incarnation_id": self.incarnation, "status": "dismissed"}}
        }
        with patch.object(processes, "capture", return_value=SimpleNamespace(returncode=0)) as run:
            with patch.object(codex_history, "inventory", side_effect=CaptainError("limit")):
                result = retirement.retry_history(self.session, "jack")[0]
            self.assertEqual(result["state"], "complete")
            self.assertEqual(result["guardian_coverage"]["state"], "incomplete")
            result = retirement.retry_history(self.session, "jack")[0]
        self.assertEqual(result["guardian_coverage"]["state"], "done")
        self.assertEqual([call.args[1][2] for call in run.call_args_list], [root, child])

    def test_unobserved_identity_cannot_be_recovered_from_an_incomplete_inventory(self):
        text = self.codex_launch()
        identity, unrelated = str(uuid.uuid4()), str(uuid.uuid4())
        self.rollout(identity, developer=text)
        path = self.rollout(unrelated)
        path.write_text("not json\n")
        with patch.object(processes, "capture") as run:
            result = native_history.cleanup(self.crew)
            self.assertEqual(result["state"], "pending")
            self.assertFalse(result["observed"])
            self.assertEqual(result["session_ids"], [])
            run.assert_not_called()
        self.rollout(unrelated)
        with patch.object(processes, "capture", return_value=SimpleNamespace(returncode=0)):
            self.assertEqual(native_history.cleanup(self.crew)["deleted_ids"], [identity])

    def test_failed_inventory_does_not_relax_ambiguous_identity_protection(self):
        self.prepare()
        self.observe()
        self.observe(source="resume")
        with (
            patch.object(codex_history, "inventory", side_effect=CaptainError("scan failed")),
            patch.object(processes, "capture") as run,
        ):
            self.assertEqual(
                native_history.cleanup(self.crew)["reason"], "ambiguous-native-identity"
            )
            run.assert_not_called()

    def test_never_launched_revoked_incarnation_needs_no_native_identity(self):
        self.prepare()
        self.lifetime_check.return_value = lifetime.Verdict(True, "never-launched")
        with patch.object(processes, "capture") as run:
            self.assertEqual(native_history.cleanup(self.crew)["reason"], "native-never-launched")
            run.assert_not_called()

    def test_captain_and_manifest_identity_mismatch_are_never_deleted(self):
        self.prepare()
        self.observe()
        with patch.object(processes, "capture") as run:
            self.crew.crew_id = "captain"
            self.assertEqual(
                native_history.cleanup(self.crew)["reason"], "captain-history-protected"
            )
            self.crew.crew_id = "jack"
            record = self.record()
            record["crew_id"] = "captain"
            store.write_json(native_history._path(self.crew), record)
            self.assertEqual(
                native_history.cleanup(self.crew)["reason"], "manifest-identity-mismatch"
            )
            run.assert_not_called()

    def test_automatic_unresolved_identity_retries_daily_but_dismiss_is_immediate(self):
        self.codex_launch()
        self.session.meta = {"crew": {}}
        with (
            patch.object(retirement.time, "time", return_value=1000) as clock,
            patch.object(codex_history, "inventory", return_value=({}, 0)) as scan,
        ):
            self.assertEqual(
                retirement.retry_history(self.session, automatic=True)[0]["state"], "pending"
            )
            self.assertEqual(retirement.retry_history(self.session, automatic=True), [])
            clock.return_value += 86400 - 1
            self.assertEqual(retirement.retry_history(self.session, automatic=True), [])
            self.assertEqual(scan.call_count, 1)
            clock.return_value += 1
            self.assertEqual(len(retirement.retry_history(self.session, automatic=True)), 1)
            self.assertEqual(scan.call_count, 2)
            self.assertEqual(len(retirement.retry_history(self.session, "jack")), 1)
            self.assertEqual(scan.call_count, 3)

    def test_changed_manifest_or_lifetime_bypasses_automatic_retry_delay(self):
        self.codex_launch()
        self.session.meta = {"crew": {}}
        with (
            patch.object(retirement.time, "time", return_value=1000),
            patch.object(codex_history, "inventory", return_value=({}, 0)) as scan,
        ):
            retirement.retry_history(self.session, automatic=True)
            record = self.record()
            record["reason"] = "new evidence"
            store.write_json(native_history._path(self.crew), record)
            self.assertEqual(len(retirement.retry_history(self.session, automatic=True)), 1)
            self.lifetime_read.return_value["native_returncode"] = 0
            self.assertEqual(len(retirement.retry_history(self.session, automatic=True)), 1)
            self.assertEqual(scan.call_count, 3)

    def test_incomplete_guardian_coverage_is_also_throttled_without_redeleting_root(self):
        self.codex_launch()
        identity = self.observe()
        self.session.meta = {"crew": {}}
        with (
            patch.object(retirement.time, "time", return_value=1000) as clock,
            patch.object(
                codex_history, "inventory", side_effect=CaptainError("unreadable")
            ) as scan,
            patch.object(
                processes, "capture", return_value=SimpleNamespace(returncode=0)
            ) as delete,
        ):
            outcome = retirement.retry_history(self.session, automatic=True)[0]
            self.assertEqual(outcome["deleted_ids"], [identity])
            self.assertEqual(outcome["state"], "complete")
            self.assertEqual(outcome["guardian_coverage"]["state"], "incomplete")
            self.assertEqual(retirement.retry_history(self.session, automatic=True), [])
            self.assertEqual(scan.call_count, 1)
            clock.return_value += 86400
            self.assertEqual(len(retirement.retry_history(self.session, automatic=True)), 1)
            self.assertEqual(scan.call_count, 2)
            self.assertEqual(delete.call_count, 1)

    def test_dismissed_and_superseded_incarnations_retry_but_live_roster_does_not(self):
        self.codex_launch()
        identity = self.observe()
        self.session.meta = {
            "crew": {"jack": {"incarnation_id": self.incarnation, "status": "working"}}
        }
        self.lifetime_check.return_value = lifetime.Verdict(False, "managed-group-alive")
        with patch.object(lifetime, "revoke") as revoke:
            self.assertEqual(retirement.retry_history(self.session), [])
            revoke.assert_not_called()
        self.session.meta["crew"]["jack"]["incarnation_id"] = uuid.uuid4().hex
        self.lifetime_check.return_value = lifetime.Verdict(False, "managed-group-alive")
        with patch.object(processes, "capture") as run:
            self.assertEqual(retirement.retry_history(self.session)[0]["state"], "pending")
            run.assert_not_called()
        self.lifetime_check.return_value = lifetime.Verdict(True, "owner-lost-group-absent")
        with patch.object(processes, "capture", return_value=SimpleNamespace(returncode=0)):
            self.assertEqual(retirement.retry_history(self.session)[0]["deleted_ids"], [identity])

    def test_retry_cleans_dead_current_roster_but_never_revokes_prepared_launch(self):
        self.codex_launch()
        identity = self.observe()
        self.session.meta = {
            "crew": {"jack": {"incarnation_id": self.incarnation, "status": "working"}}
        }
        self.lifetime_read.return_value.update(state="prepared", revoked=False)
        with patch.object(lifetime, "revoke") as revoke:
            self.assertEqual(retirement.retry_history(self.session), [])
            revoke.assert_not_called()
        self.lifetime_read.return_value["state"] = "exited"
        with (
            patch.object(lifetime, "revoke") as revoke,
            patch.object(processes, "capture", return_value=SimpleNamespace(returncode=0)),
        ):
            self.assertEqual(retirement.retry_history(self.session)[0]["deleted_ids"], [identity])
            revoke.assert_called_once_with(self.session, self.incarnation)
        self.assertEqual(self.session.meta["crew"]["jack"]["status"], "working")

    def test_retained_incarnation_blocks_pruning_after_name_reuse(self):
        self.prepare()
        self.crew.record["incarnation_id"] = uuid.uuid4().hex
        self.assertTrue(native_history.pending(self.session.directory))


class ManagedGrokChainTests(SessionCase):
    """The real grok preparation chain and its real v2 exit receipt, without mocks."""

    def setUp(self):
        super().setUp()
        self.session = sessions.session(
            self.project,
            {"workspace_id": "workspace", "pane_id": "captain"},
            session_id="a" * 32,
            create=True,
        )
        self.record = {"id": "jack", "provider": "grok", "incarnation_id": "b" * 32}
        self.session.meta["crew"]["jack"] = self.record
        store.write_json(self.session.meta_path, self.session.meta)
        self.crew = Crew("jack", self.record, self.session)
        self.enterContext(
            patch.dict(
                "os.environ",
                {
                    "GROK_HOME": str(self.root / "grok"),
                    "XDG_CONFIG_HOME": str(self.root / "config"),
                },
            )
        )
        self.enterContext(patch.object(native_history.shutil, "which", return_value="/mock/grok"))
        self.enterContext(patch.object(usage, "_prices", return_value={}))

    def test_grok_launch_prepares_and_v2_receipt_authorizes_initial_delete(self):
        history = native_history.prepare(
            self.crew, incarnation=self.record["incarnation_id"], project=self.project
        )
        self.assertEqual(set(history["env"]), {"GROK_HOME", "HOME", "XDG_CONFIG_HOME"})
        ref = lifetime.prepare(
            self.session,
            self.record,
            ["/mock/grok", *history["argv"]],
            {"CAPTAIN_CREW": "jack", **history["env"]},
            self.project,
        )
        with lifetime.claim(self.session, ref) as job:
            # The exact state shutdown leaves after a reaped guard and an absent group.
            job._guard, job._reaped = object(), True
            job.native_returncode = 0
            job._shutdown = lifetime.Verdict(True, "group-absent")
            self.assertTrue(job.finish().ok)
        lifetime.revoke(self.session, ref)
        receipt = lifetime.read(self.session, ref)
        self.assertNotIn("returncode", receipt)
        with patch.object(processes, "capture", return_value=SimpleNamespace(returncode=0)) as run:
            result = native_history.cleanup(self.crew)
        run.assert_called_once()
        self.assertEqual(run.call_args.args[1][:3], ["/mock/grok", "sessions", "delete"])
        self.assertEqual(result["deleted_ids"], result["session_ids"])
