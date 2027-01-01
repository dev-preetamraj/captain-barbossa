"""Native lifetime uses inherited terminal descriptors and direct-child waits."""

import json
import os
import select
import signal
import subprocess
import sys
import time
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, call, patch

from home_isolation import SessionCase

from captain_barbossa import lifetime
from captain_barbossa.foundation import hosts, sessions, store
from captain_barbossa.foundation.herdr_app import HerdrApp
from captain_barbossa.foundation.host import TerminalIdentity
from captain_barbossa.foundation.runtime import CaptainError


class InteractiveLifetimeTests(SessionCase):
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
        self.crew = {"id": "will", "incarnation_id": "b" * 32}
        self.session.meta["crew"]["will"] = self.crew
        store.write_json(self.session.meta_path, self.session.meta)

    def prepare(self, argv=None, env=None):
        return lifetime.prepare(
            self.session, self.crew, argv or ["native"], env or {}, self.project
        )

    def native_verdict(self, ref):
        return lifetime.check(
            self.session,
            ref,
            crew_id="will",
            incarnation_id=ref,
            root=str(self.project),
            worktree=None,
            closure=False,
            scope="native",
        )

    def test_lost_writer_requires_absent_group_and_absent_incarnation_carriers(self):
        ref = self.prepare()
        record = lifetime.read(self.session, ref)
        record.update(state="claimed", revoked=True, group=987654)
        store.write_json(lifetime._path(self.session, ref), record)
        with (
            patch.object(lifetime, "_owner_predates_boot", return_value=False),
            patch.object(lifetime.os, "killpg", side_effect=ProcessLookupError),
            patch.object(lifetime, "_carried", return_value=[]) as carriers,
        ):
            self.assertTrue(self.native_verdict(ref).ok)
            carriers.return_value = [123]
            self.assertFalse(self.native_verdict(ref).ok)
            carriers.side_effect = CaptainError("scan unavailable")
            self.assertFalse(self.native_verdict(ref).ok)
        with (
            patch.object(lifetime, "_owner_predates_boot", return_value=False),
            patch.object(lifetime.os, "killpg", return_value=None),
        ):
            self.assertFalse(self.native_verdict(ref).ok)

    def test_native_unreported_exit_recovers_from_positive_process_absence(self):
        ref = self.prepare()
        record = lifetime.read(self.session, ref)
        record.update(
            state="exited",
            revoked=True,
            group=987654,
            receipt_version=2,
            native_returncode=None,
            shutdown={
                "scope": "managed-process-group",
                "state": "complete",
                "guard_reaped": True,
                "group_absent": True,
            },
        )
        store.write_json(lifetime._path(self.session, ref), record)
        with (
            patch.object(lifetime, "_owner_predates_boot", return_value=False),
            patch.object(lifetime.os, "killpg", side_effect=ProcessLookupError),
            patch.object(lifetime, "_carried", return_value=[]),
        ):
            self.assertEqual(self.native_verdict(ref).reason, "owner-lost-group-absent")

    def test_legacy_missing_group_requires_previous_boot_and_free_owner(self):
        ref = self.prepare()
        record = lifetime.read(self.session, ref)
        record.update(state="claimed", revoked=True)
        store.write_json(lifetime._path(self.session, ref), record)
        with patch.object(lifetime, "_owner_predates_boot", return_value=False):
            self.assertEqual(self.native_verdict(ref).reason, "exit-unknown")
        with (
            patch.object(lifetime, "_owner_predates_boot", return_value=True),
            patch.object(lifetime, "_carried", return_value=[]),
        ):
            self.assertEqual(self.native_verdict(ref).reason, "native-writer-previous-boot")
            with store.lock(lifetime._path(self.session, ref, ".owner"), timeout=0):
                self.assertFalse(self.native_verdict(ref).ok)

    def test_revoke_preserves_previous_boot_proof_before_rewriting_receipt(self):
        ref = self.prepare()
        record = lifetime.read(self.session, ref)
        record.update(state="claimed")
        store.write_json(lifetime._path(self.session, ref), record)
        with patch.object(lifetime, "_owner_predates_boot", return_value=True):
            lifetime.revoke(self.session, ref)
        with (
            patch.object(lifetime, "_owner_predates_boot", return_value=False),
            patch.object(lifetime, "_carried", return_value=[]),
        ):
            self.assertEqual(self.native_verdict(ref).reason, "native-writer-previous-boot")

    def test_previous_boot_never_overrides_a_live_carrier_or_failed_sweep(self):
        ref = self.prepare()
        record = lifetime.read(self.session, ref)
        record.update(state="claimed", revoked=True, group=987654, native_writer_previous_boot=True)
        store.write_json(lifetime._path(self.session, ref), record)
        with (
            patch.object(lifetime.os, "killpg", return_value=None),
            patch.object(lifetime, "_owner_predates_boot", return_value=True),
            patch.object(lifetime, "_carried", return_value=[123]) as carriers,
        ):
            self.assertEqual(
                self.native_verdict(ref), lifetime.Verdict(False, "managed-group-alive")
            )
            carriers.assert_called_once_with(ref)
            for error in (
                CaptainError("scan failed"),
                OSError("hidden"),
                subprocess.TimeoutExpired("ps", 1),
            ):
                carriers.side_effect = error
                self.assertFalse(self.native_verdict(ref).ok)
            carriers.side_effect = None
            carriers.return_value = []
            self.assertEqual(self.native_verdict(ref).reason, "native-writer-previous-boot")

    def test_boot_proof_requires_last_launch_write_as_well_as_owner_file(self):
        ref = self.prepare()
        path = lifetime._path(self.session, ref, ".owner")
        with (
            patch.object(lifetime, "_boot_time", return_value=100),
            patch.object(
                type(path),
                "stat",
                side_effect=[
                    Mock(st_mtime=1, st_ctime=1),
                    Mock(st_mtime=101, st_ctime=101),
                ],
            ),
        ):
            self.assertFalse(lifetime._owner_predates_boot(path))

    @unittest.skipUnless(sys.platform == "darwin" or sys.platform.startswith("linux"), "boot time")
    def test_boot_time_is_read_without_a_subprocess_or_sleep(self):
        with (
            patch.object(lifetime.subprocess, "run", side_effect=AssertionError),
            patch.object(lifetime.time, "sleep", side_effect=AssertionError),
        ):
            self.assertTrue(0 < lifetime._boot_time() < time.time())

    def test_app_close_requires_writer_receipt_and_preserves_uncertain_endpoint(self):
        terminal = TerminalIdentity("herdr-app", "/core.sock", "t2", "workspace", "tab", "pane")
        self.crew.update(
            tab="tab",
            pane="pane",
            terminal_id="t2",
            host=hosts.binding(HerdrApp("/app.sock"), terminal),
        )
        store.write_json(self.session.meta_path, self.session.meta)
        ref = self.prepare()
        lifetime.bind(self.session, ref, self.crew)
        store.write_json(
            self.session.directory / "captain.json",
            {"pane": "captain", "terminal_id": "t1"},
        )
        with (
            patch.object(lifetime, "check", return_value=lifetime.Verdict(False, "writer-live")),
            patch.object(lifetime, "_duration", return_value=0),
            patch.object(HerdrApp, "close") as close,
        ):
            self.assertFalse(lifetime.close(self.session, ref).ok)
            close.assert_not_called()
        with (
            patch.object(lifetime, "check", return_value=lifetime.Verdict(True, "stopped")),
            patch.object(lifetime.runtime, "herdr") as tui,
            patch.object(HerdrApp, "close", side_effect=CaptainError("unreachable")) as close,
        ):
            self.assertEqual(lifetime.close(self.session, ref).reason, "close-unconfirmed")
            close.assert_called_once_with(terminal)
            tui.assert_not_called()
            close.reset_mock(side_effect=True)
            self.assertTrue(lifetime.close(self.session, ref).ok)
            close.assert_called_once_with(terminal)
        self.assertEqual(lifetime.read(self.session, ref)["close_state"], "closed")

    def test_close_accepts_moved_tab_but_rejects_reused_terminal(self):
        ref = self.prepare()
        self.crew.update(tab="old", pane="pane", terminal_id="terminal")
        lifetime.bind(self.session, ref, self.crew)
        store.write_json(
            self.session.directory / "captain.json",
            {
                "pane": "captain",
                "terminal_id": "captain-terminal",
            },
        )
        actual = {**lifetime.read(self.session, ref)["pane"], "tab_id": "new"}
        with patch.object(lifetime, "check", return_value=lifetime.Verdict(True, "stopped")):
            with patch.object(
                lifetime.runtime,
                "herdr",
                return_value={"pane": {**actual, "terminal_id": "reused"}},
            ) as api:
                self.assertFalse(lifetime.close(self.session, ref).ok)
                self.assertFalse(
                    any(call.args[:2] == ("pane", "close") for call in api.call_args_list)
                )
            with patch.object(lifetime.runtime, "herdr", return_value={"pane": actual}) as api:
                self.assertTrue(lifetime.close(self.session, ref).ok)
                self.assertTrue(
                    any(call.args[:2] == ("pane", "close") for call in api.call_args_list)
                )

    def test_inherited_stdio_session_group_environment_and_signal_handlers(self):
        ref = self.prepare(env={"CAPTAIN_CREW": "will"})
        before = {
            sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
        }

        def started(job):
            job.native_returncode = -signal.SIGINT

        with (
            patch.dict(os.environ, {"NATIVE_SECRET": "inherited-only"}),
            patch.object(lifetime.ManagedJob, "start", autospec=True, side_effect=started) as start,
            patch.object(lifetime.ManagedJob, "poll", return_value=-signal.SIGINT),
            patch.object(
                lifetime.ManagedJob, "shutdown", return_value=lifetime.Verdict(True, "stopped")
            ),
            patch.object(
                lifetime.ManagedJob, "finish", return_value=lifetime.Verdict(True, "stopped")
            ),
        ):
            self.assertEqual(lifetime.run(self.session.directory, ref), -signal.SIGINT)
        start.assert_called_once()
        self.assertEqual(start.call_args.kwargs, {})
        self.assertEqual(before, {sig: signal.getsignal(sig) for sig in before})
        self.assertNotIn("NATIVE_SECRET", lifetime.read(self.session, ref)["env"])

    def test_actual_child_uses_existing_terminal_and_owned_foreground_group(self):
        output = self.project / "observed"
        script = (
            "import os,pathlib,json; text=input(); pathlib.Path('observed').write_text("
            "json.dumps([os.getsid(0),os.getpgrp(),os.tcgetpgrp(0),"
            "os.isatty(0),os.isatty(1),os.isatty(2),text,os.environ['CAPTAIN_CREW']]))"
        )
        ref = self.prepare([sys.executable, "-c", script], {"CAPTAIN_CREW": "will"})
        wrapper = (
            "import fcntl,json,os,sys,termios; from pathlib import Path; "
            "from captain_barbossa import lifetime; "
            "fcntl.ioctl(0,termios.TIOCSCTTY,0); "
            "before=termios.tcgetattr(0); result=lifetime.run(sys.argv[1],sys.argv[2]); "
            "assert os.tcgetpgrp(0)==os.getpgrp(); assert termios.tcgetattr(0)==before; "
            "Path('owner').write_text(json.dumps([os.getsid(0),os.getpgrp(),result]))"
        )
        master, slave = os.openpty()
        try:
            owner = subprocess.Popen(
                [sys.executable, "-c", wrapper, str(self.session.directory), ref],
                stdin=slave,
                stdout=slave,
                stderr=slave,
                start_new_session=True,
                cwd=self.project,
            )
            try:
                os.write(master, b"hello\n")
                # Drain the echo: an owner exiting with unread terminal output can block.
                deadline = time.monotonic() + 15
                while owner.poll() is None and time.monotonic() < deadline:
                    if select.select([master], [], [], 0.1)[0]:
                        os.read(master, 4096)
                self.assertEqual(owner.wait(timeout=1), 0)
            finally:
                if owner.poll() is None:
                    owner.kill()
                    owner.wait(timeout=5)
        finally:
            os.close(master)
            os.close(slave)
        native = json.loads(output.read_text())
        owner_state = json.loads((self.project / "owner").read_text())
        self.assertEqual(native[0], owner_state[0])
        self.assertNotEqual(native[1], owner_state[1])
        self.assertEqual(native[1], native[2])
        self.assertEqual(native[3:], [True, True, True, "hello", "will"])
        self.assertEqual(lifetime.read(self.session, ref)["state"], "exited")

    def test_failed_spawn_retains_unknown(self):
        ref = self.prepare()
        with patch.object(lifetime.subprocess, "Popen", side_effect=OSError("spawn failed")):
            with self.assertRaises(CaptainError), lifetime.claim(self.session, ref) as job:
                job.start(detached=True)
        self.assertEqual(lifetime.read(self.session, ref)["state"], "claimed")
        lifetime.revoke(self.session, ref)
        self.assertTrue(lifetime.pending(self.session.directory))
        with patch.object(lifetime.subprocess, "Popen") as popen:
            with self.assertRaises(CaptainError):
                lifetime.run(self.session.directory, ref)
            popen.assert_not_called()

    def test_shutdown_clears_subreaper_once_even_when_baseline_fails(self):
        for baseline in (set(), ValueError("baseline failed")):
            with self.subTest(baseline=baseline):
                self.crew["incarnation_id"] = uuid.uuid4().hex
                store.write_json(self.session.meta_path, self.session.meta)
                ref = self.prepare([sys.executable, "-c", "pass"])
                with (
                    patch.object(lifetime, "_LINUX", True),
                    patch.object(lifetime, "_subreaper") as subreaper,
                    patch.object(lifetime, "_live_children", side_effect=[baseline, set()]),
                    patch.object(lifetime, "_reap_group_zombies"),
                    lifetime.claim(self.session, ref) as job,
                ):
                    job.start(detached=True)
                    deadline = time.monotonic() + 5
                    while job.poll() is None and time.monotonic() < deadline:
                        time.sleep(0.01)
                    self.assertEqual(job.poll(), 0)
                    stopped = job.shutdown()
                    self.assertTrue(stopped.ok, stopped.reason)
                    self.assertEqual(job.shutdown(), stopped)
                    self.assertEqual(subreaper.call_args_list, [call(True), call(False)])
                    self.assertTrue(job.finish().ok)
                    receipt = lifetime.read(self.session, ref)["shutdown"]
                    self.assertEqual(
                        receipt["escape_state"],
                        "unverified" if isinstance(baseline, Exception) else "none-surviving",
                    )

    def test_failed_guard_spawn_clears_subreaper_without_success_receipt(self):
        ref = self.prepare()
        with (
            patch.object(lifetime, "_LINUX", True),
            patch.object(lifetime, "_subreaper") as subreaper,
            patch.object(lifetime, "_live_children", return_value=set()),
            patch.object(lifetime.subprocess, "Popen", side_effect=OSError("spawn failed")),
        ):
            with self.assertRaises(CaptainError), lifetime.claim(self.session, ref) as job:
                job.start(detached=True)
            self.assertEqual(subreaper.call_args_list, [call(True), call(False)])
        self.assertEqual(lifetime.read(self.session, ref)["state"], "claimed")

    def test_failed_subreaper_enable_does_not_attempt_reset(self):
        ref = self.prepare()
        with (
            patch.object(lifetime, "_LINUX", True),
            patch.object(lifetime, "_subreaper", side_effect=OSError("enable failed")) as subreaper,
            patch.object(lifetime.subprocess, "Popen", side_effect=OSError("spawn failed")),
            lifetime.claim(self.session, ref) as job,
        ):
            with self.assertRaises(CaptainError):
                job.start(detached=True)
            self.assertFalse(job.shutdown().ok)
            self.assertFalse(job.shutdown().ok)
            self.assertFalse(job.finish().ok)
            subreaper.assert_called_once_with(True)
        self.assertEqual(lifetime.read(self.session, ref)["state"], "claimed")

    def test_owner_waits_for_brief_liveness_probe(self):
        ref = self.prepare()

        def claim():
            with lifetime.claim(self.session, ref):
                return lifetime.read(self.session, ref)["state"]

        with ThreadPoolExecutor(max_workers=1) as pool:
            with store.lock(lifetime._path(self.session, ref, ".owner")):
                owner = pool.submit(claim)
                with self.assertRaises(TimeoutError):
                    owner.result(timeout=0.1)
            self.assertEqual(owner.result(timeout=2), "claimed")

    def test_busy_owner_cannot_be_claimed_twice(self):
        ref = self.prepare()
        with lifetime.claim(self.session, ref):
            started = time.monotonic()
            with self.assertRaises(CaptainError), lifetime.claim(self.session, ref):
                self.fail("second owner")
            self.assertLess(time.monotonic() - started, 2)

    def test_stale_incarnation_cannot_launch(self):
        ref = self.prepare()
        self.session.meta["crew"]["will"]["incarnation_id"] = "c" * 32
        store.write_json(self.session.meta_path, self.session.meta)
        with patch.object(lifetime.subprocess, "Popen") as popen:
            with self.assertRaises(CaptainError):
                lifetime.run(self.session.directory, ref)
            popen.assert_not_called()

    def test_lost_wait_does_not_record_exit(self):
        ref = self.prepare()
        with lifetime.claim(self.session, ref) as job:
            job._guard = Mock(pid=987654)
            job._guard.wait.side_effect = subprocess.TimeoutExpired("guard", 1)
            with (
                patch.object(lifetime.os, "killpg"),
                patch.object(job, "_drain"),
                patch.object(lifetime.time, "monotonic", side_effect=[0, 100, 100, 100]),
            ):
                self.assertFalse(job.shutdown().ok)
                self.assertFalse(job.finish().ok)
        lifetime.revoke(self.session, ref)
        self.assertTrue(lifetime.pending(self.session.directory))

    def test_real_owner_crash_never_becomes_exit_receipt(self):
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
        lifetime.revoke(self.session, ref)
        self.assertTrue(lifetime.pending(self.session.directory))

    def test_secrets_cannot_be_persisted_as_launch_overrides(self):
        for env in ({"API_KEY": "secret"}, {"CAPTAIN_AUTH_TOKEN": "secret"}, dict(os.environ)):
            with self.subTest(keys=list(env)[:2]), self.assertRaises(CaptainError):
                self.prepare(env=env)

    def test_surviving_term_ignoring_writer_needs_final_group_kill_before_receipt(self):
        ref = self.prepare()
        with lifetime.claim(self.session, ref) as job:
            job._guard = Mock(pid=987654)
            job._guard.wait.return_value = -signal.SIGKILL
            job.native_returncode = 0
            events = []

            def group_signal(group, signum):
                events.append((group, signum))
                if signum == 0:
                    raise ProcessLookupError()

            def reaped(**_):
                self.assertEqual(events[-1], (987654, signal.SIGKILL))
                events.append("reaped")
                return -signal.SIGKILL

            job._guard.wait.side_effect = reaped
            self.assertFalse(job.finish().ok)
            with (
                patch.object(lifetime.os, "killpg", side_effect=group_signal),
                patch.object(job, "_drain"),
                patch.object(lifetime.time, "monotonic", side_effect=[0, 1, 100, 100, 100]),
                patch.object(lifetime.time, "sleep"),
            ):
                self.assertTrue(job.shutdown().ok)
            self.assertEqual(
                events,
                [
                    (987654, signal.SIGTERM),
                    (987654, signal.SIGCONT),
                    (987654, signal.SIGKILL),
                    "reaped",
                    (987654, 0),
                ],
            )
            self.assertTrue(job.finish().ok)
        record = lifetime.read(self.session, ref)
        self.assertEqual(record["receipt_version"], 2)
        self.assertTrue(record["shutdown"]["group_absent"])

    def test_ordinary_descendant_outlives_native_until_managed_shutdown(self):
        writer = "import signal,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); print('ready',flush=True); time.sleep(30)"
        native = (
            "import subprocess,sys; "
            f"writer=subprocess.Popen([sys.executable,'-c',{writer!r}],stdout=subprocess.PIPE); "
            "assert writer.stdout.readline()==b'ready\\n'; print('survivor-ready',flush=True)"
        )
        ref = self.prepare([sys.executable, "-c", native])
        with lifetime.claim(self.session, ref) as job:
            job.start(detached=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.addCleanup(job.stdout.close)
            self.addCleanup(job.stderr.close)
            self.assertTrue(select.select([job.stdout], [], [], 5)[0])
            self.assertEqual(job.stdout.readline(), b"survivor-ready\n")
            for _ in range(3):
                if job.poll() is not None:
                    break
                self.assertTrue(select.select([job._status], [], [], 5)[0])
            self.assertEqual(job.native_returncode, 0)
            self.assertFalse(job.finish().ok)
            with patch.object(
                lifetime,
                "_duration",
                side_effect=lambda name: {
                    "terminate_timeout": 0.1,
                    "shutdown_timeout": 2.0,
                    "poll_interval": 0.01,
                }[name],
            ):
                stopped = job.shutdown()
            if stopped.ok:
                self.assertTrue(job.finish().ok)
                if sys.platform == "darwin":
                    # An in-group descendant is not an escape: worktree removal stays allowed.
                    shutdown = lifetime.read(self.session, ref)["shutdown"]
                    self.assertEqual(shutdown["escape_state"], "none-observed")
            else:
                # A host that has not reaped orphan zombies cannot prove group absence.
                self.assertEqual(stopped.reason, "managed-group-absence-unconfirmed")
                self.assertFalse(job.finish().ok)

    def permission_shutdown(self, disappears):
        ref = self.prepare()
        with lifetime.claim(self.session, ref) as job:
            job._guard = Mock(pid=987654)
            job._guard.wait.return_value = -signal.SIGKILL
            calls = []

            def signal_group(group, signum):
                self.assertEqual(group, 987654)
                calls.append(signum)
                if job._reaped:
                    self.assertEqual(signum, 0)
                if signum == 0 and disappears and calls.count(0) == 2:
                    raise ProcessLookupError()
                raise PermissionError(1, "zombie-only or inaccessible group")

            with (
                patch.object(lifetime.os, "killpg", side_effect=signal_group),
                patch.object(job, "_drain"),
                patch.object(lifetime, "_LINUX", False),
                patch.object(
                    lifetime, "_duration", side_effect=lambda name: int(name == "shutdown_timeout")
                ),
                patch.object(lifetime.time, "monotonic", side_effect=[0, 0, 0, 0, 0.1, 2]),
            ):
                result = job.shutdown()
            self.assertEqual(calls, [signal.SIGTERM, signal.SIGCONT, signal.SIGKILL, 0, 0])
            return result

    def test_shutdown_polls_eperm_until_esrch_without_signalling_after_reap(self):
        self.assertEqual(self.permission_shutdown(True), lifetime.Verdict(True, "group-absent"))

    def test_shutdown_eperm_until_deadline_is_unconfirmed_not_failed(self):
        self.assertEqual(
            self.permission_shutdown(False),
            lifetime.Verdict(False, "managed-group-absence-unconfirmed"),
        )

    def test_lost_owner_eperm_is_never_proof_of_death(self):
        with (
            patch.object(lifetime.os, "killpg", side_effect=PermissionError(1, "inaccessible")),
            patch.object(lifetime, "_carried") as carriers,
        ):
            result = lifetime._lost_owner({"group": 987654}, "native")
        self.assertEqual(result, lifetime.Verdict(False, "managed-group-alive"))
        carriers.assert_not_called()

    def test_reused_group_or_permission_error_retains_and_never_signals_after_reap(self):
        ref = self.prepare()
        with lifetime.claim(self.session, ref) as job:
            job._guard = Mock(pid=987654)
            job._guard.wait.return_value = -signal.SIGKILL
            calls = []

            def occupied(group, signum):
                calls.append(signum)
                if job._reaped:
                    self.assertEqual(signum, 0)
                    raise PermissionError("replacement group")

            with (
                patch.object(lifetime.os, "killpg", side_effect=occupied),
                patch.object(job, "_drain"),
                patch.object(lifetime.time, "monotonic", side_effect=[0, 100, 100, 100, 200]),
            ):
                self.assertFalse(job.shutdown().ok)
            self.assertFalse(job.finish().ok)
            self.assertEqual(calls[-1], 0)

    def test_guard_control_loss_surfaces_instead_of_looking_active(self):
        ref = self.prepare()
        with lifetime.claim(self.session, ref) as job:
            read_fd, write_fd = os.pipe()
            job._status = read_fd
            os.close(write_fd)
            with self.assertRaises(CaptainError):
                job.poll()
            self.assertFalse(job.finish().ok)

    def test_known_escaped_pipe_holder_blocks_finish(self):
        ref = self.prepare()
        with lifetime.claim(self.session, ref) as job:
            job._reaped = True
            job._shutdown = lifetime.Verdict(True, "group-absent")
            job.invalidate("escaped-pipe-holder")
            self.assertFalse(job.finish().ok)

    def test_terminal_restore_does_not_steal_replacement_foreground(self):
        ref = self.prepare()
        with lifetime.claim(self.session, ref) as job:
            job._terminal = (123, ["saved-attributes"])
            job._guard = Mock(pid=456)
            job._shutdown = lifetime.Verdict(False, "fixture")
            with (
                patch.object(lifetime.termios, "tcsetattr") as restore,
                patch.object(lifetime.os, "tcgetpgrp", return_value=789),
                patch.object(lifetime.os, "tcsetpgrp") as foreground,
            ):
                job._restore_terminal()
            restore.assert_called_once_with(0, lifetime.termios.TCSANOW, ["saved-attributes"])
            foreground.assert_not_called()

    def escaping_native(self):
        marker = self.project / "escapee"
        escapee = (
            "import os,sys,time; from pathlib import Path; "
            "Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(30)"
        )
        native = (
            "import subprocess,sys,time; from pathlib import Path; "
            f"subprocess.Popen([sys.executable,'-c',{escapee!r},{str(marker)!r}],"
            "start_new_session=True); "
            f"[time.sleep(0.01) for _ in range(500) if not Path({str(marker)!r}).exists()]; "
            "time.sleep(0.5)"
        )

        def kill():
            if marker.exists():
                try:
                    os.kill(int(marker.read_text()), signal.SIGKILL)
                except (ProcessLookupError, ValueError):
                    pass

        self.addCleanup(kill)
        return self.prepare([sys.executable, "-c", native])

    def stop_escaped(self, ref):
        with lifetime.claim(self.session, ref) as job:
            job.start(detached=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            for _ in range(1000):
                if job.poll() is not None:
                    break
                select.select([job._status], [], [], 0.05)
            self.assertEqual(job.native_returncode, 0)
            self.assertTrue(job.shutdown().ok)
            self.assertTrue(job.finish().ok)
        lifetime.revoke(self.session, ref)
        identity = {
            "crew_id": "will",
            "incarnation_id": ref,
            "root": str(self.project),
            "worktree": None,
        }
        receipt = lifetime.read(self.session, ref)["shutdown"]
        self.assertFalse(lifetime.check(self.session, ref, **identity).ok)
        self.assertTrue(
            lifetime.check(self.session, ref, **identity, closure=False, scope="native").ok
        )
        return receipt

    @unittest.skipUnless(sys.platform == "darwin", "Darwin descendant scan")
    def test_darwin_scan_sees_setsid_escape_and_retains_worktree_only(self):
        receipt = self.stop_escaped(self.escaping_native())
        self.assertEqual(
            (receipt["escape_evidence"], receipt["escape_state"]), ("descendant-scan", "observed")
        )

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux subreaper")
    def test_linux_subreaper_finds_surviving_setsid_escape(self):
        receipt = self.stop_escaped(self.escaping_native())
        self.assertEqual(
            (receipt["escape_evidence"], receipt["escape_state"]), ("subreaper", "survived")
        )

    def test_linux_receipt_reports_subreaped_survivors_or_unverified(self):
        for baseline, after, expected in (
            ({1}, {1}, "none-surviving"),
            ({1}, {1, 4242}, "survived"),
            (None, {1}, "unverified"),
        ):
            with self.subTest(expected=expected):
                self.crew["incarnation_id"] = uuid.uuid4().hex
                store.write_json(self.session.meta_path, self.session.meta)
                ref = self.prepare()
                with (
                    patch.object(lifetime, "_LINUX", True),
                    patch.object(lifetime, "_DARWIN", False),
                    patch.object(lifetime, "_subreaper"),
                    patch.object(lifetime, "_live_children", return_value=after),
                    lifetime.claim(self.session, ref) as job,
                ):
                    job._guard = Mock(pid=987654)
                    job._guard.wait.return_value = -signal.SIGKILL
                    job._baseline = baseline
                    job.native_returncode = 0

                    def group_signal(_group, signum):
                        if signum == 0:
                            raise ProcessLookupError()

                    with (
                        patch.object(lifetime.os, "killpg", side_effect=group_signal),
                        patch.object(job, "_drain"),
                        patch.object(lifetime.time, "monotonic", side_effect=[0, 100, 100, 100]),
                    ):
                        self.assertTrue(job.shutdown().ok)
                    self.assertTrue(job.finish().ok)
                shutdown = lifetime.read(self.session, ref)["shutdown"]
                self.assertEqual(shutdown["escape_evidence"], "subreaper")
                self.assertEqual(shutdown["escape_state"], expected)
