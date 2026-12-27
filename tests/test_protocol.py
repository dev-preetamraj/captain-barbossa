import contextlib
import io
import json
import os
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from captain_barbossa import memory
from captain_barbossa.commands import agents
from captain_barbossa.coordination import events, protocol
from captain_barbossa.coordination.crew import Crew
from captain_barbossa.foundation import sessions, store
from captain_barbossa.foundation.runtime import CaptainError
from captain_barbossa.native import eventlog
from captain_barbossa.native.pane import DRAFT_GATE, UNREADABLE_EXPIRY, UNREADABLE_GATE, Pane
from tests.home_isolation import SessionCase

# ProtocolTests.setUp stubs nudge_block, so a test of the gate itself restores this.
REAL_NUDGE_BLOCK = Pane.nudge_block


class ProtocolTests(SessionCase):
    def setUp(self):
        # Not super(): the classes below borrow this setUp with an unbound call.
        SessionCase.setUp(self)
        self.enterContext(contextlib.chdir(self.project))
        self.current = sessions.session(self.project, self.pane, create=True)
        self.directory = self.current.directory
        self.crew = Crew(
            "jack",
            {"name": "Jack", "agent": "jack", "provider": "codex", "incarnation_id": "first"},
            self.current,
        )
        self.current.meta["crew"]["jack"] = self.crew.record
        store.write_json(self.current.meta_path, self.current.meta)
        self.enterContext(patch.dict(os.environ, {"CAPTAIN_ROLE": "captain"}))
        self.enterContext(patch.object(Pane, "agent_status", return_value=None))
        self.enterContext(patch.object(Pane, "choice_modal", return_value=False))
        self.enterContext(patch.object(Pane, "lines", return_value=[]))
        # nudge/nudge_block are pane.py's, built concurrently; stub the doorbell for delivery.
        self.enterContext(patch.object(Pane, "nudge_block", return_value=None, create=True))
        self.enterContext(patch.object(Pane, "nudge", create=True))
        self.assignment = protocol.begin(self.crew, self.project, "original", ["src"], ["edit"])

    def test_reused_name_cannot_receive_previous_incarnation_mail(self):
        old = protocol.deliver(self.crew, "old task", initial=True, queue_only=True)
        self.crew.record.update(incarnation_id="second", status="started")
        store.write_json(self.current.meta_path, self.current.meta)
        protocol.begin(self.crew, self.project, "new task")
        new = protocol.deliver(self.crew, "new task", initial=True, queue_only=True)
        self.assertEqual([m["id"] for m in protocol.queued(self.directory, "jack")], [new])
        self.assertEqual(self.mail(old)["state"], "queued")  # retained for audit, never delivered
        with patch.object(Pane, "nudge") as nudge:
            protocol.drain(self.crew)
        self.assertNotIn("old task", nudge.call_args.args[1])

    def test_dismissed_incarnation_mail_is_not_deliverable(self):
        protocol.deliver(self.crew, "old task", initial=True, queue_only=True)
        self.crew.record["status"] = "dismissed"
        store.write_json(self.current.meta_path, self.current.meta)
        self.assertEqual(protocol.queued(self.directory, "jack"), [])

    def test_check_edit_gives_the_hook_verdict_for_unowned_checkout_files(self):
        assignment = {"state": "active", "actions": ["edit", "delete"], "paths": ["src"]}
        protocol.check_action(assignment, self.project, "edit", ["docs/new.md"])
        for path in ("AGENTS.md", str(self.project.parent / "elsewhere.txt")):
            with self.assertRaisesRegex(CaptainError, "outside-grant"):
                protocol.check_action(assignment, self.project, "edit", [path])
        with self.assertRaisesRegex(CaptainError, "outside-grant"):
            protocol.check_action(assignment, self.project, "delete", ["docs/new.md"])
        with self.assertRaisesRegex(CaptainError, "flagged-crew"):
            protocol.check_action(
                assignment, self.project, "edit", ["docs/new.md"], lambda paths: True
            )

    def test_held_by_other_ignores_self_and_finished_assignments(self):
        state = {
            "assignments": {
                "me": {"id": "me", "state": "active", "paths": ["docs"]},
                "old": {"id": "old", "state": "done", "paths": ["docs"]},
                "them": {"id": "them", "state": "active", "paths": ["src"]},
            }
        }
        root = self.project.resolve()
        held = lambda path: protocol.held_by_other(  # noqa: E731
            self.project, state, self.directory, "me", root, [path]
        )
        self.assertFalse(held("docs/a.md"))
        self.assertTrue(held("src/a.py"))

    def test_isolated_ownership_uses_registered_root_and_identity(self):
        from captain_barbossa.checkout import execution, worktrees

        isolated = self.project.parent / "isolated"
        isolated.mkdir()
        record = {
            "id": "will",
            "name": "Will",
            "incarnation_id": "isolated-incarnation",
            "worktree_id": "isolated-incarnation",
            "assignment_id": "isolated-assignment",
        }
        crew = Crew("will", record, self.current)
        registered = {
            "crew_id": "will",
            "incarnation_id": record["incarnation_id"],
            "assignment_id": record["assignment_id"],
            "project": str(self.project),
            "execution_root": str(isolated),
        }
        with patch.object(worktrees, "read", return_value=registered):
            assignment = protocol.begin(
                crew,
                self.project,
                "isolated edit",
                ["src"],
                ["edit"],
                assignment_id=record["assignment_id"],
            )
            self.assertEqual(assignment["paths"], ["src"])
            self.assertEqual(assignment["execution_root"], str(isolated))
            protocol.check_action(
                assignment, execution.root(self.current, record), "edit", ["src/a"]
            )
            with self.assertRaises(CaptainError):
                protocol.check_action(assignment, isolated, "edit", [str(self.project / "src/a")])
            with self.assertRaisesRegex(CaptainError, "worktree-handoff"):
                protocol.begin(crew, self.project, "replacement", ["src"], ["edit"])
            registered["incarnation_id"] = "someone-else"
            with self.assertRaisesRegex(CaptainError, "worktree-identity"):
                execution.root(self.current, record)

    def mail(self, message_id):
        crew_id, session = self.crew.crew_id, self.current
        return store.read_json(protocol.mail_dir(session.directory, crew_id) / f"{message_id}.json")

    def rendered(self, message_id):
        """What a crew without a delivery hook reads off its ring: identity plus body."""
        return protocol.render(self.current.directory, [self.mail(message_id)])

    def saved(self):
        return store.read_json(self.directory / "protocol.json")["assignments"][
            self.assignment["id"]
        ]

    def command(self, command, **values):
        args = SimpleNamespace(
            command=command, assignment=self.assignment["id"], incarnation="first", **values
        )
        return protocol.change(self.crew, args, self.project)

    def event(self, event):
        self.crew.events.parent.mkdir(exist_ok=True)
        with self.crew.events.open("a") as stream:
            stream.write(json.dumps(event) + "\n")

    def notices(self, code):
        assignment = protocol.active_assignment(self.crew)
        return [n for n in assignment["notices"] if code in n["summary"]]

    def test_a_codex_startup_screen_holds_the_ring_and_is_noticed_once(self):
        message_id = protocol.deliver(self.crew, "go", queue_only=True)
        with (
            patch.object(Pane, "nudge_block", return_value=UNREADABLE_GATE),
            patch.object(Pane, "startup_screen", return_value="Codex hook trust prompt"),
            patch.object(Pane, "nudge") as nudge,
        ):
            for _ in range(3):
                protocol.ring(self.crew, message_id)
        nudge.assert_not_called()
        self.assertEqual(protocol.last_ring(self.crew)["gate"], protocol.STARTUP_GATE)
        self.assertEqual(len(self.notices("[codex-hooks-untrusted]")), 1)
        self.assertEqual([m["id"] for m in protocol.unread(self.crew)], [message_id])
        # Once the screen clears the held mail rings as usual.
        with patch.object(Pane, "nudge") as nudge:
            protocol.ring(self.crew, message_id)
        nudge.assert_called_once()

    def turns(self, count):
        for _ in range(count):
            self.event({"type": "agent-turn-complete", "input-messages": ["go"]})
            while (response := protocol.poll(self.crew))["delivery_id"]:
                protocol.poll(self.crew, response["delivery_id"])

    def test_a_codex_turn_without_session_start_is_noticed_once(self):
        self.turns(3)
        self.assertEqual(len(self.notices("[codex-hooks-not-live]")), 1)

    def test_live_codex_hooks_are_not_noticed_even_across_a_handoff(self):
        self.event({"hook_event_name": "SessionStart"})
        self.turns(1)
        self.assertEqual(self.notices("[codex-hooks-not-live]"), [])
        self.finish()
        self.assignment = protocol.begin(
            self.crew, self.project, "next", handoff=self.assignment["id"]
        )
        # The native session's SessionStart predates the new assignment's offset.
        self.turns(1)
        self.assertEqual(self.notices("[codex-hooks-not-live]"), [])

    def finish(self, report="src/a.py changed; checks pass; nothing left"):
        """Done with its notification acknowledged, which is what dismissal requires."""
        self.command("done", report=report)
        protocol.poll(self.crew, protocol.poll(self.crew)["delivery_id"])

    def test_persist_before_single_send_and_preserve_original_task(self):
        first = protocol.deliver(self.crew, "original", initial=True)
        second = protocol.deliver(self.crew, "followup")
        saved = self.saved()
        self.assertEqual(saved["original_task"], "original")
        self.assertEqual([m["text"] for m in saved["messages"]], ["original", "followup"])
        self.assertEqual([m["delivery"] for m in saved["messages"]], ["sent", "sent"])
        self.assertEqual(len({m["id"] for m in saved["messages"]}), 2)
        for message_id, text in ((first, "original"), (second, "followup")):
            mail = self.mail(message_id)
            self.assertEqual(mail["state"], "queued")
            # The body is the captain's text alone; identity renders at read time.
            self.assertEqual(mail["text"], text)
        header = protocol.identity(saved)
        self.assertTrue(header.startswith(f"Crew name: Jack.\nAssignment {saved['id']}; "))

    def test_a_failed_enqueue_leaves_no_sent_message_and_allows_retry(self):
        real_write_json = protocol.write_json
        mail_directory = protocol.mail_dir(self.directory, self.crew.crew_id)

        def flaky(path, data):
            if path.is_relative_to(mail_directory):
                raise OSError("disk full")
            real_write_json(path, data)

        with patch.object(protocol, "write_json", side_effect=flaky):
            with self.assertRaises(OSError):
                protocol.deliver(self.crew, "original", initial=True)
        self.assertEqual(self.saved()["messages"][0]["delivery"], "prepared")
        self.assertEqual(protocol.unread(self.crew), [])
        with self.assertRaisesRegex(CaptainError, "delivery-pending"):
            self.command("done", report="No changes")
        message_id = protocol.deliver(self.crew, "original", initial=True)
        self.assertEqual(self.mail(message_id)["state"], "queued")
        self.assertEqual([m["text"] for m in self.saved()["messages"]], ["original"])

    def test_a_refused_ring_never_loses_the_mail(self):
        with (
            patch.object(Pane, "nudge_block", return_value="cooldown"),
            patch.object(Pane, "nudge") as nudge,
        ):
            message_id = protocol.deliver(self.crew, "original", initial=True)
        nudge.assert_not_called()
        self.assertEqual(self.saved()["messages"][0]["delivery"], "sent")
        self.assertEqual(self.mail(message_id)["state"], "queued")

    def test_a_dead_pane_bounces_the_mail_instead_of_losing_it(self):
        with patch.object(Pane, "nudge", side_effect=CaptainError("pane not found")):
            message_id = protocol.deliver(self.crew, "original", initial=True)
        self.assertEqual(self.saved()["messages"][0]["delivery"], "sent")
        mail = self.mail(message_id)
        self.assertEqual(mail["state"], "bounced")
        self.assertIn("pane not found", mail["reason"])
        response = protocol.poll(self.crew)
        self.assertEqual(response["status"], "bounced")
        self.assertIn(message_id, response["summary"])

    def test_ring_holds_on_a_broken_doorbell_without_bouncing(self):
        with patch.object(Pane, "nudge", side_effect=AttributeError("no nudge yet")):
            message_id = protocol.deliver(self.crew, "original", initial=True)
        self.assertEqual(self.saved()["messages"][0]["delivery"], "sent")
        self.assertEqual(self.mail(message_id)["state"], "queued")

    def test_poll_drains_held_mail_at_most_once_per_cooldown(self):
        clock = [1000.0]
        with (
            patch.object(protocol.time, "time", side_effect=lambda: clock[0]),
            patch.object(Pane, "nudge_block", return_value="cooldown"),
            patch.object(Pane, "nudge") as nudge,
        ):
            message_id = protocol.deliver(self.crew, "original", initial=True)
            nudge.assert_not_called()
        with (
            patch.object(protocol.time, "time", side_effect=lambda: clock[0]),
            patch.object(Pane, "nudge_block", return_value=None),
            patch.object(Pane, "nudge") as nudge,
        ):
            protocol.poll(self.crew)
            nudge.assert_not_called()
            clock[0] += protocol.DRAIN_INTERVAL + 1
            protocol.poll(self.crew)
            protocol.poll(self.crew)
            nudge.assert_called_once_with(self.crew, self.rendered(message_id))

    def test_a_landed_ring_is_not_repeated_by_the_next_poll(self):
        """The delivery ring already landed, so a wait a second later must not nudge again."""
        clock = [1000.0]
        with (
            patch.object(protocol.time, "time", side_effect=lambda: clock[0]),
            patch.object(Pane, "nudge") as nudge,
        ):
            message_id = protocol.deliver(self.crew, "original", initial=True)
            body = self.rendered(message_id)
            nudge.assert_called_once_with(self.crew, body)
            self.assertEqual(
                store.read_json(protocol.drain_stamp(self.crew)),
                {
                    "id": message_id,
                    "at": 1000.0,
                    "landed": True,
                    "gate": None,
                    "bodies": [message_id],
                },
            )
            clock[0] += protocol.DRAIN_INTERVAL + 1
            protocol.poll(self.crew)
            nudge.assert_called_once_with(self.crew, body)
            # Still unread much later: ring again, so a pane that died after the nudge bounces.
            clock[0] += protocol.DRAIN_LANDED_INTERVAL
            protocol.poll(self.crew)
            self.assertEqual(nudge.call_count, 2)
            nudge.assert_called_with(self.crew, None)

    def held_drain(self, clock):
        """One poll under a frozen clock with the user's draft on the composer.

        Each poll acknowledges whatever the last one reported, the way a captain's wait does.
        """
        with (
            patch.object(protocol.time, "time", side_effect=lambda: clock[0]),
            patch.object(Pane, "nudge_block", return_value=DRAFT_GATE),
            patch.object(Pane, "nudge") as nudge,
        ):
            response = protocol.poll(self.crew, ack=getattr(self, "last_delivery", None))
        self.last_delivery = response["delivery_id"]
        nudge.assert_not_called()
        return response

    def held_notices(self):
        return [n for n in self.saved()["notices"] if n["status"] == "held"]

    def test_a_draft_held_ring_escalates_once_and_never_again(self):
        clock = [1000.0]
        with (
            patch.object(protocol.time, "time", side_effect=lambda: clock[0]),
            patch.object(Pane, "nudge_block", return_value=DRAFT_GATE),
            patch.object(Pane, "nudge"),
        ):
            message_id = protocol.deliver(self.crew, "original", initial=True)
        stamp = store.read_json(protocol.drain_stamp(self.crew))
        self.assertEqual(
            (stamp["gate"], stamp["held_since"], stamp["noticed"]), (DRAFT_GATE, 1000.0, False)
        )

        clock[0] += protocol.DRAIN_INTERVAL + 1
        self.held_drain(clock)
        self.assertEqual(self.held_notices(), [])

        clock[0] = 1000.0 + protocol.HELD_NOTICE_INTERVAL
        self.assertEqual(self.held_drain(clock)["status"], "held")
        self.assertEqual(len(self.held_notices()), 1)
        summary = self.held_notices()[0]["summary"]
        for part in ("Jack", message_id, DRAFT_GATE, "5 min"):
            self.assertIn(part, summary)
        self.assertTrue(store.read_json(protocol.drain_stamp(self.crew))["noticed"])

        for _ in range(2):
            clock[0] += protocol.DRAIN_INTERVAL + 1
            self.held_drain(clock)
        self.assertEqual(len(self.held_notices()), 1)

    def test_a_landed_ring_never_notices_a_hold(self):
        clock = [1000.0]
        with (
            patch.object(protocol.time, "time", side_effect=lambda: clock[0]),
            patch.object(Pane, "nudge_block", return_value=DRAFT_GATE),
            patch.object(Pane, "nudge"),
        ):
            protocol.deliver(self.crew, "original", initial=True)
        clock[0] += protocol.HELD_NOTICE_INTERVAL
        with (
            patch.object(protocol.time, "time", side_effect=lambda: clock[0]),
            patch.object(Pane, "nudge_block", return_value=None),
            patch.object(Pane, "nudge") as nudge,
        ):
            protocol.poll(self.crew)
        nudge.assert_called_once()
        stamp = store.read_json(protocol.drain_stamp(self.crew))
        self.assertTrue(stamp["landed"])
        self.assertNotIn("held_since", stamp)
        self.assertEqual(self.held_notices(), [])
        # A later hold of the same message starts its clock over rather than escalating at once.
        clock[0] += protocol.DRAIN_LANDED_INTERVAL
        self.held_drain(clock)
        self.assertEqual(self.held_notices(), [])
        self.assertEqual(store.read_json(protocol.drain_stamp(self.crew))["held_since"], clock[0])

    def test_a_hold_past_a_float_only_stamp_still_escalates_once(self):
        clock = [1000.0]
        with (
            patch.object(protocol.time, "time", side_effect=lambda: clock[0]),
            patch.object(Pane, "nudge_block", return_value=DRAFT_GATE),
            patch.object(Pane, "nudge"),
        ):
            protocol.deliver(self.crew, "original", initial=True)
        store.write_json(protocol.drain_stamp(self.crew), clock[0])
        clock[0] += protocol.HELD_NOTICE_INTERVAL
        self.held_drain(clock)
        # The bare float carries no message id, so this hold is new: no notice yet.
        self.assertEqual(self.held_notices(), [])
        clock[0] += protocol.HELD_NOTICE_INTERVAL
        self.held_drain(clock)
        self.assertEqual(len(self.held_notices()), 1)

    def test_drain_tolerates_a_float_only_stamp_from_an_older_session(self):
        clock = [1000.0]
        stamp = protocol.drain_stamp(self.crew)
        with patch.object(protocol.time, "time", side_effect=lambda: clock[0]):
            with patch.object(Pane, "nudge"):
                protocol.deliver(self.crew, "original", initial=True)
            store.write_json(stamp, clock[0])
            with patch.object(Pane, "nudge") as nudge:
                protocol.poll(self.crew)
            nudge.assert_not_called()
            clock[0] += protocol.DRAIN_INTERVAL + 1
            with patch.object(Pane, "nudge") as nudge:
                protocol.poll(self.crew)
            nudge.assert_called_once()
            self.assertTrue(store.read_json(stamp)["landed"])

    def test_poll_does_not_drain_when_there_is_no_unread_mail(self):
        with patch.object(Pane, "nudge") as nudge:
            protocol.poll(self.crew)
        nudge.assert_not_called()

    def test_a_process_crash_during_the_ring_still_leaves_the_message_sent_and_mailed(self):
        with patch.object(Pane, "nudge", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                protocol.deliver(self.crew, "original", initial=True)
        message = self.saved()["messages"][0]
        self.assertEqual(message["delivery"], "sent")
        self.assertEqual(self.mail(message["id"])["state"], "queued")

    def test_one_question_correlated_answer_and_explicit_done(self):
        asked = self.command("ask", question="Which path?")
        with self.assertRaisesRegex(CaptainError, "one question"):
            self.command("ask", question="Another?")
        with self.assertRaisesRegex(CaptainError, "pending question"):
            self.command("done", report="finished")
        with self.assertRaises(CaptainError):
            protocol.deliver(self.crew, "wrong", question_id="old")
        message_id = protocol.deliver(self.crew, "src", question_id=asked["question_id"])
        protocol.receipt(self.crew.session.directory, self.crew.crew_id, [message_id])
        self.command("done", report="src/a.py changed; test passed; nothing left")
        self.assertEqual(self.saved()["state"], "done")
        first = protocol.poll(self.crew)
        self.assertEqual(first["status"], "asked")
        second = protocol.poll(self.crew, first["delivery_id"])
        self.assertEqual(second["status"], "done")
        self.assertEqual(protocol.poll(self.crew), second)
        self.assertIsNone(protocol.poll(self.crew, second["delivery_id"])["delivery_id"])
        with self.assertRaisesRegex(CaptainError, "dismiss the crew or hand off"):
            protocol.poll(self.crew)

    def attempt(self):
        try:
            return protocol.poll(self.crew)
        except CaptainError as error:
            return error

    def test_native_approval_is_delivered_once_and_offsets_wait_for_ack(self):
        self.event({"hook_event_name": "PermissionRequest"})
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(lambda _: self.attempt(), range(2)))
        left, right = outcomes
        self.assertEqual(left, right)
        self.assertEqual(left["status"], "awaiting_approval")
        self.assertEqual(self.saved()["state"], "working")
        self.assertEqual(self.saved()["offset"], 0)
        with self.assertRaises(CaptainError):
            protocol.poll(self.crew, "wrong")
        protocol.poll(self.crew, left["delivery_id"])
        self.assertEqual(self.saved()["offset"], self.crew.events.stat().st_size)
        self.assertIsNone(protocol.poll(self.crew, left["delivery_id"])["delivery_id"])

    def test_native_inactivity_never_notifies_and_done_is_the_one_completion(self):
        """Regression: an empty `idle` from Stop woke the captain before the crew's done."""
        self.event({"hook_event_name": "SessionStart"})
        self.event({"hook_event_name": "Stop", "last_assistant_message": ""})
        self.assertIsNone(protocol.poll(self.crew)["delivery_id"])
        protocol.deliver(self.crew, "followup")
        self.event({"hook_event_name": "Stop"})
        self.event({"type": "agent-turn-complete"})
        self.assertIsNone(protocol.poll(self.crew)["delivery_id"])
        self.command("done", report="src/a.py changed; checks pass; nothing left")
        report = protocol.poll(self.crew)
        self.assertEqual(report["status"], "done")
        final = protocol.poll(self.crew, report["delivery_id"])
        self.assertEqual((final["status"], final["delivery_id"]), ("idle", None))
        self.assertEqual(self.saved()["generation"], 1)

    def test_wait_holds_through_quiet_idle_and_refuses_a_finished_assignment(self):
        self.event({"hook_event_name": "Stop"})
        self.assertEqual(protocol.wait(self.crew, 0)["status"], "timeout")
        self.command("done", report="src/a.py changed; checks pass; nothing left")
        report = protocol.wait(self.crew, 0)
        self.assertEqual(report["status"], "done")
        self.assertEqual(protocol.wait(self.crew, 0, report["delivery_id"])["status"], "idle")
        with self.assertRaisesRegex(CaptainError, "dismiss the crew or hand off"):
            protocol.wait(self.crew, 0)

    def test_only_providers_with_modal_fallback_keep_notifying(self) -> None:
        for provider in ("claude", "unknown", None):
            with self.subTest(provider=provider):
                self.crew.record["provider"] = provider
                with patch.object(Pane, "choice_modal", side_effect=AssertionError("pane read")):
                    self.assertEqual(protocol.poll(self.crew)["status"], "working")
        for provider in ("codex", "pi", "grok"):
            with self.subTest(provider=provider):
                self.crew.record["provider"] = provider
                # A modal cleared and raised again is news twice; codex signals nothing else.
                for _ in range(2):
                    with patch.object(Pane, "choice_modal", return_value=True):
                        blocked = protocol.poll(self.crew)
                    self.assertEqual(blocked["status"], "awaiting_approval")
                    protocol.poll(self.crew, blocked["delivery_id"])
                    with patch.object(Pane, "choice_modal", return_value=False):
                        self.assertIsNone(protocol.poll(self.crew)["delivery_id"])

    def test_a_wait_loop_reads_the_pane_once_a_half_minute_but_starts_at_once(self):
        self.crew.record["provider"] = "codex"
        elapsed = 0.0

        def advance(seconds):
            nonlocal elapsed
            elapsed += seconds

        with (
            patch.object(protocol.time, "monotonic", side_effect=lambda: elapsed),
            patch.object(protocol.time, "sleep", side_effect=advance),
            patch.object(Pane, "choice_modal", return_value=False) as modal,
        ):
            self.assertEqual(protocol.wait(self.crew, 0)["status"], "timeout")
            self.assertEqual(modal.call_count, 1)
            self.assertEqual(protocol.wait(self.crew, 70)["status"], "timeout")
            self.assertEqual(modal.call_count, 4)
        self.assertGreaterEqual(elapsed, 70)

    def test_wait_all_uses_the_same_deadline_and_modal_throttle(self):
        elapsed = 0.0

        def advance(seconds):
            nonlocal elapsed
            elapsed += seconds

        with (
            patch.object(protocol.time, "monotonic", side_effect=lambda: elapsed),
            patch.object(protocol.time, "sleep", side_effect=advance) as sleep,
            patch.object(protocol, "poll", return_value={"delivery_id": None}) as poll,
        ):
            self.assertEqual(protocol.wait_all(self.current, 0)["status"], "timeout")
            self.assertEqual(poll.call_count, 1)
            sleep.assert_not_called()
            poll.reset_mock()
            self.assertEqual(protocol.wait_all(self.current, 60.5)["status"], "timeout")
        self.assertEqual(elapsed, 60.5)
        self.assertEqual(sum(call.kwargs["modal"] for call in poll.call_args_list), 3)
        self.assertEqual(sleep.call_args.args, (0.5,))

    def test_hookless_approval_includes_native_prompt_text(self):
        prompt = ["Run git push origin main?", "1. Allow", "2. Deny"]
        with (
            patch.object(Pane, "choice_modal", return_value=True),
            patch.object(Pane, "lines", return_value=prompt),
        ):
            response = protocol.wait(self.crew, 0)
        self.assertEqual(response["status"], "awaiting_approval")
        self.assertIn("git push origin main", response["summary"])
        self.assertIn("no policy verdict", response["summary"])

    def test_a_second_approval_event_is_not_swallowed_by_the_first(self):
        self.event({"hook_event_name": "PermissionRequest"})
        first = protocol.poll(self.crew)
        self.assertEqual(first["status"], "awaiting_approval")
        protocol.poll(self.crew, first["delivery_id"])
        self.event({"hook_event_name": "PermissionRequest"})
        second = protocol.poll(self.crew)
        self.assertEqual(second["status"], "awaiting_approval")
        self.assertNotEqual(first["delivery_id"], second["delivery_id"])

    def test_an_event_reported_approval_is_not_repeated_by_the_live_modal_check(self):
        self.crew.record["provider"] = "codex"
        self.event({"hook_event_name": "PermissionRequest"})
        first = protocol.poll(self.crew)
        self.assertEqual(first["status"], "awaiting_approval")
        with patch.object(Pane, "choice_modal", return_value=True):
            protocol.poll(self.crew, first["delivery_id"])
            # Same still-open prompt the event already reported; must not notify twice.
            self.assertIsNone(protocol.poll(self.crew)["delivery_id"])
        with patch.object(Pane, "choice_modal", return_value=False):
            self.assertIsNone(protocol.poll(self.crew)["delivery_id"])
        with patch.object(Pane, "choice_modal", return_value=True):
            second = protocol.poll(self.crew)
        self.assertEqual(second["status"], "awaiting_approval")

    def test_message_retries_are_idempotent_after_intervening_messages(self):
        first = protocol.deliver(self.crew, "original", initial=True)
        protocol.deliver(self.crew, "second")
        with patch.object(protocol, "ring") as ring:
            self.assertEqual(protocol.deliver(self.crew, "original", initial=True), first)
        ring.assert_not_called()
        self.assertEqual(len(self.saved()["messages"]), 2)

    def test_an_unchanged_checkpoint_leaves_protocol_json_untouched(self):
        path = self.directory / "protocol.json"
        before = (path.stat().st_ino, path.stat().st_mtime_ns)
        with protocol.checkpoint(self.directory) as state:
            self.assertTrue(protocol.active(state, self.crew)["paths"])
        after = path.stat()
        self.assertEqual(before, (after.st_ino, after.st_mtime_ns))

    def test_a_nested_change_in_a_checkpoint_is_persisted(self):
        with protocol.checkpoint(self.directory) as state:
            protocol.active(state, self.crew)["paths"].append("docs")
        self.assertIn("docs", self.saved()["paths"])

    def test_a_checkpoint_creates_missing_state(self):
        directory = self.root / "fresh"
        with protocol.checkpoint(directory):
            pass
        self.assertEqual(
            store.read_json(directory / "protocol.json"),
            {"active": {}, "assignments": {}, "next_ordinal": 1},
        )

    def test_a_failed_checkpoint_writes_nothing(self):
        path = self.directory / "protocol.json"
        before = path.read_bytes()
        with self.assertRaises(RuntimeError), protocol.checkpoint(self.directory) as state:
            state["active"].clear()
            raise RuntimeError
        self.assertEqual(path.read_bytes(), before)

    def test_stale_assignment_incarnation_and_foreign_actor_are_refused(self):
        for assignment, incarnation in (("old", "first"), (self.assignment["id"], "old")):
            with self.subTest(assignment=assignment, incarnation=incarnation):
                with protocol.checkpoint(self.directory) as state:
                    with self.assertRaises(CaptainError):
                        protocol.active(state, self.crew, assignment, incarnation)
        with patch.dict(
            os.environ,
            {"CAPTAIN_ROLE": "crew", "CAPTAIN_CREW": "will", "CAPTAIN_INCARNATION": "first"},
        ):
            with self.assertRaises(CaptainError):
                self.command("done", report="forged")

    def test_done_hands_over_unread_mail_before_refusing(self):
        """`done` pre-empts Stop delivery, so it prints the body itself."""
        asked = self.command("ask", question="Which path?")
        # Mid-turn, so the busy crew holds the ring and the body has not landed.
        with patch.object(Pane, "nudge_block", return_value="agent not idle"):
            protocol.deliver(self.crew, "src", question_id=asked["question_id"])
        out = io.StringIO()
        with (
            contextlib.redirect_stderr(out),
            self.assertRaisesRegex(CaptainError, "run done again"),
        ):
            self.command("done", report="src/a.py changed; tests pass; nothing left")
        self.assertIn("src", out.getvalue())
        self.assertIn("Crew name: Jack.", out.getvalue())
        # The refusal stamped the receipt, so the retry needs no manual read.
        self.assertEqual(protocol.unread(self.crew), [])
        self.command("done", report="src/a.py changed; tests pass; nothing left")
        self.assertEqual(self.saved()["state"], "done")

    def test_done_prints_mail_before_a_receipt_mirror_failure(self):
        with patch.object(Pane, "nudge_block", return_value="agent not idle"):
            protocol.deliver(self.crew, "Please check the migration notes.")
        out = io.StringIO()

        def fail_mirror(*args):
            self.assertEqual(protocol.unread(self.crew), [])
            self.assertIn("Please check the migration notes.", out.getvalue())
            flush.assert_called_once()
            raise OSError("receipt mirror failed")

        with (
            contextlib.redirect_stderr(out),
            patch.object(out, "flush", wraps=out.flush) as flush,
            patch.object(protocol, "mirror", side_effect=fail_mirror),
            self.assertRaisesRegex(OSError, "receipt mirror failed"),
        ):
            self.command("done", report="src/a.py changed; tests pass; nothing left")

    def test_wait_returns_the_acked_done_idle_instead_of_raising_on_the_next_pass(self):
        self.command("done", report="src/a.py changed; checks pass; nothing left")
        report = protocol.wait(self.crew, 0)
        self.assertEqual(report["status"], "done")
        with patch.object(protocol.time, "sleep", side_effect=AssertionError("wait looped again")):
            final = protocol.wait(self.crew, 5, report["delivery_id"])
        self.assertEqual(final["status"], "idle")
        self.assertIsNone(final["delivery_id"])

    def test_wait_text_after_an_acked_done_says_to_dismiss_or_hand_off(self):
        self.command("done", report="src/a.py changed; checks pass; nothing left")
        report = protocol.wait(self.crew, 0)
        args = SimpleNamespace(
            name="Jack", all=False, json=False, timeout=0, ack=report["delivery_id"], session=None
        )
        out = io.StringIO()
        with (
            patch.object(agents.Crew, "for_args", return_value=(self.current, self.crew)),
            contextlib.redirect_stdout(out),
        ):
            agents.wait_crew(args, self.pane, self.project)
        self.assertIn("Jack idle:  (done acknowledged; dismiss or hand off)", out.getvalue())
        self.assertNotIn("nothing pending", out.getvalue())

    def test_check_refusals_carry_codes(self):
        for action, path, code in (
            ("commit", ["src/a"], "action-not-granted"),
            ("edit", ["AGENTS.md"], "outside-grant"),
        ):
            with self.subTest(code=code), self.assertRaisesRegex(CaptainError, rf"^\[{code}\]"):
                self.command("check", action=action, path=path)

    def test_an_owned_path_may_lie_outside_the_project_but_never_somewhere_protected(self):
        outside = (self.root / "elsewhere" / "notes.md").resolve()
        self.assertEqual(protocol.owned_paths(self.project, [str(outside)]), [outside.as_posix()])
        home = Path.home()
        with patch.dict(os.environ, {"CODEX_HOME": str(self.root / "codex-home")}):
            for value in (
                "/",
                str(home),
                str(self.project.parent),
                str(self.root / "elsewhere" / ".git" / "config"),
                str(self.root / "elsewhere" / ".GIT" / "config"),
                str(self.project / ".CAPTAIN" / "settings.toml"),
                str(store.state_root() / "x"),
                str(store.state_root()).upper() + "/x",
                str(store.temp_root()),
                str(home / ".captain" / "settings.toml"),
                str(home / ".claude" / "settings.json"),
                str(home / ".claude.json"),
                str(home / ".codex"),
                str(self.root / "codex-home" / "config.toml"),
                str(home / ".pi" / "agent"),
                str(home / ".grok"),
            ):
                with (
                    self.subTest(value=value),
                    self.assertRaisesRegex(CaptainError, "protected-path"),
                ):
                    protocol.owned_paths(self.project, [value])

    def test_outside_dirs_never_widen_a_file_grant_to_its_parent(self):
        home_file = (Path.home() / "notes.md").resolve()
        self.assertEqual(protocol.owned_paths(self.project, [home_file]), [home_file.as_posix()])
        self.assertEqual(protocol.outside_dirs(self.project, [home_file.as_posix()]), [])
        directory = self.root / "elsewhere"
        directory.mkdir()
        file = directory / "notes.md"
        file.write_text("notes", encoding="utf-8")
        self.assertEqual(protocol.outside_dirs(self.project, [file.as_posix()]), [])
        self.assertEqual(
            protocol.outside_dirs(self.project, [directory.as_posix()]), [directory.as_posix()]
        )

    def test_an_outside_owned_path_is_checked_and_contended_from_any_root(self):
        outside = (self.root / "elsewhere").resolve()
        with protocol.checkpoint(self.directory) as state:
            protocol.active(state, self.crew)["paths"] = ["src", outside.as_posix()]
        self.command("check", action="edit", path=[str(outside / "a.md")])
        with self.assertRaisesRegex(CaptainError, "outside-grant"):
            self.command("check", action="edit", path=[str(self.root / "other.md")])
        other = Crew(
            "will", {"name": "Will", "agent": "will", "incarnation_id": "second"}, self.current
        )
        # Another execution root still writes the same absolute file.
        self.enterContext(
            patch("captain_barbossa.coordination.protocol.root", return_value=self.root / "wt")
        )
        with self.assertRaisesRegex(CaptainError, "owned-path-conflict"):
            protocol.begin(other, self.project, "task", [str(outside / "a.md")], ["edit"])
        other.record["worktree_id"] = "w"
        with self.assertRaisesRegex(CaptainError, "worktree-outside"):
            protocol.begin(other, self.project, "task", [str(outside / "a.md")], ["edit"])

    def test_placeholder_catches_unfilled_slots_not_prose_about_code(self):
        for task in (
            "Fix TBD",
            "TODO: write the goal",
            "Do <describe the goal>",
            "Do <TASK>",
            "Do <GOAL_HERE>",
            "Do {{goal}}",
        ):
            with self.subTest(task=task):
                self.assertTrue(protocol.PLACEHOLDER.search(task))
        for task in (
            "Return Vec<String> from parse",
            'Render <div class="x"> and <br /> safely',
            "Mail <dev@example.com> on failure",
            "Grep for 'TODO' and `FIXME` markers, say a todo is fine",
            "Compare a < b and c > d",
            "Accept a <T> generic",
        ):
            with self.subTest(task=task):
                self.assertFalse(protocol.PLACEHOLDER.search(task))

    def test_paths_actions_overlap_and_reported_handoff(self):
        self.command("check", action="edit", path=["src/file.py"])
        for action, path in (
            ("edit", ["AGENTS.md"]),
            ("commit", ["src/a"]),
            ("edit", ["../escape"]),
            ("edit", []),
        ):
            with self.subTest(action=action, path=path), self.assertRaises(CaptainError):
                self.command("check", action=action, path=path)
        other = Crew(
            "will", {"name": "Will", "agent": "will", "incarnation_id": "second"}, self.crew.session
        )
        with self.assertRaisesRegex(CaptainError, "overlap"):
            protocol.begin(other, self.project, "task", ["src/nested"])
        with self.assertRaisesRegex(CaptainError, "handoff"):
            protocol.begin(self.crew, self.project, "new task")
        self.command("done", report="handoff: no files changed; checks passed")
        with self.assertRaisesRegex(CaptainError, "Acknowledge"):
            protocol.begin(self.crew, self.project, "new task", handoff=self.assignment["id"])
        response = protocol.poll(self.crew)
        protocol.poll(self.crew, response["delivery_id"])
        self.crew.record["outside_dirs"] = []
        outside = self.root / "elsewhere"
        outside.mkdir()
        with self.assertRaisesRegex(CaptainError, "launch-directories"):
            protocol.begin(
                self.crew,
                self.project,
                "new task",
                [str(outside)],
                ["edit"],
                handoff=self.assignment["id"],
            )
        new = protocol.begin(self.crew, self.project, "new task", handoff=self.assignment["id"])
        self.assertNotEqual(new["id"], self.assignment["id"])
        self.assertEqual(self.saved()["original_task"], "original")

    def test_handoff_carries_claimed_paths(self):
        with protocol.checkpoint(self.directory) as state:
            state["assignments"][self.assignment["id"]]["claimed"] = ["src/a.py"]
        self.command("done", report="handoff: no files changed; checks passed")
        response = protocol.poll(self.crew)
        protocol.poll(self.crew, response["delivery_id"])
        new = protocol.begin(self.crew, self.project, "next", handoff=self.assignment["id"])
        self.assertEqual(new["claimed"], ["src/a.py"])
        fresh = protocol.begin(
            Crew("will", {"name": "Will", "agent": "will", "incarnation_id": "w"}, self.current),
            self.project,
            "other",
            ["docs"],
        )
        self.assertEqual(fresh["claimed"], [])

    def test_symlink_escape_legacy_and_partial_events(self):
        (self.project / "escape").symlink_to(self.root, target_is_directory=True)
        # A symlink out of the project is recorded as where it resolves, never as itself.
        self.assertEqual(
            protocol.owned_paths(self.project, ["escape/x"]), [(self.root / "x").as_posix()]
        )
        with self.assertRaisesRegex(CaptainError, "protected-path"):
            protocol.owned_paths(self.project, ["escape"])
        legacy = Crew("old", {"name": "Old", "agent": "old"}, self.crew.session)
        with self.assertRaisesRegex(CaptainError, "Legacy"):
            protocol.poll(legacy)
        self.crew.events.parent.mkdir()
        self.crew.events.write_bytes(b"x" * 1000)
        self.assertEqual(protocol.poll(self.crew)["status"], "working")
        self.assertEqual(protocol.active_assignment(self.crew)["scan_offset"], 0)
        with self.crew.events.open("ab") as stream:
            stream.write(b'\n{"hook_event_name":"PermissionRequest"}\n')
        self.assertEqual(protocol.poll(self.crew)["status"], "awaiting_approval")

    def test_timeout_has_fixed_json_shape_and_no_delivery(self):
        response = protocol.wait(self.crew, 0)
        self.assertEqual(
            set(response), {"status", "delivery_id", "crew", "assignment_id", "summary"}
        )
        self.assertEqual(response["status"], "timeout")
        self.assertIsNone(response["delivery_id"])

    def test_unread_mail_is_oldest_first_and_receipt_marks_it_read(self):
        first = protocol.deliver(self.crew, "original", initial=True)
        second = protocol.deliver(self.crew, "followup")
        self.assertEqual([m["id"] for m in protocol.unread(self.crew)], [first, second])
        protocol.receipt(self.crew.session.directory, self.crew.crew_id, [first])
        self.assertEqual([m["id"] for m in protocol.unread(self.crew)], [second])
        read = self.mail(first)
        self.assertEqual(read["state"], "read")
        self.assertIsNotNone(read["read_at"])
        # A bounced message is not resurrected by a later receipt.
        protocol.bounce(self.crew, second, "pane not found")
        protocol.receipt(self.crew.session.directory, self.crew.crew_id, [second])
        self.assertEqual(self.mail(second)["state"], "bounced")

    def test_a_read_receipt_advances_the_assignment_message_and_reads_again_change_nothing(self):
        first = protocol.deliver(self.crew, "original", initial=True)
        second = protocol.deliver(self.crew, "followup")
        protocol.receipt(self.crew.session.directory, self.crew.crew_id, [first])
        self.assertEqual([m["delivery"] for m in self.saved()["messages"]], ["read", "sent"])
        before = self.saved()
        protocol.receipt(self.crew.session.directory, self.crew.crew_id, [first])
        self.assertEqual(self.saved(), before)
        protocol.receipt(self.crew.session.directory, self.crew.crew_id, [second])
        self.assertEqual([m["delivery"] for m in self.saved()["messages"]], ["read", "read"])

    def test_a_read_receipt_lands_on_the_assignment_the_mail_names(self):
        message_id = protocol.deliver(self.crew, "original", initial=True)
        path = protocol.mail_dir(self.directory, self.crew.crew_id) / f"{message_id}.json"
        record = store.read_json(path)
        record["assignment_id"] = "retired"
        store.write_json(path, record)
        protocol.receipt(self.crew.session.directory, self.crew.crew_id, [message_id])
        self.assertEqual(self.mail(message_id)["state"], "read")
        self.assertEqual(self.saved()["messages"][0]["delivery"], "sent")

    def test_dismiss_names_the_blocker_that_actually_holds(self):
        self.crew.record.update(pane="w1:p2", assignment_id=self.assignment["id"])
        store.write_json(self.current.meta_path, self.current.meta)
        args = SimpleNamespace(session=self.current.meta["id"], name="Jack")

        def refuse(pattern):
            with patch.object(agents.runtime, "herdr") as send:
                with self.assertRaisesRegex(CaptainError, pattern):
                    agents.dismiss_crew(args, self.pane, self.project)
            for call in send.call_args_list:
                self.assertEqual(call.args[:2], ("pane", "get"))

        message_id = protocol.deliver(self.crew, "original", initial=True)
        protocol.receipt(self.crew.session.directory, self.crew.crew_id, [message_id])
        refuse("Jack has no done report")
        self.command("done", report="src/a.py changed; checks pass; nothing left")
        refuse(r"Jack has 1 unacknowledged notification\(s\)")

    def test_dismiss_of_acked_done_shared_crew_ignores_dirty_owned_files(self):
        self.crew.record.update(pane="w1:p2", assignment_id=self.assignment["id"])
        store.write_json(self.current.meta_path, self.current.meta)
        args = SimpleNamespace(session=self.current.meta["id"], name="Jack", confirm_unlanded=False)
        message_id = protocol.deliver(self.crew, "original", initial=True)
        protocol.receipt(self.crew.session.directory, self.crew.crew_id, [message_id])
        self.finish()
        (self.project / "src").mkdir(exist_ok=True)
        (self.project / "src" / "a.py").write_text("a = 2\n")
        with (
            patch.object(protocol, "unlanded", return_value=[]) as landing,
            patch.object(agents.runtime, "herdr", return_value={}) as send,
        ):
            agents.dismiss_crew(args, self.pane, self.project)
        send.assert_any_call("pane", "close", "w1:p2")
        self.assertEqual(landing.call_args.kwargs, {"ignore_uncommitted": True})
        meta = store.read_json(self.current.meta_path)
        self.assertEqual(meta["crew"]["jack"]["status"], "dismissed")


