import unittest
import uuid

from captain_barbossa.transport.claude_protocol import Adapter
from captain_barbossa.transport.protocol_state import Command, ProtocolError

NATIVE = "11111111-2222-4333-8444-555555555555"
FIRST = "a" * 32
SECOND = "b" * 32
CONTROL = "c" * 32


def marker(command_id):
    return str(uuid.UUID(hex=command_id))


def command(command_id, kind="submit", **data):
    return Command(command_id, kind, "assignment", data)


def launch(**changes):
    record = {
        "provider": "claude",
        "binary": "claude",
        "version": "2.1.332 (Claude Code)",
        "model": "haiku",
        "native_id": NATIVE,
        "resume": False,
        "options": {},
    }
    return {**record, **changes}


def init(model="claude-haiku-5-5", session=NATIVE):
    return {"type": "system", "subtype": "init", "session_id": session, "model": model}


def replay(command_id):
    return {"type": "user", "uuid": marker(command_id), "isReplay": True, "message": {}}


def result(**fields):
    base = {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "uuid": "r-1",
        "terminal_reason": "completed",
        "total_cost_usd": 0.01,
        "usage": {"input_tokens": 3, "output_tokens": 5, "service_tier": "standard"},
        "modelUsage": {"claude-haiku-5-5": {"inputTokens": 3, "costUSD": 0.01, "costBasis": ["x"]}},
    }
    return {**base, **fields}


def control_ok(request_id, **body):
    return {
        "type": "control_response",
        "response": {"subtype": "success", "request_id": request_id, "response": body},
    }


