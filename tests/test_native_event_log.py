"""Native hook commands append event lines, and the event reader tolerates bad ones."""

import contextlib
import io
import json
import os
import subprocess
import tomllib
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from captain_barbossa.coordination import events
from captain_barbossa.foundation import sessions, store
from captain_barbossa.native import eventlog
from captain_barbossa.native import instructions as instruction_prompts
from tests.home_isolation import HERDR, SessionCase


class NativeEventLogTests(SessionCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, HERDR))
        self.directory, self.meta = sessions.session(self.project, self.pane, create=True)
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def event_path(self):
        return store.private_dir(self.directory / "events") / "jack.jsonl"

    def test_native_hook_commands_append_one_json_line_from_stdin_or_argv(self):
        events = self.root / "events with 'quotes' $() and spaces.jsonl"
        expected = []
        for provider in ("claude", "codex"):
            args = instruction_prompts.native_args(provider, "instructions", events=events)
            if provider == "claude":
                settings = json.loads(args[args.index("--settings") + 1])
                self.assertEqual(
                    settings["attribution"],
                    json.loads(instruction_prompts.CLAUDE_NO_ATTRIBUTION)["attribution"],
                )
                self.assertEqual(
                    set(settings["hooks"]),
                    {
                        "SessionStart",
                        "UserPromptSubmit",
                        "Stop",
                        "Notification",
                        "PermissionRequest",
                        "PreToolUse",
                        "PostToolUse",
                        "PostToolUseFailure",
                    },
                )
                for kind, entries in settings["hooks"].items():
                    event = {"hook_event_name": kind, "message": "quotes '\"\n雪"}
                    if kind == "PreToolUse":
                        # Claude always names the tool; off a crew incarnation nothing gates it.
                        event |= {"tool_name": "Bash", "tool_input": {"command": "ls"}}
                    command = entries[0]["hooks"][0]["command"]
                    result = subprocess.run(
                        ["/bin/sh", "-c", command],
                        input=json.dumps(event, indent=2),
                        text=True,
                        capture_output=True,
                        timeout=10,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    # No crew incarnation owns this path, so every native prompt stays.
                    self.assertEqual(result.stdout, "")
                    expected.append(event)
            else:
                command = tomllib.loads(next(arg for arg in args if arg.startswith("notify=")))[
                    "notify"
                ]
                self.meta["crew"]["jack"] = {
                    "name": "Jack",
                    "provider": "codex",
                    "incarnation_id": "first",
                }
                store.write_json(self.directory / "session.json", self.meta)
                crew_events = store.private_dir(self.directory / "events") / "jack-first.jsonl"
                environment = {
                    **os.environ,
                    "CAPTAIN_PROJECT": str(self.project),
                    "CAPTAIN_SESSION": self.directory.name,
                    "CAPTAIN_ROLE": "crew",
                    "CAPTAIN_CREW": "Jack",
                    "CAPTAIN_INCARNATION": "first",
                }
                event = {"type": "agent-turn-complete", "last-assistant-message": "done\nOK"}
                result = subprocess.run(
                    [*command, json.dumps(event)],
                    text=True,
                    capture_output=True,
                    timeout=10,
                    env=environment,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, "")
                records = [json.loads(line) for line in crew_events.read_text().splitlines()]
                self.assertEqual(len(records), 1)
                self.assertTrue(records[0].pop("timestamp"))
                self.assertEqual(
                    records[0], event | {"provider": "codex", "incarnation_id": "first", "seq": 1}
                )
        records = [json.loads(line) for line in events.read_text().splitlines()]
        for record in records:
            self.assertTrue(record.pop("timestamp"))
        self.assertEqual(records, expected)

    def managed_event_path(self):
        self.meta["crew"]["jack"] = {"name": "Jack", "provider": "codex", "incarnation_id": "first"}
        store.write_json(self.directory / "session.json", self.meta)
        return store.private_dir(self.directory / "events") / "jack-first.jsonl"

    def test_session_start_only_log_assigns_first_hook_sequence_one(self):
        log = self.managed_event_path()
        self.meta["crew"]["jack"]["provider"] = "pi"
        store.write_json(self.directory / "session.json", self.meta)
        start = {"incarnation_id": "first", "type": "session_start"}
        log.write_text(json.dumps(start) + "\n")
        events.record_event(str(log), {"hook_event_name": "SessionStart"}, reply=False)
        records = [json.loads(line) for line in log.read_bytes().splitlines()]
        self.assertEqual(records[0], start)
        self.assertEqual(records[1]["seq"], 1)
        self.assertEqual(records[1]["provider"], "pi")

    def test_large_log_allocates_sequence_from_complete_incarnation_records(self):
        log = self.managed_event_path()
        prefix = b"\xff\n" * (1024 * 1024)
        records = [
            {"incarnation_id": "first", "seq": 12, "padding": "x" * (70 * 1024)},
            {"incarnation_id": "other", "seq": 90},
            {"incarnation_id": "first", "seq": True},
        ]
        log.write_bytes(prefix + b"".join((json.dumps(r) + "\n").encode() for r in records))
        events.record_event(str(log), {"type": "agent-turn-complete"}, reply=False)
        self.assertEqual(json.loads(log.read_bytes().splitlines()[-1])["seq"], 13)

    def test_malformed_and_partial_tail_preserves_next_complete_event(self):
        log = self.managed_event_path()
        valid = b'{"incarnation_id":"first","seq":4}\n'
        partial = b'{"incarnation_id":"first","seq":99}'
        for tail in (b"invalid\n[]\nnull\n\xff\n", partial, b'{"message":"\xe9'):
            with self.subTest(tail=tail):
                log.write_bytes(valid + tail)
                events.record_event(str(log), {"type": "agent-turn-complete"}, reply=False)
                self.assertEqual(json.loads(log.read_bytes().splitlines()[-1])["seq"], 5)
                self.assertTrue(log.read_bytes().startswith(valid + tail))
                events.record_event(str(log), {"type": "agent-turn-complete"}, reply=False)
                self.assertEqual(json.loads(log.read_bytes().splitlines()[-1])["seq"], 6)

    def test_scan_boundary_cannot_turn_a_partial_line_into_sequence_evidence(self):
        log = self.managed_event_path()
        suffix = b'{"incarnation_id":"first","seq":99}\n'
        suffix += b'{"incarnation_id":"first","seq":4}\n'
        log.write_bytes(b"invalid-prefix" + suffix)
        with patch.object(events, "HOOK_SCAN_BYTES", len(suffix)):
            events.record_event(str(log), {}, reply=False)
        self.assertEqual(json.loads(log.read_bytes().splitlines()[-1])["seq"], 5)

    def test_sequence_outside_scan_bound_fails_without_appending(self):
        log = self.managed_event_path()
        content = b'{"incarnation_id":"first","seq":7}\n' + b"invalid\n" * 100
        log.write_bytes(content)
        with patch.object(events, "HOOK_SCAN_BYTES", 256):
            with self.assertRaisesRegex(events.Unverified, "sequence"):
                events.record_event(str(log), {"type": "agent-turn-complete"}, reply=False)
        self.assertEqual(log.read_bytes(), content)

    def test_concurrent_appenders_allocate_unique_increasing_sequences(self):
        log = self.managed_event_path()
        with ThreadPoolExecutor(max_workers=5) as pool:
            futures = [
                pool.submit(events.record_event, str(log), {"type": "agent-turn-complete"}, False)
                for _ in range(20)
            ]
            for future in futures:
                future.result()
        records = [json.loads(line) for line in log.read_bytes().splitlines()]
        self.assertEqual([r["seq"] for r in records], list(range(1, 21)))

    def test_replayed_sequence_is_rejected_after_malformed_tail(self):
        log = self.managed_event_path()
        content = b'{"incarnation_id":"first","seq":7}\ninvalid\n'
        log.write_bytes(content)
        for sequence in (7, 6, True, "8"):
            with self.subTest(sequence=sequence):
                with self.assertRaisesRegex(events.Unverified, "Replayed"):
                    events.record_event(str(log), {"seq": sequence}, reply=False)
                self.assertEqual(log.read_bytes(), content)
        events.record_event(str(log), {"seq": 10}, reply=False)
        events.record_event(str(log), {}, reply=False)
        self.assertEqual(json.loads(log.read_bytes().splitlines()[-1])["seq"], 11)

    def test_event_reader_skips_bad_records_and_retries_a_partial_unicode_line(self):
        log = self.event_path()
        self.assertEqual(eventlog.read_events(log, 0), ([], 0))
        prefix = b"invalid\n[]\nnull\n\xff\n"
        event = {"hook_event_name": "Stop", "message": "雪"}
        encoded = (json.dumps(event, ensure_ascii=False) + "\n").encode()
        cut = encoded.index("雪".encode()) + 1
        log.write_bytes(prefix + encoded[:cut])
        self.assertEqual(eventlog.read_events(log, 0), ([], len(prefix)))
        with log.open("ab") as file:
            file.write(encoded[cut:])
        self.assertEqual(eventlog.read_events(log, len(prefix)), ([event], log.stat().st_size))


if __name__ == "__main__":
    unittest.main()