class HookDeliveryTests(unittest.TestCase):
    """A crew whose own hook delivers its mail: nothing of the body crosses a terminal."""

    def setUp(self):
        ProtocolTests.setUp(self)
        self.crew.record["provider"] = "claude"

    def test_the_doorbell_carries_no_payload(self):
        with patch.object(Pane, "nudge") as nudge:
            protocol.deliver(self.crew, "original", initial=True)
            nudge.assert_called_once_with(self.crew, None)

    def test_a_retry_doorbell_is_the_same_call_as_the_first(self):
        """Nothing to branch on, so a repeat is a no-op rather than a retyped assignment."""
        clock = [1000.0]
        with (
            patch.object(protocol.time, "time", side_effect=lambda: clock[0]),
            patch.object(Pane, "nudge") as nudge,
        ):
            protocol.deliver(self.crew, "original", initial=True)
            clock[0] += protocol.DRAIN_LANDED_INTERVAL + 1
            protocol.drain(self.crew)
            self.assertEqual(nudge.call_args_list, [nudge.call_args_list[0]] * 2)

    def test_queue_only_waits_for_the_session_start_hook(self):
        """Recruit queues before launch so SessionStart hands the task over, then rings."""
        with patch.object(Pane, "nudge") as nudge:
            message_id = protocol.deliver(self.crew, "original", initial=True, queue_only=True)
            nudge.assert_not_called()
            self.assertFalse(protocol.drain_stamp(self.crew).exists())
            queued = protocol.queued(self.directory, self.crew.crew_id)
            self.assertEqual([message["id"] for message in queued], [message_id])
            protocol.ring(self.crew, message_id)
            nudge.assert_called_once_with(self.crew, None)

    def test_only_hook_mail_uses_a_wake_line_without_a_command(self) -> None:
        from captain_barbossa.native.pane import WAKE_LINE, inbox_line

        self.assertEqual(inbox_line(self.crew), WAKE_LINE)
        self.assertNotIn("inbox", WAKE_LINE)
        for provider in ("codex", "pi", "grok", "unknown", None):
            with self.subTest(provider=provider):
                self.crew.record["provider"] = provider
                self.assertIn("inbox jack", inbox_line(self.crew))
        self.crew.record.pop("provider")
        self.assertIn("inbox jack", inbox_line(self.crew))