class ClaudeProtocolTransportTests(unittest.TestCase):
    def setUp(self):
        self.adapter = Adapter(launch(model="claude-haiku-5-5"))

    def feed(self, *messages):
        events = []
        for message in messages:
            found, frames = self.adapter.feed(message)
            self.assertEqual(frames, [])
            events += found
        return [(event.kind, event.command, event.data) for event in events]

    def kinds(self, *messages):
        return [(kind, command) for kind, command, _ in self.feed(*messages)]

    def test_argv_pins_session_and_flags(self):
        argv = Adapter(launch(options={"settings": {"hooks": {}}, "args": ["--x"]})).argv()
        self.assertEqual(argv[:2], ["claude", "-p"])
        self.assertIn("--replay-user-messages", argv)
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "default")
        self.assertEqual(argv[argv.index("--session-id") + 1], NATIVE)
        self.assertEqual(argv[argv.index("--settings") + 1], '{"hooks": {}}')
        self.assertEqual(argv[-1], "--x")
        self.assertNotIn("--permission-prompt-tool", argv)
        resumed = Adapter(launch(resume=True, model=None)).argv()
        self.assertEqual(resumed[resumed.index("--resume") + 1], NATIVE)
        self.assertNotIn("--session-id", resumed)
        self.assertNotIn("--model", resumed)

    def test_argv_refuses_unsupported_launches(self):
        for changes in (
            {"version": "2.1.331"},
            {"version": None},
            {"native_id": "not-a-uuid"},
            {"options": {"permission_mode": "bypassPermissions"}},
            {"options": {"args": "--x"}},
        ):
            with self.subTest(changes), self.assertRaises(ProtocolError):
                Adapter(launch(**changes)).argv()
        Adapter(launch(version="2.2.0", options={"permission_mode": "auto"})).argv()

    def test_handshake_is_an_initialize_control_whose_response_is_ready(self):
        (frame,) = self.adapter.start()
        self.assertEqual(frame["request"], {"subtype": "initialize"})
        events = self.feed(control_ok(frame["request_id"], commands=[]))
        self.assertEqual(
            events, [("ready", None, {"native_id": NATIVE, "model": "claude-haiku-5-5"})]
        )

    def test_two_turns_correlate_each_message_by_uuid(self):
        (frame,) = self.adapter.submit(command(FIRST, text="one"))
        self.assertEqual(frame["uuid"], marker(FIRST))
        self.assertEqual(frame["message"]["content"], [{"type": "text", "text": "one"}])
        self.assertEqual(frame["type"], "user")
        self.assertEqual(
            self.kinds(init(), replay(FIRST), result()),
            [
                ("ready", None),
                ("turn", None),
                ("accepted", FIRST),
                ("consumed", FIRST),
                ("turn", None),
                ("usage", None),
            ],
        )
        self.adapter.submit(command(SECOND, text="two"))
        events = self.feed(init(), replay(SECOND), result(uuid="r-2"))
        self.assertEqual(events[1][2], {"state": "started"})
        self.assertEqual(events[4][2], {"state": "completed", "turn": "r-2"})
        self.assertEqual([k for k, c, _ in events if c == SECOND], ["accepted", "consumed"])

    def test_mid_turn_message_is_accepted_when_queued_and_consumed_on_replay(self):
        self.adapter.submit(command(FIRST, text="one"))
        self.feed(init(), replay(FIRST))
        self.adapter.submit(command(SECOND, text="more"))
        lifecycle = {"type": "command_lifecycle", "command_uuid": marker(SECOND)}
        self.assertEqual(self.kinds({**lifecycle, "state": "queued"}), [("accepted", SECOND)])
        self.assertEqual(self.kinds({**lifecycle, "state": "queued"}), [])
        self.assertEqual(self.kinds({**lifecycle, "state": "started"}), [])
        self.assertEqual(self.kinds(replay(SECOND)), [("consumed", SECOND)])
        self.assertEqual(self.kinds(replay(SECOND)), [])

    def test_unread_message_has_no_consumed_evidence(self):
        self.adapter.submit(command(FIRST, text="one"))
        events = self.kinds(
            {"type": "command_lifecycle", "command_uuid": marker(FIRST), "state": "queued"},
            init(),
            result(),
        )
        self.assertEqual(events[0], ("accepted", FIRST))
        self.assertNotIn(("consumed", FIRST), events)

    def test_cancelled_message_is_rejected(self):
        self.adapter.submit(command(FIRST, text="one"))
        cancelled = {
            "type": "command_lifecycle",
            "command_uuid": marker(FIRST),
            "state": "cancelled",
        }
        (event,) = self.feed(cancelled)
        self.assertEqual(event[:2], ("rejected", FIRST))
        self.assertEqual(self.kinds(replay(FIRST)), [])

    def test_untagged_replay_and_unknown_lifecycle_are_ignored(self):
        self.assertEqual(self.feed(replay(FIRST)), [])
        self.assertEqual(
            self.feed({"type": "command_lifecycle", "command_uuid": "x", "state": "queued"}), []
        )

    def test_unsolicited_turn_is_marked_and_repeated_init_is_one_turn(self):
        events = self.feed(init(), init(), result())
        turns = [data for kind, _, data in events if kind == "turn"]
        self.assertEqual(
            turns,
            [
                {"state": "started", "unsolicited": True},
                {"state": "completed", "turn": "r-1", "unsolicited": True},
            ],
        )
        self.assertEqual(self.feed(init())[1][2], {"state": "started", "unsolicited": True})

    def test_interrupt_is_a_correlated_control_ending_in_an_interrupted_turn(self):
        (frame,) = self.adapter.interrupt(command(CONTROL, "interrupt"))
        self.assertEqual(frame["request"], {"subtype": "interrupt"})
        self.assertEqual(frame["request_id"], CONTROL)
        self.assertEqual(self.kinds(control_ok(CONTROL, still_queued=[])), [("accepted", CONTROL)])
        events = self.feed(
            init(),
            result(
                subtype="error_during_execution", is_error=True, terminal_reason="aborted_streaming"
            ),
        )
        self.assertEqual([k for k, _, _ in events], ["ready", "turn", "turn", "usage"])
        self.assertEqual(events[2][2]["state"], "interrupted")

    def test_rejected_control_response_rejects_the_command(self):
        self.adapter.interrupt(command(CONTROL, "interrupt"))
        failed = {
            "type": "control_response",
            "response": {"subtype": "error", "request_id": CONTROL, "error": "no turn"},
        }
        self.assertEqual(self.feed(failed), [("rejected", CONTROL, {"reason": "no turn"})])

    def test_set_model_reports_the_resolved_model_once(self):
        (frame,) = self.adapter.set_model(command(CONTROL, "set_model", model="sonnet"))
        self.assertEqual(frame["request"], {"subtype": "set_model", "model": "sonnet"})
        events = self.feed(control_ok(CONTROL, model="claude-sonnet-5-5"))
        self.assertEqual(
            events,
            [
                ("accepted", CONTROL, {}),
                ("model", None, {"model": "claude-sonnet-5-5"}),
            ],
        )
        self.assertNotIn("model", [k for k, _, _ in self.feed(init("claude-sonnet-5-5"))])

    def test_model_change_seen_on_init_is_reported(self):
        events = self.feed(init("claude-sonnet-5-5"))
        self.assertIn(("model", None, {"model": "claude-sonnet-5-5"}), events)

    def test_error_result_is_a_failed_turn_with_a_reason(self):
        events = self.feed(
            init(),
            result(
                subtype="error_max_turns",
                is_error=True,
                errors=["too many turns"],
                terminal_reason="max_turns",
            ),
        )
        self.assertIn(("error", None, {"reason": "too many turns"}), events)
        self.assertEqual(events[-2][2]["state"], "failed")

    def test_result_usage_is_a_bounded_cumulative_snapshot(self):
        (_, _, usage) = self.feed(result())[-1]
        self.assertEqual(
            usage,
            {
                "usage": {"input_tokens": 3, "output_tokens": 5},
                "modelUsage": {"claude-haiku-5-5": {"inputTokens": 3, "costUSD": 0.01}},
                "total_cost_usd": 0.01,
                "turn": "r-1",
            },
        )

    def test_assistant_text_and_tools_become_display_events(self):
        events = self.feed(
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {"type": "thinking", "thinking": "hmm"},
                        {"type": "text", "text": "working"},
                        {
                            "type": "tool_use",
                            "id": "t1",
                            "name": "Bash",
                            "input": {"command": "ls  -l\n"},
                        },
                    ]
                },
            },
            {
                "type": "user",
                "message": {
                    "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "x" * 500}]
                },
            },
            {
                "type": "system",
                "subtype": "permission_denied",
                "tool_name": "Bash",
                "message": "no",
            },
        )
        self.assertEqual(events[0], ("text", None, {"text": "working"}))
        self.assertEqual(
            events[1], ("tool", None, {"name": "Bash", "phase": "start", "summary": "ls -l"})
        )
        self.assertEqual(events[2][2]["name"], "Bash")
        self.assertEqual(len(events[2][2]["summary"]), 200)
        self.assertEqual(events[3][2]["summary"], "denied: no")

    def test_permission_is_never_answered_and_never_emitted(self):
        self.assertEqual(self.adapter.respond_permission(None, True, "ok"), [])
        with self.assertRaises(ProtocolError):
            self.adapter.feed(
                {
                    "type": "control_request",
                    "request_id": "n",
                    "request": {"subtype": "can_use_tool"},
                }
            )

    def test_noise_frames_are_ignored(self):
        for message in (
            {"type": "rate_limit_event"},
            {"type": "system", "subtype": "hook_started"},
            {"type": "system", "subtype": "thinking_tokens"},
            {"type": "stream_event"},
            {"nothing": 1},
        ):
            self.assertEqual(self.feed(message), [])

    def test_malformed_input_fails_closed(self):
        self.adapter.interrupt(command(CONTROL, "interrupt"))
        for message in (
            {"type": "control_response", "response": "no"},
            {"type": "control_response", "response": {"subtype": "success", "request_id": "never"}},
            {"type": "system", "subtype": "init"},
            {"type": "result"},
            {"type": "assistant", "message": {"content": [1]}},
            {"type": "assistant", "message": {"content": None}},
            {"type": "user", "message": {"content": {"a": 1}}},
        ):
            with self.subTest(message), self.assertRaises(ProtocolError):
                self.adapter.feed(message)

    def test_failed_handshake_and_bad_commands_fail_closed(self):
        self.adapter.start()
        failed = {
            "type": "control_response",
            "response": {"subtype": "error", "request_id": "init", "error": "boom"},
        }
        with self.assertRaises(ProtocolError):
            self.adapter.feed(failed)
        with self.assertRaises(ProtocolError):
            self.adapter.submit(command(FIRST, text=""))
        with self.assertRaises(ProtocolError):
            self.adapter.set_model(command(CONTROL, "set_model"))

    def test_init_for_another_session_is_reported_for_the_owner_to_refuse(self):
        events = self.feed(init(session="other"))
        self.assertEqual(
            events[0], ("ready", None, {"native_id": "other", "model": "claude-haiku-5-5"})
        )


if __name__ == "__main__":
    unittest.main()
