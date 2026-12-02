"""Sanitized app-server fixtures; no native process or network required."""

import unittest
from types import SimpleNamespace

from captain_barbossa.transport.codex_protocol import Adapter
from captain_barbossa.transport.protocol_state import ProtocolError, Refused


class CodexTransportTests(unittest.TestCase):
    def setUp(self):
        self.launch = {
            "binary": "codex",
            "cwd": "/project",
            "model": "model-a",
            "version": "codex-cli 0.172.0",
        }
        self.adapter = Adapter(self.launch)
        init = self.adapter.start()[0]
        _, frames = self.reply(init, {})
        self.assertEqual(frames[1]["params"]["model"], "model-a")
        events, _ = self.reply(frames[1], {"thread": {"id": "thread"}})
        self.assertEqual(events[0].kind, "ready")

    def reply(self, frame, result):
        return self.adapter.feed({"id": frame["id"], "result": result})

    def command(self, name, **data):
        return SimpleNamespace(id=name, data=data)

    def notify(self, method, **params):
        return self.adapter.feed({"method": method, "params": {"threadId": "thread", **params}})

    def begin(self):
        frame = self.adapter.submit(self.command("first", text="hello"))[0]
        self.reply(frame, {"turn": {"id": "turn"}})
        return frame

    def test_tui_can_attach_before_any_turn_notification(self):
        frame = self.adapter.submit(self.command("first", text="hello"))[0]
        events, _ = self.reply(frame, {"turn": {"id": "turn"}})
        self.assertEqual([event.kind for event in events], ["tui_ready", "accepted"])

    def test_multiple_turns_model_and_receipt_before_reply(self):
        for index in range(2):
            switch = self.adapter.set_model(self.command("model", model="model-b"))[0]
            self.reply(switch, {})
            frame = self.adapter.submit(self.command(str(index), text="same"))[0]
            self.assertNotIn("model", frame["params"])
            self.assertEqual(frame["params"]["clientUserMessageId"], str(index))
            self.assertEqual(frame["params"]["input"], [{"type": "text", "text": "same"}])
            self.notify(
                "item/completed",
                turnId=str(index),
                item={"type": "userMessage", "clientId": str(index), "content": []},
            )
            events, _ = self.reply(frame, {"turn": {"id": str(index)}})
            self.assertEqual([e.kind for e in events], ["tui_ready", "accepted", "consumed"])
            self.notify("turn/completed", turn={"id": str(index), "status": "completed"})
        events, _ = self.notify("thread/settings/updated", threadSettings={"model": "model-b"})
        self.assertEqual(events[0].data["model"], "model-b")

    def test_model_switch_updates_shared_settings_without_a_mail_turn(self):
        for busy in (False, True):
            with self.subTest(busy=busy):
                if busy:
                    self.begin()
                previous = self.adapter.turn
                frame = self.adapter.set_model(self.command("switch", model="model-b"))[0]
                self.assertEqual(frame["method"], "thread/settings/update")
                self.assertEqual(frame["params"], {"threadId": "thread", "model": "model-b"})
                events, _ = self.notify(
                    "thread/settings/updated", threadSettings={"model": "model-b"}
                )
                self.assertEqual(events[0].data, {"model": "model-b"})
                events, frames = self.reply(frame, {})
                self.assertEqual([(e.kind, e.command) for e in events], [("accepted", "switch")])
                self.assertEqual(frames, [])
                self.assertEqual(self.adapter.turn, previous)

    def test_rejected_model_switch_does_not_confirm_requested_model(self):
        frame = self.adapter.set_model(self.command("switch", model="bad"))[0]
        events, frames = self.adapter.feed(
            {"id": frame["id"], "error": {"message": "invalid model"}}
        )
        self.assertEqual([(e.kind, e.command) for e in events], [("rejected", "switch")])
        self.assertEqual(frames, [])
        self.assertIsNone(self.adapter.turn)

    def test_tui_model_change_is_not_overridden_by_owner_mail(self):
        self.notify("thread/settings/updated", threadSettings={"model": "tui-model"})
        frame = self.adapter.submit(self.command("mail", text="hello"))[0]
        self.assertNotIn("model", frame["params"])

    def test_steer_out_of_order_and_bidirectional_ids(self):
        self.begin()
        first = self.adapter.submit(self.command("a", text="same"))[0]
        second = self.adapter.submit(self.command("b", text="same"))[0]
        self.assertEqual(first["params"]["expectedTurnId"], "turn")
        for frame, mail in ((second, "b"), (first, "a")):
            self.assertEqual(frame["params"]["clientUserMessageId"], mail)
            self.assertEqual(frame["params"]["input"], [{"type": "text", "text": "same"}])
            events, _ = self.reply(frame, {"turnId": "turn"})
            self.assertEqual([e.kind for e in events], ["accepted"])
            events, _ = self.notify(
                "item/completed",
                turnId="turn",
                item={"type": "userMessage", "clientId": mail, "content": frame["params"]["input"]},
            )
            self.assertEqual([(e.kind, e.command) for e in events], [("consumed", mail)])
        for method in (
            "item/commandExecution/requestApproval",
            "item/fileChange/requestApproval",
        ):
            events, _ = self.adapter.feed({"id": first["id"], "method": method, "params": {}})
            answer = self.adapter.respond_permission(events[0], True, "allowed")
            self.assertEqual(answer[0]["result"]["decision"], "accept")

    def test_unidentified_or_foreign_items_do_not_receipt_modern_mail(self):
        frame = self.begin()
        for thread, identity in (("thread", None), ("thread", "different"), ("other", "first")):
            with self.subTest(thread=thread, identity=identity):
                events, _ = self.notify(
                    "item/completed",
                    threadId=thread,
                    turnId="turn",
                    item={
                        "type": "userMessage",
                        "clientId": identity,
                        "content": frame["params"]["input"],
                    },
                )
                self.assertEqual(events, [])

    def test_legacy_mail_uses_marker_only_when_item_has_no_client_id(self):
        self.adapter = Adapter({**self.launch, "version": "codex-cli 0.171.9"})
        self.adapter.thread = "thread"
        frame = self.begin()
        self.assertNotIn("clientUserMessageId", frame["params"])
        self.assertEqual(frame["params"]["input"][0]["text"], "hello\n[captain-mail:first]")
        item = {"type": "userMessage", "content": frame["params"]["input"]}
        events, _ = self.notify("item/completed", turnId="turn", item={**item, "clientId": "other"})
        self.assertEqual(events, [])
        events, _ = self.notify("item/completed", turnId="turn", item=item)
        self.assertEqual([(e.kind, e.command) for e in events], [("consumed", "first")])

    def approval(self, method, request=0, **params):
        events, frames = self.adapter.feed(
            {
                "id": request,
                "method": method,
                "params": {"threadId": "thread", "turnId": "turn", "itemId": "item", **params},
            }
        )
        self.assertEqual(frames, [])
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].kind, "permission")
        self.assertEqual(events[0].data["request"], request)
        return events[0]

    def test_command_and_file_approvals_exact_allow_and_deny(self):
        for method, tool in (
            ("item/commandExecution/requestApproval", "Bash"),
            ("item/fileChange/requestApproval", "Edit"),
        ):
            for allow in (True, False):
                for request in (0, "server-request"):
                    with self.subTest(method=method, allow=allow, request=request):
                        event = self.approval(method, request, command="printf safe")
                        self.assertEqual(event.data["tool"], tool)
                        self.assertEqual(
                            self.adapter.respond_permission(event, allow, "policy verdict"),
                            [
                                {
                                    "id": request,
                                    "result": {
                                        "decision": "accept" if allow else "decline",
                                    },
                                }
                            ],
                        )
                        with self.assertRaises(ProtocolError):
                            self.adapter.respond_permission(event, allow, "duplicate")

    def test_unsupported_requests_return_method_specific_denials(self):
        reason = "captain declined"
        for method, expected in (
            ("mcpServer/elicitation/request", {"action": "decline"}),
            ("item/tool/requestUserInput", {"answers": {}}),
            ("item/permissions/requestApproval", {"permissions": {}}),
            ("item/tool/call", {"contentItems": [], "success": False}),
            ("execCommandApproval", {"decision": {"denied": {"rejection": reason}}}),
            ("applyPatchApproval", {"decision": {"denied": {"rejection": reason}}}),
        ):
            with self.subTest(method=method):
                event = self.approval(method)
                self.assertEqual(
                    self.adapter.respond_permission(event, True, reason),
                    [{"id": 0, "result": expected}],
                )

    def test_token_requests_return_rpc_errors(self):
        for method in ("account/chatgptAuthTokens/refresh", "attestation/generate"):
            with self.subTest(method=method):
                event = self.approval(method)
                (reply,) = self.adapter.respond_permission(event, True, "unsupported")
                self.assertEqual(
                    reply, {"id": 0, "error": {"code": -32000, "message": "unsupported"}}
                )

    def test_unknown_approval_kind_returns_method_not_found(self):
        for allow in (False, True):
            with self.subTest(allow=allow):
                event = self.approval(
                    "item/newTool/requestApproval",
                    availableDecisions=["accept"],
                )
                self.assertEqual(event.data["tool"], "unknown")
                self.assertEqual(
                    self.adapter.respond_permission(event, allow, "policy verdict"),
                    [{"id": 0, "error": {"code": -32601, "message": "Method not found"}}],
                )

    def test_available_decisions_never_supply_policy_verdict(self):
        for method in (
            "item/commandExecution/requestApproval",
            "item/fileChange/requestApproval",
        ):
            for allow, offered in ((False, ["accept"]), (True, ["decline"])):
                with self.subTest(method=method, allow=allow):
                    event = self.approval(method, availableDecisions=offered)
                    self.assertEqual(
                        self.adapter.respond_permission(event, allow, "policy verdict"),
                        [
                            {
                                "id": 0,
                                "result": {
                                    "decision": "accept" if allow else "decline",
                                },
                            }
                        ],
                    )

    def test_other_threads_are_ignored_and_their_requests_declined(self):
        # An attached TUI's ephemeral title thread is broadcast to every client.
        self.begin()
        for method, params in (
            ("thread/status/changed", {"status": {"type": "active"}}),
            ("turn/completed", {"turn": {"id": "turn", "status": "completed"}}),
            ("thread/closed", {}),
        ):
            with self.subTest(method=method):
                message = {"method": method, "params": {"threadId": "title", **params}}
                self.assertEqual(self.adapter.feed(message), ([], []))
        self.assertEqual(self.adapter.turn, "turn")
        event = self.approval(
            "item/commandExecution/requestApproval", threadId="title", command="sleep 45"
        )
        self.assertEqual(event.data["tool"], "unknown")
        self.assertEqual(
            self.adapter.respond_permission(event, True, "allowed"),
            [{"id": 0, "result": {"decision": "decline"}}],
        )

    def test_reply_to_unknown_server_request_fails_closed(self):
        event = SimpleNamespace(data={"request": "unknown-server-id"})
        for allow in (False, True):
            with self.subTest(allow=allow), self.assertRaises(ProtocolError):
                self.adapter.respond_permission(event, allow, "policy verdict")

    def test_interrupt_retry_is_bound_and_bounded(self):
        self.begin()
        frame = self.adapter.interrupt(self.command("stop"))[0]
        error = {"code": -32600, "message": "no active turn to interrupt"}
        self.adapter.feed({"id": frame["id"], "error": error})
        _, frames = self.notify("item/started", turnId="turn", item={"type": "commandExecution"})
        self.assertEqual(frames[0]["params"], frame["params"])
        events, _ = self.adapter.feed({"id": frames[0]["id"], "error": error})
        self.assertEqual(events[0].kind, "rejected")
        self.assertEqual(
            self.notify("item/started", turnId="turn", item={"type": "commandExecution"})[1], []
        )

    def test_terminal_rejects_pending_cancellation(self):
        self.begin()
        self.adapter.interrupt(self.command("stop"))
        events, _ = self.notify("turn/completed", turn={"id": "turn", "status": "interrupted"})
        rejected = {e.command: e.data["reason"] for e in events if e.kind == "rejected"}
        self.assertEqual(events[0].kind, "turn")
        self.assertIn("interrupt-unknown", rejected["stop"])
        # The turn's own input was never recorded as a user item, so it went unread.
        self.assertIn("mail-unread", rejected["first"])

    def test_interrupt_cleans_background_terminals_before_acceptance(self):
        self.begin()
        frame = self.adapter.interrupt(self.command("stop"))[0]
        events, frames = self.reply(frame, {})
        self.assertEqual(events, [])
        self.assertEqual(frames[0]["method"], "thread/backgroundTerminals/clean")
        self.assertEqual(frames[0]["params"], {"threadId": "thread"})
        events, frames = self.reply(frames[0], {})
        self.assertEqual([(e.kind, e.command) for e in events], [("accepted", "stop")])
        self.assertEqual(frames, [])

    def test_rejected_frame_is_in_diagnostic(self):
        frame = {"method": "thread/settings/updated", "params": {"threadId": "thread"}}
        with self.assertRaises(ProtocolError) as caught:
            self.adapter.feed(frame)
        self.assertIn(repr(frame), str(caught.exception))

    def test_idle_interrupt_is_refused_not_fatal(self):
        with self.assertRaises(Refused):
            self.adapter.interrupt(self.command("stop"))

    def test_mail_during_pending_turn_start_is_steered_after_it(self):
        first = self.adapter.submit(self.command("first", text="one"))[0]
        self.assertEqual(self.adapter.submit(self.command("second", text="two")), [])
        _, frames = self.reply(first, {"turn": {"id": "turn"}})
        self.assertEqual(frames[0]["method"], "turn/steer")
        self.assertEqual(frames[0]["params"]["expectedTurnId"], "turn")

    def test_file_change_approval_names_the_item_paths(self):
        self.begin()
        change = {"path": "/project/a.py", "kind": {"type": "update"}}
        self.notify(
            "item/started",
            turnId="turn",
            item={"type": "fileChange", "id": "item", "changes": [change]},
        )
        event = self.approval("item/fileChange/requestApproval")
        self.assertEqual(
            event.data["changes"], [{"path": "/project/a.py", "kind": "update", "move": None}]
        )

    def test_launch_options_reach_argv_and_thread(self):
        adapter = Adapter(
            {
                "binary": "codex",
                "cwd": "/p",
                "version": "codex-cli 0.172.0",
                "options": {"args": ["-c", "x=1"], "sandbox": "workspace-write"},
            }
        )
        self.assertEqual(adapter.argv(), ["codex", "app-server", "-c", "x=1"])
        _, frames = adapter.feed({"id": adapter.start()[0]["id"], "result": {}})
        self.assertEqual(frames[1]["params"]["sandbox"], "workspace-write")
        with self.assertRaises(ProtocolError):
            Adapter({"binary": "codex", "cwd": "/p", "version": "codex-cli 0.171.9"}).argv()

    def test_usage_is_snapshot(self):
        usage = {
            "total": {"totalTokens": 100},
            "last": {"totalTokens": 20},
            "modelContextWindow": 1000,
        }
        for _ in range(2):
            events, _ = self.notify("thread/tokenUsage/updated", tokenUsage=usage)
            self.assertEqual(events[0].data, usage)

    def test_tui_started_turn_accepts_interrupt_and_steered_mail(self):
        events, _ = self.notify("turn/started", turn={"id": "tui-turn"})
        self.assertEqual(events[0].data, {"state": "started", "turn": "tui-turn"})
        mail = self.adapter.submit(self.command("mail", text="hello"))[0]
        self.assertEqual(mail["method"], "turn/steer")
        self.assertEqual(mail["params"]["expectedTurnId"], "tui-turn")
        stop = self.adapter.interrupt(self.command("stop"))[0]
        self.assertEqual(stop["params"], {"threadId": "thread", "turnId": "tui-turn"})
        self.notify("turn/completed", turn={"id": "tui-turn", "status": "interrupted"})
        with self.assertRaises(Refused):
            self.adapter.interrupt(self.command("again"))
        mail = self.adapter.submit(self.command("next", text="hello"))[0]
        self.assertEqual(mail["method"], "turn/start")

    def test_foreign_start_does_not_replace_active_turn(self):
        self.notify("turn/started", turn={"id": "tui-turn"})
        self.adapter.feed(
            {
                "method": "turn/started",
                "params": {"threadId": "foreign", "turn": {"id": "other"}},
            }
        )
        self.assertEqual(self.adapter.turn, "tui-turn")
        for turn in (None, "", 12):
            with self.subTest(turn=turn), self.assertRaises(ProtocolError):
                self.notify("turn/started", turn={"id": turn})
        self.assertEqual(self.adapter.turn, "tui-turn")

    def test_malformed_fails_closed(self):
        for message in (
            [],
            {},
            {"id": 999, "result": {}},
            {"method": "x", "params": []},
            {"method": "turn/completed", "params": {}},
        ):
            with self.subTest(message=message), self.assertRaises(ProtocolError):
                self.adapter.feed(message)