class EchoGraceTests(unittest.TestCase):
    """A composer read right after our own ring may be showing that ring, not a human."""

    def setUp(self):
        ProtocolTests.setUp(self)

    def test_a_draft_inside_the_grace_window_starts_no_hold(self):
        clock = [1000.0]
        with (
            patch.object(protocol.time, "time", side_effect=lambda: clock[0]),
            patch.object(Pane, "nudge_block", return_value=None),
        ):
            message_id = protocol.deliver(self.crew, "original", initial=True)
        landed = store.read_json(protocol.drain_stamp(self.crew))
        self.assertTrue(landed["landed"])
        clock[0] += protocol.ECHO_GRACE - 0.5
        with (
            patch.object(protocol.time, "time", side_effect=lambda: clock[0]),
            patch.object(Pane, "nudge_block", return_value=DRAFT_GATE),
        ):
            protocol.ring(self.crew, message_id)
        # Unchanged: no hold clock was started against a crew that already has its doorbell.
        self.assertEqual(store.read_json(protocol.drain_stamp(self.crew)), landed)

    def test_a_draft_past_the_grace_window_does_hold(self):
        clock = [1000.0]
        with (
            patch.object(protocol.time, "time", side_effect=lambda: clock[0]),
            patch.object(Pane, "nudge_block", return_value=None),
        ):
            message_id = protocol.deliver(self.crew, "original", initial=True)
        clock[0] += protocol.ECHO_GRACE + 1
        with (
            patch.object(protocol.time, "time", side_effect=lambda: clock[0]),
            patch.object(Pane, "nudge_block", return_value=DRAFT_GATE),
            patch.object(Pane, "draft", return_value="half a sentence"),
        ):
            protocol.ring(self.crew, message_id)
        record = store.read_json(protocol.drain_stamp(self.crew))
        self.assertEqual(record["gate"], DRAFT_GATE)
        self.assertFalse(record["landed"])
        self.assertEqual(record["draft"], "half a sentence")


