import copy
import io
import json
import os
import time
import unittest
from contextlib import redirect_stderr
from types import SimpleNamespace
from unittest.mock import patch

from captain_barbossa.coordination import protocol
from captain_barbossa.coordination.crew import Crew
from captain_barbossa.foundation import sessions, store
from captain_barbossa.foundation.runtime import CaptainError
from tests.home_isolation import SessionCase


class SettledAssignmentsArchiveTests(SessionCase):
    def setUp(self):
        super().setUp()
        self.session = sessions.session(self.project, self.pane, create=True)
        self.directory = self.session.directory
        self.path = self.directory / "protocol.json"
        self.crew = Crew(
            "jack",
            {"name": "Jack", "agent": "jack", "provider": "codex", "incarnation_id": "first"},
            self.session,
        )
        self.session.meta["crew"]["jack"] = self.crew.record
        store.write_json(self.session.meta_path, self.session.meta)
        self.assignment = protocol.begin(self.crew, self.project, "original", ["src"], ["edit"])

    def settle(self):
        state = store.read_json(self.path)
        assignment = state["assignments"][self.assignment["id"]]
        assignment.update(state="done", report="finished", notices=[{"status": "done"}], ack_seq=1)
        state["active"].clear()
        store.write_json(self.path, state)
        self.crew.record["status"] = "dismissed"
        store.write_json(self.session.meta_path, self.session.meta)
        return assignment

    def archive_path(self, assignment):
        return (
            self.directory / "assignments" / f"{assignment['ordinal']:08d}-{assignment['id']}.json"
        )

    def test_settled_assignment_moves_to_archive(self):
        assignment = self.settle()
        with protocol.checkpoint(self.directory):
            pass
        self.assertEqual(store.read_json(self.path)["assignments"], {})
        self.assertEqual(store.read_json(self.archive_path(assignment)), assignment)
        self.assertEqual(protocol.find(self.directory, assignment["id"]), assignment)

    def test_handoff_inherits_paths_and_actions_before_retirement(self):
        self.settle()
        state = store.read_json(self.path)
        state["active"]["jack"] = self.assignment["id"]
        store.write_json(self.path, state)
        self.crew.record["status"] = "started"
        store.write_json(self.session.meta_path, self.session.meta)
        replacement = protocol.begin(
            self.crew, self.project, "next task", handoff=self.assignment["id"]
        )
        self.assertEqual(replacement["paths"], self.assignment["paths"])
        self.assertEqual(replacement["actions"], self.assignment["actions"])
        self.assertGreater(replacement["ordinal"], self.assignment["ordinal"])
        self.assertIn(self.assignment["id"], store.read_json(self.path)["assignments"])

    def test_unsettled_assignments_and_mail_stay_live(self):
        mail_id = protocol.deliver(self.crew, "keep me", queue_only=True)
        self.settle()
        baseline = store.read_json(self.path)
        mail_path = protocol.mail_dir(self.directory, "jack") / f"{mail_id}.json"
        mail = mail_path.read_bytes()
        for condition in (
            "unacknowledged",
            "active",
            "live",
            "pending",
            "unfinished",
            "missing",
            "missing_ack",
        ):
            with self.subTest(condition=condition):
                state = copy.deepcopy(baseline)
                assignment = state["assignments"][self.assignment["id"]]
                self.crew.record.update(status="dismissed", incarnation_id="first")
                if condition == "unacknowledged":
                    assignment["ack_seq"] = 0
                elif condition == "active":
                    state["active"]["jack"] = assignment["id"]
                elif condition == "live":
                    self.crew.record["status"] = "started"
                elif condition == "pending":
                    assignment["pending"] = {}
                elif condition == "unfinished":
                    assignment["state"] = "working"
                    self.crew.record["incarnation_id"] = "second"
                elif condition == "missing_ack":
                    assignment.pop("ack_seq")
                self.session.meta["crew"] = (
                    {} if condition == "missing" else {"jack": self.crew.record}
                )
                store.write_json(self.session.meta_path, self.session.meta)
                store.write_json(self.path, state)
                with protocol.checkpoint(self.directory):
                    pass
                self.assertEqual(store.read_json(self.path), state)
                self.assertEqual(mail_path.read_bytes(), mail)
                self.assertFalse((self.directory / "assignments").exists())

        self.crew.record.update(status="started", incarnation_id="first")
        anne = Crew(
            "anne",
            {
                "name": "Anne",
                "agent": "anne",
                "provider": "claude",
                "pane": "%2",
                "status": "started",
                "incarnation_id": "anne-1",
            },
            self.session,
        )
        self.session.meta["crew"] = {"jack": self.crew.record, "anne": anne.record}
        store.write_json(self.session.meta_path, self.session.meta)
        store.write_json(self.path, baseline)
        live = protocol.begin(anne, self.project, "live task", ["lib"], ["edit"])
        nudges = []
        gone = False
        fake_pane = SimpleNamespace(
            nudge_block=lambda crew: None,
            nudge=lambda crew, text=None: nudges.append(text),
            pane_record=lambda pane_id: {
                "agent": None if gone else "anne",
                "agent_status": "idle",
            },
        )
        live_mail_id = protocol.deliver(anne, "check status", queue_only=True)
        live_mail_path = protocol.mail_dir(self.directory, "anne") / f"{live_mail_id}.json"
        t0 = time.time()
        with patch.object(Crew, "pane", new=fake_pane):
            with patch.object(protocol.time, "time", return_value=t0):
                protocol.ring(anne, live_mail_id)
            protocol.receipt(self.directory, "anne", [live_mail_id])
            self.assertFalse((self.directory / "assignments").exists())
            self.crew.record["status"] = "dismissed"
            store.write_json(self.session.meta_path, self.session.meta)
            with protocol.checkpoint(self.directory):
                pass
            settled = baseline["assignments"][self.assignment["id"]]
            self.assertEqual(protocol.find(self.directory, self.assignment["id"]), settled)
            self.assertNotIn(self.assignment["id"], store.read_json(self.path)["assignments"])
            self.assertTrue(live_mail_path.exists())
            live_after = protocol.active_assignment(anne)
            self.assertEqual(live_after["id"], live["id"])
            self.assertTrue(protocol.stalled(anne, live_after))
            with patch.object(protocol.time, "time", return_value=t0 + protocol.DRAIN_INTERVAL + 1):
                protocol.drain(anne)
            self.assertEqual(nudges, [None, None])
            anne.events.parent.mkdir(parents=True, exist_ok=True)
            anne.events.write_text(
                json.dumps({"hook_event_name": "PreToolUse"}) + "\n", encoding="utf-8"
            )
            gone = True
            response = protocol.poll(anne)
        self.assertEqual(response["status"], "error")
        self.assertIn("[crew-gone]", response["summary"])
        self.assertEqual(response["assignment_id"], live["id"])

    def test_replaced_incarnation_archives_only_finished_assignments(self):
        assignment = self.settle()
        self.crew.record.update(incarnation_id="second", status="started")
        store.write_json(self.session.meta_path, self.session.meta)
        with protocol.checkpoint(self.directory):
            pass
        self.assertEqual(store.read_json(self.archive_path(assignment)), assignment)
        self.assertEqual(store.read_json(self.path)["assignments"], {})

    def test_unfinished_replaced_incarnation_still_blocks_owned_paths(self):
        self.crew.record["incarnation_id"] = "second"
        store.write_json(self.session.meta_path, self.session.meta)
        with protocol.checkpoint(self.directory) as state:
            state["active"].clear()
        with self.assertRaisesRegex(CaptainError, "owned-path-conflict"):
            protocol.begin(self.crew, self.project, "next task", ["src/nested"], ["edit"])
        self.assertEqual(protocol.occupant(self.project, self.directory, ["src"]), self.assignment)

    def test_legacy_records_receive_creation_ordinals_and_archive_together(self):
        template = self.settle()
        template.pop("ordinal", None)
        assignments = {
            f"{index:032x}": {**copy.deepcopy(template), "id": f"{index:032x}"}
            for index in range(130)
        }
        store.write_json(self.path, {"active": {}, "assignments": assignments})
        with protocol.checkpoint(self.directory):
            pass
        state = store.read_json(self.path)
        archived = [
            store.read_json(path)
            for path in sorted((self.directory / "assignments").glob("*.json"))
        ]
        self.assertEqual(state["assignments"], {})
        self.assertEqual([item["ordinal"] for item in archived], list(range(1, 131)))
        self.assertEqual(state["next_ordinal"], 131)
        for item in archived:
            item.pop("ordinal")
        self.assertEqual({item["id"]: item for item in archived}, assignments)
        replacement = protocol.begin(self.crew, self.project, "next task")
        self.assertEqual(replacement["ordinal"], 131)

    def test_checkpoint_numbers_older_cli_records_after_existing_ordinals(self):
        mail_id = protocol.deliver(self.crew, "keep working", queue_only=True)
        with store.lock(self.directory / "protocol.lock"):
            state = store.read_json(self.path)
            state["assignments"][self.assignment["id"]]["original_task"] = "edited by older cli"
            older = copy.deepcopy(self.assignment)
            older.update(id="f" * 32, crew="Gibbs", incarnation_id="gibbs-1", messages=[])
            older.pop("ordinal", None)
            state["assignments"][older["id"]] = older
            state["next_ordinal"] = 20
            store.write_json(self.path, state)
        with protocol.checkpoint(self.directory):
            pass
        state = store.read_json(self.path)
        live = state["assignments"][self.assignment["id"]]
        self.assertEqual(live["original_task"], "edited by older cli")
        self.assertEqual(live["ordinal"], self.assignment["ordinal"])
        self.assertEqual([message["id"] for message in live["messages"]], [mail_id])
        self.assertEqual([message["id"] for message in protocol.unread(self.crew)], [mail_id])
        self.assertEqual(state["assignments"][older["id"]]["ordinal"], 20)
        self.assertEqual(state["next_ordinal"], 21)

    def test_crash_after_archive_write_prefers_live_and_retries_same_file(self):
        assignment = self.settle()
        with patch.object(protocol, "write_json", side_effect=OSError("crash")):
            with self.assertRaisesRegex(OSError, "crash"), protocol.checkpoint(self.directory):
                pass
        archive = self.archive_path(assignment)
        self.assertEqual(store.read_json(archive), assignment)
        state = store.read_json(self.path)
        state["assignments"][assignment["id"]]["report"] = "live is authoritative"
        store.write_json(self.path, state)
        self.assertEqual(
            protocol.find(self.directory, assignment["id"])["report"], "live is authoritative"
        )
        with protocol.checkpoint(self.directory):
            pass
        self.assertEqual(list((self.directory / "assignments").glob("*.json")), [archive])
        self.assertEqual(store.read_json(self.path)["assignments"], {})
        self.assertEqual(store.read_json(archive)["report"], "live is authoritative")

    def test_archive_write_failure_keeps_live_and_saves_callers_changes(self):
        assignment = self.settle()
        (self.directory / "assignments").write_text("not a directory")
        stderr = io.StringIO()
        with redirect_stderr(stderr), protocol.checkpoint(self.directory) as state:
            state["caller_change"] = "saved"
        state = store.read_json(self.path)
        self.assertEqual(state["caller_change"], "saved")
        self.assertEqual(state["assignments"][assignment["id"]], assignment)
        self.assertIn(str(self.archive_path(assignment)), stderr.getvalue())

    def test_symlinked_assignments_dir_prevents_archive_and_keeps_live(self):
        assignment = self.settle()
        outside = self.directory.with_name("outside-assignments")
        outside.mkdir()
        (self.directory / "assignments").symlink_to(outside)
        stderr = io.StringIO()
        with redirect_stderr(stderr), protocol.checkpoint(self.directory):
            pass
        self.assertEqual(store.read_json(self.path)["assignments"][assignment["id"]], assignment)
        self.assertEqual(list(outside.iterdir()), [])
        self.assertIn(str(self.archive_path(assignment)), stderr.getvalue())

    def test_unreadable_roster_prevents_archive_but_saves_callers_changes(self):
        assignment = self.settle()
        self.session.meta_path.write_text("{")
        with redirect_stderr(io.StringIO()), protocol.checkpoint(self.directory) as state:
            state["caller_change"] = "saved"
        state = store.read_json(self.path)
        self.assertEqual(state["caller_change"], "saved")
        self.assertEqual(state["assignments"][assignment["id"]], assignment)

    def test_invalid_session_metadata_prevents_archive_and_reads_once(self):
        assignment = self.settle()
        invalid_payloads = (
            [],
            {"id": "wrong", "project": str(self.project), "crew": {}},
            {"id": self.directory.name, "project": "", "crew": {}},
            {"id": self.directory.name, "project": str(self.project), "crew": []},
        )
        for payload in invalid_payloads:
            with self.subTest(payload=payload):
                store.write_json(self.session.meta_path, payload)
                with redirect_stderr(io.StringIO()), protocol.checkpoint(self.directory):
                    pass
                self.assertEqual(
                    store.read_json(self.path)["assignments"][assignment["id"]], assignment
                )
        store.write_json(self.session.meta_path, self.session.meta)
        reads = []
        real_read = protocol.read_json

        def tracked_read(path):
            if path == self.session.meta_path:
                reads.append(path)
            return real_read(path)

        with patch.object(protocol, "read_json", side_effect=tracked_read):
            with protocol.checkpoint(self.directory):
                pass
        self.assertEqual(reads, [self.session.meta_path])
        self.assertEqual(store.read_json(self.path)["assignments"], {})

    def test_find_refuses_invalid_assignment_ids(self):
        for assignment_id in ("../outside", "*", "short", "A" * 32, None):
            with self.subTest(assignment_id=assignment_id):
                with self.assertRaisesRegex(CaptainError, "assignment"):
                    protocol.find(self.directory, assignment_id)

    def test_find_names_unreadable_archive(self):
        assignment = self.settle()
        with protocol.checkpoint(self.directory):
            pass
        archive = self.archive_path(assignment)
        archive.write_text("{")
        with self.assertRaises(CaptainError) as error:
            protocol.find(self.directory, assignment["id"])
        self.assertIn(str(archive), str(error.exception))

    def test_find_refuses_nonregular_archive_without_blocking(self):
        assignment_id = "f" * 32
        archive = self.directory / "assignments" / f"00000002-{assignment_id}.json"
        archive.parent.mkdir()
        os.mkfifo(archive)
        with self.assertRaises(CaptainError) as error:
            protocol.find(self.directory, assignment_id)
        self.assertIn(str(archive), str(error.exception))


if __name__ == "__main__":
    unittest.main()
