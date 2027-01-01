"""A crew whose owner died without a receipt dismisses only once its native group is gone."""

import json
import os
import subprocess
import sys
import time
import uuid
from unittest.mock import patch

from home_isolation import SessionCase

from captain_barbossa import lifetime
from captain_barbossa.foundation import sessions, store
from captain_barbossa.foundation.runtime import CaptainError
from captain_barbossa.lifecycle import retirement


class LostOwnerDismissTests(SessionCase):
    def setUp(self):
        super().setUp()
        settings = self.project / ".captain"
        settings.mkdir()
        store.write_text(
            settings / "settings.toml",
            "[lifetime]\nstartup_timeout=5.0\n"
            "poll_interval=0.01\nterminate_timeout=0.1\nshutdown_timeout=2.0\n",
        )
        self.session = sessions.session(
            self.project,
            {"workspace_id": "workspace", "pane_id": "captain"},
            session_id="a" * 32,
            create=True,
        )
        # Unique, because the legacy sweep matches it in every live process.
        incarnation = uuid.uuid4().hex
        self.crew = {
            "id": "will",
            "incarnation_id": incarnation,
            "pane": "crew-pane",
            "tab": "tab",
            "terminal_id": "crew-terminal",
        }
        self.session.meta["crew"]["will"] = self.crew
        store.write_json(self.session.meta_path, self.session.meta)
        store.write_json(
            self.session.directory / "captain.json",
            {"pane": "captain", "terminal_id": "captain-terminal"},
        )
        self.path = self.session.directory / "lifetimes" / f"{incarnation}.json"

    def prepare(self, argv):
        ref = lifetime.prepare(self.session, self.crew, argv, {}, self.project)
        lifetime.bind(self.session, ref, self.crew)
        return ref

    def verdict(self, ref, scope):
        return lifetime.check(
            self.session,
            ref,
            crew_id="will",
            incarnation_id=ref,
            root=str(self.project),
            worktree=None,
            closure=False,
            scope=scope,
        )

    def record(self, **fields):
        record = store.read_json(self.path)
        record.update(fields)
        store.write_json(self.path, record)

    def test_killed_owner_and_vanished_pane_dismiss_with_group_proof_only(self):
        ref = self.prepare([sys.executable, "-c", "import time; time.sleep(30)"])
        code = (
            "import os,sys; from pathlib import Path; "
            "from captain_barbossa import lifetime; "
            "from captain_barbossa.foundation import sessions,store; "
            "p=Path(sys.argv[1]); s=sessions.Session(p,store.read_json(p/'session.json')); "
            "c=lifetime.claim(s,sys.argv[2]); job=c.__enter__(); "
            "job.start(detached=True); os._exit(0)"
        )
        subprocess.run(
            [sys.executable, "-c", code, str(self.session.directory), ref],
            check=True,
            timeout=10,
            capture_output=True,
            cwd=self.project,
        )
        group = lifetime.read(self.session, ref)["group"]
        self.assertIs(type(group), int)
        # The guard kills its group once the owner's lifeline closes.
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            lifetime._reap_group_zombies(group)
            try:
                os.killpg(group, 0)
            except ProcessLookupError:
                break
            time.sleep(0.05)
        else:
            self.fail("guard group outlived its owner")
        self.assertEqual(lifetime.read(self.session, ref)["state"], "claimed")
        with patch.object(
            lifetime.runtime, "herdr", side_effect=CaptainError("pane_not_found")
        ) as herdr:
            verdict = retirement.stop(self.session, ref)
        self.assertEqual(verdict, lifetime.Verdict(True, "owner-lost-group-absent"))
        self.assertEqual(herdr.call_args.args, ("pane", "get", "crew-pane"))
        self.assertEqual(lifetime.read(self.session, ref)["close_state"], "closed")
        # Native cleanup also excludes incarnation carriers outside the vanished group.
        self.assertEqual(
            self.verdict(ref, "native"), lifetime.Verdict(True, "owner-lost-group-absent")
        )
        self.assertEqual(self.verdict(ref, "worktree").reason, "descendant-escape-unexcluded")
        self.assertTrue(lifetime.pending(self.session.directory))

    def test_live_owner_surviving_group_guard_error_or_unrecorded_group_retain(self):
        ref = self.prepare(["native"])
        with lifetime.claim(self.session, ref):
            self.record(group=987654)
            lifetime.revoke(self.session, ref)
            self.assertEqual(self.verdict(ref, "group").reason, "missing-invalid-or-owned")
            self.assertFalse(self.verdict(ref, "native").ok)
        for alive in (None, PermissionError("recycled")):
            with (
                self.subTest(alive=alive),
                patch.object(lifetime.os, "killpg", side_effect=alive if alive else None),
            ):
                self.assertEqual(self.verdict(ref, "group").reason, "managed-group-alive")
                self.assertFalse(self.verdict(ref, "native").ok)
        absent = patch.object(lifetime.os, "killpg", side_effect=ProcessLookupError())
        with absent:
            self.assertTrue(self.verdict(ref, "group").ok)
            self.assertTrue(self.verdict(ref, "native").ok)
        self.record(guard_error=True)
        with absent:
            self.assertEqual(self.verdict(ref, "group").reason, "guard-reported-error")
            self.assertFalse(self.verdict(ref, "native").ok)
        self.record(guard_error=False, group=None)
        with absent, patch.object(lifetime.runtime, "herdr", return_value={"pane": {}}):
            self.assertEqual(self.verdict(ref, "group").reason, "exit-unknown")
            self.assertFalse(self.verdict(ref, "native").ok)

    def test_lost_owner_native_cleanup_requires_no_incarnation_carrier(self):
        ref = self.prepare(["native"])
        with lifetime.claim(self.session, ref):
            self.record(group=987654)
        lifetime.revoke(self.session, ref)
        with patch.object(lifetime.os, "killpg", side_effect=ProcessLookupError()):
            for result, reason in (
                (True, "incarnation-process-alive"),
                (False, "owner-lost-group-absent"),
            ):
                with (
                    self.subTest(result=result),
                    patch.object(lifetime, "_carried", return_value=result) as carried,
                ):
                    verdict = self.verdict(ref, "native")
                    self.assertEqual(verdict.reason, reason)
                    self.assertEqual(verdict.ok, not result)
                    carried.assert_called_once_with(ref)
            for error in (OSError("ps"), CaptainError("ps"), subprocess.TimeoutExpired("ps", 1)):
                with (
                    self.subTest(error=error),
                    patch.object(lifetime, "_carried", side_effect=error),
                ):
                    self.assertEqual(
                        self.verdict(ref, "native"), lifetime.Verdict(False, "exit-unknown")
                    )

    def test_missing_group_and_receipt_recover_only_after_terminal_and_process_absence(self):
        self.crew["herdr"] = "crew-server"
        store.write_json(self.session.meta_path, self.session.meta)
        ref = self.prepare(["native"])
        with lifetime.claim(self.session, ref):
            pass
        self.record(close_state="failed")
        with (
            patch.object(lifetime, "_carried", return_value=False),
            patch.object(
                lifetime.runtime, "herdr", side_effect=CaptainError("pane_not_found")
            ) as herdr,
        ):
            verdict = retirement.stop(self.session, ref)
        self.assertTrue(verdict.ok, verdict.reason)
        self.assertEqual(lifetime.read(self.session, ref)["close_state"], "closed")
        self.assertEqual(herdr.call_args.kwargs["endpoint"], "crew-server")
        self.assertFalse(self.verdict(ref, "native").ok)
        self.assertFalse(self.verdict(ref, "worktree").ok)

    def test_a_replacement_terminal_on_the_recorded_pane_counts_as_the_old_one_absent(self):
        ref = self.prepare(["native"])
        lifetime.revoke(self.session, ref)
        self.record(state="claimed", group=None)
        pane = lifetime.read(self.session, ref)["pane"]
        for live, ok in (({"terminal_id": pane["terminal_id"] + "-new"}, True), (pane, False)):
            with (
                self.subTest(live=live),
                patch.object(lifetime, "_carried", return_value=False),
                patch.object(lifetime.runtime, "herdr", return_value={"pane": live}),
            ):
                self.assertEqual(self.verdict(ref, "group").ok, ok)

    def test_missing_group_recovery_retains_live_or_uncertain_evidence(self):
        ref = self.prepare(["native"])
        lifetime.revoke(self.session, ref)
        self.record(state="claimed", group=None)
        for carrier, terminal in (
            (True, CaptainError("pane_not_found")),
            (CaptainError("sweep failed"), CaptainError("pane_not_found")),
            (False, {}),
            (False, CaptainError("transport unavailable")),
        ):
            with (
                self.subTest(carrier=carrier, terminal=terminal),
                patch.object(
                    lifetime,
                    "_carried",
                    side_effect=carrier if isinstance(carrier, Exception) else None,
                    return_value=carrier,
                ),
                patch.object(
                    lifetime.runtime,
                    "herdr",
                    side_effect=terminal if isinstance(terminal, Exception) else None,
                    return_value=terminal,
                ),
            ):
                self.assertFalse(self.verdict(ref, "group").ok)
        with (
            store.lock(lifetime._path(self.session, ref, ".owner")),
            patch.object(lifetime, "_carried", return_value=False),
            patch.object(lifetime.runtime, "herdr", side_effect=CaptainError("pane_not_found")),
        ):
            self.assertFalse(self.verdict(ref, "group").ok)

    def test_legacy_claim_without_group_releases_shared_scope_only_with_no_carrier(self):
        ref = self.prepare(["native"])
        with lifetime.claim(self.session, ref):
            pass
        lifetime.revoke(self.session, ref)
        self.assertIsNone(lifetime.read(self.session, ref)["group"])
        record = store.read_json(self.path)
        del record["group"]
        store.write_json(self.path, record)
        self.assertEqual(self.verdict(ref, "worktree").reason, "exit-unknown")
        self.assertEqual(self.verdict(ref, "native").reason, "exit-unknown")
        carrier = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            env={**os.environ, "CAPTAIN_INCARNATION": ref},
        )
        try:
            self.assertEqual(self.verdict(ref, "group").reason, "incarnation-process-alive")
        finally:
            carrier.kill()
            carrier.wait(timeout=5)
        failed = subprocess.CompletedProcess([], 1, b"", b"")
        with (
            patch.object(lifetime.subprocess, "run", return_value=failed),
            patch.object(lifetime, "_pids", side_effect=PermissionError("hidden")),
        ):
            self.assertEqual(self.verdict(ref, "group").reason, "exit-unknown")
        with patch.object(lifetime.runtime, "herdr", side_effect=CaptainError("pane_not_found")):
            verdict = retirement.stop(self.session, ref)
        self.assertEqual(verdict, lifetime.Verdict(True, "owner-lost-no-carrier"))

    def test_legacy_sweep_skips_only_the_environ_a_non_dumpable_process_hides(self):
        if not lifetime._LINUX or os.getuid() == 0:
            self.skipTest("Linux non-root /proc sweep")
        marker = uuid.uuid4().hex
        # Like systemd's sd-pam: same owner, environ unreadable, argv still readable.
        hidden = subprocess.Popen(
            [
                sys.executable,
                "-c",
                "import ctypes,time; ctypes.CDLL(None).prctl(4, 0, 0, 0, 0); "
                "print(flush=True); time.sleep(30)",
                marker,
            ],
            stdout=subprocess.PIPE,
        )
        self.addCleanup(hidden.communicate)
        self.addCleanup(hidden.kill)
        hidden.stdout.readline()
        with self.assertRaises(PermissionError), open(f"/proc/{hidden.pid}/environ", "rb") as f:
            f.read()
        self.assertTrue(lifetime._carried(marker))
        self.assertFalse(lifetime._carried(uuid.uuid4().hex))

    def test_guard_error_is_recorded_before_its_owner_can_be_lost(self):
        ref = self.prepare(["native"])
        with lifetime.claim(self.session, ref) as job:
            read_fd, write_fd = os.pipe()
            os.write(write_fd, json.dumps({"type": "error"}).encode() + b"\n")
            os.close(write_fd)
            os.set_blocking(read_fd, False)
            job._status = read_fd
            with self.assertRaises(CaptainError):
                job.poll()
        self.assertIs(lifetime.read(self.session, ref)["guard_error"], True)