class BusyRingTests(unittest.TestCase):
    """A busy crew holds the ring whatever its provider; its mail waits for the boundary."""

    def setUp(self):
        ProtocolTests.setUp(self)
        self.enterContext(patch.object(Pane, "nudge_block", REAL_NUDGE_BLOCK))

    def gate(self, provider, status, composer=None):
        self.crew.record["provider"] = provider
        with (
            patch.object(Pane, "agent_status", return_value=status),
            patch.object(Pane, "lines", return_value=[]),
            patch.object(Pane, "_gate", return_value=composer),
        ):
            return self.crew.pane.nudge_block(self.crew)

    def test_a_busy_crew_holds_the_ring_whatever_its_provider(self):
        for provider in ("claude", "codex", "pi", "grok"):
            with self.subTest(provider=provider):
                self.assertEqual(self.gate(provider, "working"), "agent not idle")

    def test_an_idle_crew_is_rung(self):
        for provider in ("claude", "codex"):
            with self.subTest(provider=provider):
                self.assertIsNone(self.gate(provider, "idle"))

    def test_an_approval_prompt_holds_the_ring(self):
        self.assertEqual(self.gate("claude", "blocked"), "approval prompt")

    def test_a_human_draft_holds_the_ring(self):
        self.assertEqual(self.gate("claude", "idle", DRAFT_GATE), DRAFT_GATE)

    def test_an_unreadable_composer_is_its_own_gate_not_a_draft(self):
        """A pane still painting at launch must not read as a human mid-sentence."""
        self.assertEqual(self.gate("claude", "idle", UNREADABLE_GATE), UNREADABLE_GATE)


class UnreadableComposerTests(unittest.TestCase):
    """Regression: a pane still painting at launch held a crew's whole task as a user draft.

    Seen live: `{"landed": false, "gate": "user draft", "draft": ""}` against a crew that
    had never drawn a composer we could parse, so its doorbell waited out DRAFT_EXPIRY.
    """

    def setUp(self):
        ProtocolTests.setUp(self)

    def test_empty_and_unreadable_are_different_facts(self):
        for text, gate in ((None, UNREADABLE_GATE), ("", None), ("half a sentence", DRAFT_GATE)):
            with self.subTest(text=text):
                with patch.object(Pane, "_composer", return_value=(text, [])):
                    self.assertEqual(self.crew.pane._gate("claude"), gate)
                    self.assertEqual(self.crew.pane.draft("claude"), text)
                    # Still fail-closed: an unreadable composer is never typed into blind.
                    self.assertEqual(self.crew.pane.draft_pending("claude"), gate is not None)

    def test_an_unreadable_composer_never_expires_into_a_prompt(self):
        clock = [1000.0]
        with (
            patch.object(protocol.time, "time", side_effect=lambda: clock[0]),
            patch.object(Pane, "nudge_block", return_value=UNREADABLE_GATE),
            patch.object(Pane, "draft", return_value=None),
            patch.object(Pane, "nudge") as nudge,
        ):
            message_id = protocol.deliver(self.crew, "original", initial=True)
            held = store.read_json(protocol.drain_stamp(self.crew))
            self.assertEqual(
                (held["gate"], held["draft_gate"], held["draft"], held["draft_since"]),
                (UNREADABLE_GATE, UNREADABLE_GATE, None, 1000.0),
            )
            self.assertFalse(held["landed"])
            nudge.assert_not_called()
            clock[0] += UNREADABLE_EXPIRY + 1
            protocol.ring(self.crew, message_id)
        nudge.assert_not_called()
        self.assertFalse(store.read_json(protocol.drain_stamp(self.crew))["landed"])
        with (
            patch.object(Pane, "nudge_block", return_value=None),
            patch.object(Pane, "nudge") as clear,
        ):
            protocol.ring(self.crew, message_id)
        clear.assert_called_once()

    def test_a_human_draft_still_holds_after_half_an_hour(self):
        clock = [1000.0]
        with (
            patch.object(protocol.time, "time", side_effect=lambda: clock[0]),
            patch.object(Pane, "nudge_block", return_value=DRAFT_GATE),
            patch.object(Pane, "draft", return_value="half a sentence"),
            patch.object(Pane, "nudge") as nudge,
        ):
            message_id = protocol.deliver(self.crew, "original", initial=True)
            clock[0] += 3600
            protocol.ring(self.crew, message_id)
        nudge.assert_not_called()
        self.assertEqual(store.read_json(protocol.drain_stamp(self.crew))["gate"], DRAFT_GATE)

    def drained_after_unreadable_expiry(self, gate, draft):
        """Gate calls made by deliver's ring, then by a drain just past UNREADABLE_EXPIRY."""
        clock = [1000.0]
        with (
            patch.object(protocol.time, "time", side_effect=lambda: clock[0]),
            patch.object(Pane, "nudge_block", return_value=gate) as block,
            patch.object(Pane, "draft", return_value=draft),
            patch.object(Pane, "nudge"),
        ):
            protocol.deliver(self.crew, "original", initial=True)
            clock[0] += UNREADABLE_EXPIRY + 1
            protocol.drain(self.crew)
        return block.call_count

    def test_drain_retries_an_unreadable_hold_on_its_own_expiry(self):
        """Seen live: every claude ring waited DRAIN_INTERVAL (30s), not the gate's 15s."""
        self.assertEqual(self.drained_after_unreadable_expiry(UNREADABLE_GATE, None), 2)

    def test_drain_keeps_the_ordinary_cooldown_for_a_draft(self):
        self.assertEqual(self.drained_after_unreadable_expiry(DRAFT_GATE, "half a sentence"), 1)


class StalledCrewTests(unittest.TestCase):
    """Regression: a hook-delivered crew was handed its task, never woke, and nothing said so.

    Seen live: the receipt the crew's own SessionStart hook stamps emptied drain's unread
    queue 0.56s after the mail was queued, so the held doorbell was never retried and
    `wait` reported nothing for the whole session against an idle pane.
    """

    saved = ProtocolTests.saved
    event = ProtocolTests.event

    def setUp(self):
        ProtocolTests.setUp(self)
        self.crew.record["provider"] = "claude"
        store.write_json(self.current.meta_path, self.current.meta)

    def hook(self, kind):
        """Claude's own hook entry: the event is appended, then the mail it carries receipted."""
        self.crew.events.parent.mkdir(exist_ok=True)
        with contextlib.redirect_stdout(io.StringIO()):
            events.append_event([str(self.crew.events), json.dumps({"hook_event_name": kind})])

    def hand_over(self, gate=UNREADABLE_GATE):
        """Deliver mail behind a held doorbell, then let the crew's own hook stamp the receipt."""
        draft = None if gate == UNREADABLE_GATE else "half a sentence"
        with (
            patch.object(Pane, "nudge_block", return_value=gate),
            patch.object(Pane, "draft", return_value=draft),
        ):
            message_id = protocol.deliver(self.crew, "original", initial=True)
        protocol.receipt(self.directory, self.crew.crew_id, [message_id])
        self.assertEqual(protocol.unread(self.crew), [])
        self.assertEqual(self.saved()["messages"][0]["delivery"], "read")
        return message_id

    def backdate(self):
        """Age the ring stamp past the drain cooldown, as a polling captain would."""
        stamp = protocol.drain_stamp(self.crew)
        record = store.read_json(stamp)
        record["at"] = time.time() - protocol.DRAIN_INTERVAL - 1
        store.write_json(stamp, record)
        return stamp

    def later(self, seconds=protocol.ACTIVATION_WINDOW):
        return patch.object(protocol.time, "time", return_value=time.time() + seconds)

    def test_a_delivered_body_with_no_turn_is_reported_once(self):
        self.hand_over()
        self.assertIsNone(protocol.poll(self.crew)["delivery_id"])  # inside the window
        with self.later():
            stalled = protocol.poll(self.crew)
            self.assertEqual(stalled["status"], "needs_attention")
            self.assertIn("has started no turn", stalled["summary"])
            protocol.poll(self.crew, stalled["delivery_id"])
            self.assertIsNone(protocol.poll(self.crew)["delivery_id"])

    def test_a_started_turn_is_what_clears_the_report(self):
        self.hand_over()
        self.event({"hook_event_name": "UserPromptSubmit"})
        with self.later():
            self.assertIsNone(protocol.poll(self.crew)["delivery_id"])
        self.assertTrue(self.saved()["messages"][0]["activated"])

    def test_a_session_start_alone_is_not_a_started_turn(self):
        protocol.deliver(self.crew, "original", initial=True)
        self.hook("SessionStart")
        self.assertEqual(self.saved()["messages"][0]["delivery"], "read")
        with self.later():
            self.assertEqual(protocol.poll(self.crew)["status"], "needs_attention")
        self.assertNotIn("activated", self.saved()["messages"][0])

    def test_mail_a_prompt_hook_delivers_has_started_its_turn(self):
        """Regression: the hook appends UserPromptSubmit before its receipt, so the landed
        offset sat after the turn's own start and a long first thought read as stalled."""
        protocol.deliver(self.crew, "original", initial=True)
        self.hook("UserPromptSubmit")
        with self.later():
            self.assertIsNone(protocol.poll(self.crew)["delivery_id"])
        self.assertTrue(self.saved()["messages"][0]["activated"])
        self.assertFalse(protocol.stalled(self.crew, self.saved()))

    def test_a_followup_needs_a_turn_of_its_own(self):
        """Regression: one assignment-wide turn flag vouched for every later message."""
        self.crew.record["provider"] = "codex"
        protocol.deliver(self.crew, "original", initial=True)
        self.event({"hook_event_name": "PreToolUse"})
        protocol.poll(self.crew)
        protocol.deliver(self.crew, "followup")
        with self.later():
            stalled = protocol.poll(self.crew)
        self.assertEqual(stalled["status"], "needs_attention")
        first, second = self.saved()["messages"]
        self.assertEqual((first.get("activated"), second.get("activated")), (True, None))

    def test_a_held_doorbell_is_still_retried_after_the_receipt(self):
        """Delivery is not liveness: a stamped receipt must not end the retries."""
        message_id = self.hand_over()
        stamp = self.backdate()
        with patch.object(Pane, "nudge") as nudge:
            protocol.drain(self.crew)
        nudge.assert_called_once()
        retried = store.read_json(stamp)
        self.assertEqual((retried["id"], retried["landed"]), (message_id, True))

    def test_a_landed_doorbell_that_started_no_turn_is_retried_too(self):
        """Seen twice on fresh crew: the wake line was typed into a TUI still painting at
        launch, so the ring read as landed while the composer went back to its placeholder,
        and the receipt had already emptied the queue that would have retried it."""
        message_id = self.hand_over(gate=None)
        self.event({"hook_event_name": "SessionStart"})
        self.assertTrue(store.read_json(protocol.drain_stamp(self.crew))["landed"])
        stamp = self.backdate()
        with patch.object(Pane, "nudge") as nudge:
            protocol.drain(self.crew)
        nudge.assert_called_once()
        self.assertEqual(store.read_json(stamp)["id"], message_id)

    def test_a_crew_that_woke_stops_the_retries(self):
        self.hand_over()
        self.event({"hook_event_name": "UserPromptSubmit"})
        protocol.poll(self.crew)
        self.backdate()
        with patch.object(Pane, "nudge") as nudge:
            protocol.drain(self.crew)
        nudge.assert_not_called()

    def test_a_crew_that_woke_outside_a_wait_stops_the_retries(self):
        """turn_started is poll's flag, but drain also runs from every captain command: on the
        flag alone a crew that had read all its mail was rung once per command, forever."""
        self.hand_over(gate=None)
        self.event({"hook_event_name": "UserPromptSubmit"})
        self.backdate()
        with patch.object(Pane, "nudge") as nudge:
            protocol.drain(self.crew)
        nudge.assert_not_called()

    def test_a_ring_delivered_body_is_no_stall(self):
        """Only a delivery hook stamps a receipt without a turn; a ring carries its own body."""
        self.crew.record["provider"] = "codex"
        self.hand_over(DRAFT_GATE)
        self.assertIsNone(protocol.poll(self.crew)["delivery_id"])
        self.backdate()
        with patch.object(Pane, "nudge") as nudge:
            protocol.drain(self.crew)
        nudge.assert_not_called()


class StaleAssignmentTests(unittest.TestCase):
    """A crew holding a retired assignment id must still be able to reach the captain.

    Seen live after `assign --handoff`: `done` and `ask` both refused, so it could
    neither report nor ask why, and the Stop hook kept re-blocking it.
    """

    command = ProtocolTests.command

    def setUp(self):
        ProtocolTests.setUp(self)
        self.first = self.assignment["id"]
        self.command("done", report="first pass done; handing off")
        pending = protocol.poll(self.crew)  # the done notice; handoff needs it acknowledged
        protocol.poll(self.crew, pending["delivery_id"])
        self.second = protocol.begin(
            self.crew, self.project, "second", ["src"], ["edit"], handoff=self.first
        )["id"]

    def crew_env(self):
        """The crew's launch-bound environment, still naming the retired assignment."""
        return patch.dict(
            os.environ,
            {
                "CAPTAIN_ROLE": "crew",
                "CAPTAIN_CREW": "jack",
                "CAPTAIN_INCARNATION": "first",
                "CAPTAIN_ASSIGNMENT": self.first,
            },
        )

    def run_as_crew(self, command, **kwargs):
        args = SimpleNamespace(command=command, assignment=None, incarnation="first", **kwargs)
        with self.crew_env():
            return protocol.change(self.crew, args, self.project)

    def live(self):
        return store.read_json(self.directory / "protocol.json")["assignments"][self.second]

    def test_ask_still_reaches_the_captain_on_a_stale_id(self):
        result = self.run_as_crew("ask", question="Which assignment am I on?")
        self.assertEqual(result["assignment_id"], self.second)
        self.assertEqual(self.live()["question"]["text"], "Which assignment am I on?")

    def test_done_names_the_live_assignment_so_the_crew_can_recover(self):
        with self.assertRaises(CaptainError) as refusal:
            self.run_as_crew("done", report="33 test files found under tests/")
        message = str(refusal.exception)
        self.assertIn(self.first, message)
        self.assertIn(self.second, message)
        self.assertIn(f"--assignment {self.second}", message)

    def test_done_against_the_named_live_assignment_succeeds(self):
        args = SimpleNamespace(
            command="done",
            assignment=self.second,
            incarnation="first",
            report="33 test files found under tests/",
        )
        with self.crew_env():
            self.assertEqual(protocol.change(self.crew, args, self.project)["status"], "done")


class ApprovalDedupeTests(unittest.TestCase):
    """One approval must wake the captain once, not once per event that reports it.

    Seen live three times for one approval, including after it was granted.
    """

    def setUp(self):
        ProtocolTests.setUp(self)
        self.crew.record["provider"] = "claude"

    event = ProtocolTests.event

    def surfaced(self):
        """Poll once, acknowledging anything it reports; return the status."""
        response = protocol.poll(self.crew)
        if response["delivery_id"]:
            protocol.poll(self.crew, response["delivery_id"])
        return response["status"]

    def test_large_hook_payload_preserves_identity_and_wait_progress(self):
        from captain_barbossa.coordination import events

        event = {
            "hook_event_name": "PostToolUse",
            "tool_name": "Write",
            "tool_use_id": "large-write",
            "session_id": "native-session",
            "tool_input": {"content": "界" * 30000},
        }
        self.crew.events.parent.mkdir(exist_ok=True)
        with patch.object(events.native_history, "observe") as observe:
            events.append_event([str(self.crew.events), json.dumps(event)])
        self.assertEqual(observe.call_args.args[1]["tool_input"], event["tool_input"])
        records, offset = eventlog.read_events(self.crew.events, 0, max_bytes=65536)
        self.assertLessEqual(offset, 65536)
        self.assertTrue(records[0]["payload_truncated"])
        self.assertNotIn("tool_input", records[0])
        self.assertEqual(records[0]["incarnation_id"], "first")
        self.assertEqual(records[0]["seq"], 1)
        for key, value in event.items():
            if key != "tool_input":
                self.assertEqual(records[0][key], value)
        self.assertEqual(protocol.wait(self.crew, 0)["status"], "timeout")
        self.assertEqual(protocol.active_assignment(self.crew)["scan_offset"], offset)
        self.event({"hook_event_name": "PermissionRequest"})
        self.assertEqual(protocol.wait(self.crew, 0)["status"], "awaiting_approval")

    def test_legacy_oversized_line_is_skipped_with_bounded_poll_progress(self):
        self.crew.events.parent.mkdir(exist_ok=True)
        self.crew.events.write_bytes(b"x" * (65536 * 2) + b'{"hook_event_name":"Stop"}')
        for expected in (65536, 65536 * 2):
            self.assertEqual(protocol.wait(self.crew, 0)["status"], "timeout")
            self.assertEqual(protocol.active_assignment(self.crew)["scan_offset"], expected)
        # A JSON-looking suffix is still part of the skipped legacy line, not an event.
        self.assertEqual(protocol.wait(self.crew, 0)["status"], "timeout")
        with self.crew.events.open("ab") as stream:
            stream.write(b'\n{"hook_event_name":"PermissionRequest"}\n')
        self.assertEqual(protocol.wait(self.crew, 0)["status"], "awaiting_approval")

    def test_event_backlog_is_bounded_per_poll(self):
        self.crew.events.parent.mkdir(exist_ok=True)
        line = b'{"hook_event_name":"PostToolUse"}\n'
        self.crew.events.write_bytes(line * 5000 + b'{"hook_event_name":"PermissionRequest"}\n')
        previous = 0
        for _ in range(10):
            response = protocol.wait(self.crew, 0)
            assignment = protocol.active_assignment(self.crew)
            offset = (
                assignment["pending"]["offset"]
                if assignment["pending"]
                else assignment["scan_offset"]
            )
            self.assertGreater(offset, previous)
            self.assertLessEqual(offset - previous, 65536)
            previous = offset
            if response["status"] == "awaiting_approval":
                break
            self.assertEqual(response["status"], "timeout")
        else:
            self.fail("bounded polling did not reach the final event")
        self.assertEqual(previous, self.crew.events.stat().st_size)

    def test_approval_cleared_before_first_poll_is_not_delivered(self):
        for tool in ("PostToolUse", "PermissionDecision", "PreToolUse"):
            with self.subTest(tool=tool):
                self.event({"hook_event_name": "PermissionRequest"})
                self.event({"hook_event_name": tool})
                response = protocol.poll(self.crew)
                self.assertEqual(response["status"], "working")
                self.assertIsNone(response["delivery_id"])
                self.assertIsNone(protocol.active_assignment(self.crew)["native_status"])
        self.event({"hook_event_name": "PermissionRequest"})
        self.assertEqual(self.surfaced(), "awaiting_approval")

    def test_the_two_events_for_one_approval_surface_once(self):
        self.event({"hook_event_name": "PermissionRequest"})
        self.assertEqual(self.surfaced(), "awaiting_approval")
        self.event({"hook_event_name": "Notification", "notification_type": "permission_prompt"})
        self.assertEqual(self.surfaced(), "working")

    def test_a_turn_that_ran_makes_the_next_approval_news_again(self):
        self.event({"hook_event_name": "PermissionRequest"})
        self.assertEqual(self.surfaced(), "awaiting_approval")
        self.event({"hook_event_name": "Stop"})
        self.surfaced()
        self.event({"hook_event_name": "PermissionRequest"})
        self.assertEqual(self.surfaced(), "awaiting_approval")

    def test_a_later_tool_call_in_the_same_turn_makes_the_next_approval_news(self):
        self.event({"hook_event_name": "PreToolUse"})
        self.event({"hook_event_name": "PermissionRequest"})
        self.assertEqual(self.surfaced(), "awaiting_approval")
        self.event({"hook_event_name": "Notification", "notification_type": "permission_prompt"})
        self.assertEqual(self.surfaced(), "working")
        for tool in ("PostToolUse", "PermissionDecision", "PreToolUse"):
            with self.subTest(tool=tool):
                self.event({"hook_event_name": tool})
                self.event({"hook_event_name": "PermissionRequest"})
                self.assertEqual(self.surfaced(), "awaiting_approval")
        # A tool call that lands after the duplicate still clears it for the next prompt.
        self.event({"hook_event_name": "Notification", "notification_type": "permission_prompt"})
        self.event({"hook_event_name": "PermissionDecision"})
        self.assertEqual(self.surfaced(), "working")
        self.event({"hook_event_name": "PermissionRequest"})
        self.assertEqual(self.surfaced(), "awaiting_approval")


class InterruptTests(unittest.TestCase):
    """The lifecycle channel: the only thing that reaches a crew mid-turn."""

    def setUp(self):
        ProtocolTests.setUp(self)

    def interrupt(self, name="Jack", reason=None):
        args = SimpleNamespace(name=name, session=self.current.meta["id"], reason=reason)
        return agents.interrupt_crew(args, self.pane, self.project)

    def test_it_sends_escape_and_keeps_the_assignment_open(self):
        with patch.object(agents.runtime, "herdr") as herdr:
            self.interrupt()
        herdr.assert_called_once_with("agent", "send-keys", "jack", "escape")
        saved = store.read_json(self.directory / "protocol.json")["assignments"]
        self.assertEqual(saved[self.assignment["id"]]["state"], "working")

    def test_it_rings_mail_that_the_busy_turn_held(self):
        """A captain who interrupts is usually interrupting in order to say something."""
        message_id = protocol.deliver(self.crew, "stop, wrong file", initial=True)
        with (
            patch.object(agents.runtime, "herdr"),
            patch.object(protocol, "ring") as ring,
        ):
            self.interrupt()
        rung_crew, rung_id = ring.call_args.args
        self.assertEqual((rung_crew.crew_id, rung_id), ("jack", message_id))

    def test_it_records_why(self):
        with patch.object(agents.runtime, "herdr"):
            self.interrupt(reason="editing the wrong file")
        recorded = json.dumps(list(memory.rows(self.current.graph)))
        self.assertIn("interrupted", recorded)
        self.assertIn("editing the wrong file", recorded)

    def test_a_dismissed_crew_cannot_be_interrupted(self):
        self.crew.record["status"] = "dismissed"
        store.write_json(self.current.meta_path, self.current.meta)
        with self.assertRaisesRegex(CaptainError, "already dismissed"):
            self.interrupt()


class CoordinationContractTests(unittest.TestCase):
    def setUp(self):
        ProtocolTests.setUp(self)

    saved = ProtocolTests.saved
    command = ProtocolTests.command
    event = ProtocolTests.event
    mail = ProtocolTests.mail

    def test_retry_preserves_receipt_and_rejects_changed_content(self):
        token = protocol.deliver(self.crew, "first", message_id="request-1")
        protocol.receipt(self.directory, self.crew.crew_id, [token])
        protocol.deliver(self.crew, "second")
        self.assertEqual(protocol.deliver(self.crew, "first", message_id=token), token)
        self.assertEqual(self.mail(token)["state"], "read")
        with self.assertRaisesRegex(CaptainError, "message-id-conflict"):
            protocol.deliver(self.crew, "changed", message_id=token)
        with self.assertRaisesRegex(CaptainError, "invalid-message-id"):
            protocol.deliver(self.crew, "first", message_id="../escape")
        self.assertNotEqual(protocol.deliver(self.crew, "first", message_id="new"), token)

    def test_interrupted_enqueue_keeps_intent_and_correlated_expectation(self):
        asked = self.command("ask", question="Which file?")
        with patch.object(protocol, "enqueue", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                protocol.deliver(self.crew, "src/a", question_id=asked["question_id"])
        self.assertEqual(self.saved()["question"]["id"], asked["question_id"])
        self.assertEqual(self.saved()["messages"][0]["delivery"], "prepared")
        token = protocol.deliver(self.crew, "src/a", question_id=asked["question_id"])
        self.assertIsNone(self.saved()["question"])
        self.assertEqual(len(self.saved()["messages"]), 1)
        self.assertEqual(
            protocol.deliver(self.crew, "src/a", question_id=asked["question_id"]), token
        )

    def test_question_reasks_then_escalates_once_without_expiry(self):
        with patch.object(protocol.time, "time", return_value=1000):
            asked = self.command("ask", question="Which file?")
            first = protocol.poll(self.crew)
            protocol.poll(self.crew, first["delivery_id"])
        for now, code in ((1301, "question-reasked"), (1602, "question-escalated")):
            with patch.object(protocol.time, "time", return_value=now):
                response = protocol.poll(self.crew)
                self.assertIn(code, response["summary"])
                self.assertIn(asked["question_id"], response["summary"])
                protocol.poll(self.crew, response["delivery_id"])
        with patch.object(protocol.time, "time", return_value=99999):
            self.assertIsNone(protocol.poll(self.crew)["delivery_id"])
        self.assertEqual(self.saved()["question"]["id"], asked["question_id"])
        with self.assertRaisesRegex(CaptainError, "question-id-required"):
            protocol.deliver(self.crew, "uncorrelated")
        protocol.deliver(self.crew, "src/a", question_id=asked["question_id"])
        self.assertIsNone(self.saved()["question"])

    def test_old_ack_cannot_consume_a_new_generation(self):
        self.event({"hook_event_name": "PermissionRequest"})
        first = protocol.poll(self.crew)
        self.event({"hook_event_name": "PostToolUse"})
        self.event({"hook_event_name": "PermissionRequest"})
        self.assertEqual(protocol.poll(self.crew), first)
        second = protocol.poll(self.crew, first["delivery_id"])
        self.assertNotEqual(first["delivery_id"], second["delivery_id"])
        self.assertEqual(protocol.poll(self.crew, first["delivery_id"]), second)
        self.assertLess(self.saved()["offset"], self.crew.events.stat().st_size)
        protocol.poll(self.crew, second["delivery_id"])
        self.assertEqual(self.saved()["offset"], self.crew.events.stat().st_size)

    def test_quiet_events_do_not_advance_acknowledged_cursor(self):
        self.event({"hook_event_name": "SessionStart"})
        self.event({"hook_event_name": "Stop"})
        protocol.poll(self.crew)
        self.assertEqual(self.saved()["offset"], 0)
        self.event({"hook_event_name": "PermissionRequest"})
        pending = protocol.poll(self.crew)
        protocol.poll(self.crew, pending["delivery_id"])
        self.assertEqual(self.saved()["offset"], self.crew.events.stat().st_size)

    def test_contract_validation_and_cross_session_allocation(self):
        other_session = sessions.session(self.project, self.pane, create=True)
        other = Crew("will", {"name": "Will", "incarnation_id": "second"}, other_session)
        for goal, paths, actions, reason in (
            ("  ", [], [], "empty-goal"),
            ("Fix TBD", [], [], "placeholder"),
            ("Fix files", ["<path>"], ["edit"], "placeholder"),
            ("Fix files", [], ["edit"], "missing-owned-paths"),
            ("Fix files", ["src/nested"], ["edit"], "owned-path-conflict"),
        ):
            with self.subTest(reason=reason), self.assertRaisesRegex(CaptainError, reason):
                protocol.begin(other, self.project, goal, paths, actions)
        self.command("done", report="No changes; relinquishing src")
        self.assertEqual(
            protocol.begin(other, self.project, "Fix src", ["src"], ["edit"])["paths"], ["src"]
        )

    def test_concurrent_sessions_cannot_both_allocate_the_same_path(self):
        crews = [
            Crew(
                "will",
                {"name": "Will", "incarnation_id": str(i)},
                sessions.session(self.project, self.pane, create=True),
            )
            for i in range(2)
        ]

        def allocate(crew):
            try:
                return protocol.begin(crew, self.project, "Fix docs", ["docs"], ["edit"])
            except CaptainError as error:
                return str(error)

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(allocate, crews))
        self.assertEqual(sum(isinstance(result, dict) for result in results), 1)
        self.assertTrue(
            any("owned-path-conflict" in result for result in results if isinstance(result, str))
        )
