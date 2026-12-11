"""A protocol owner answers a native approval request with the crew hook gate's verdict:
a flagged command is denied back to the model, a captain grant allows exactly one exact
retry, an owned edit passes and anything the gate cannot read is denied."""

import contextlib
import io
import json
import os
import sys
from types import SimpleNamespace
from unittest.mock import patch

from home_isolation import SessionCase

from captain_barbossa.coordination import events, protocol, protocol_owner
from captain_barbossa.coordination.crew import Crew
from captain_barbossa.foundation import sessions, store
from captain_barbossa.foundation.runtime import CaptainError
from captain_barbossa.native.approval import Verdict
from captain_barbossa.transport.protocol_state import Event


class ProtocolApprovalGateTests(SessionCase):
    def setUp(self):
        super().setUp()
        self.enterContext(contextlib.chdir(self.project))
        self.enterContext(patch.dict(os.environ, {"CAPTAIN_ROLE": "captain"}))
        self.session = sessions.session(self.project, self.pane, session_id="a" * 32, create=True)
        record = {
            "id": "jack",
            "name": "Jack",
            "agent": "captain-jack",
            "incarnation_id": "b" * 32,
            "provider": "codex",
            "execution": "protocol",
            "status": "started",
        }
        self.session.meta["crew"]["jack"] = record
        store.write_json(self.session.meta_path, self.session.meta)
        self.crew = Crew("jack", record, self.session)
        self.assignment = protocol.begin(self.crew, self.project, "edit a", ["a.txt"], ["edit"])
        store.private_dir(self.crew.events.parent)
        self.crew.events.write_text("")
        self.launch = {
            "crew": "jack",
            "incarnation": "b" * 32,
            "native_id": "thread",
            "cwd": str(self.project),
        }

    def decide(self, **data):
        event = Event("permission", data={"request": 0, "turn": "t", "item": "i", **data})
        return protocol_owner.decide(self.session, self.launch, event)

    def test_a_grant_allows_one_exact_retry(self):
        push = "/bin/zsh -lc 'git push origin main'"
        allow, reason = self.decide(tool="Bash", command=push)
        self.assertFalse(allow)
        self.assertIn("[protocol-permission] Captain approval [flagged-", reason)
        protocol.grant(self.crew, self.assignment["id"], "git push origin main")
        self.assertEqual(self.decide(tool="Bash", command=push)[0], True)
        self.assertEqual(self.decide(tool="Bash", command=push)[0], False)

    def pretool(self, command):
        """Codex's PreToolUse hook for the call the owner later sees as item "i"."""
        event = {
            "hook_event_name": "PreToolUse",
            "session_id": "thread",
            "turn_id": "t",
            "tool_use_id": "i",
            "cwd": str(self.project),
            "tool_name": "Bash",
            "tool_input": {"command": command},
        }
        with contextlib.redirect_stdout(io.StringIO()) as output:
            events.append_event([str(self.crew.events), json.dumps(event)])
        return json.loads(output.getvalue() or "{}")

    def test_pretooluse_denies_flagged_effects_and_leaves_the_rest_to_the_sandbox(self):
        self.assertEqual(self.pretool("sleep 45"), {})
        denied = self.pretool("git push origin main")["hookSpecificOutput"]
        self.assertEqual(denied["permissionDecision"], "deny")

    def test_a_grant_spent_at_pretooluse_is_honoured_once_at_the_owner(self):
        protocol.grant(self.crew, self.assignment["id"], "git push origin main")
        self.assertEqual(self.pretool("git push origin main"), {})
        push = "/bin/zsh -lc 'git push origin main'"
        self.assertTrue(self.decide(tool="Bash", command=push)[0])
        self.assertFalse(self.decide(tool="Bash", command=push)[0])

    def finish(self, paths=None):
        with protocol.checkpoint(self.session.directory) as state:
            assignment = state["assignments"][self.assignment["id"]]
            assignment["state"] = "done"
            assignment["actions"] = []
            if paths is not None:
                assignment["paths"] = paths

    def permission(self, provider, command=None, path=None, reuse=None):
        tool = "Bash" if command is not None else "Edit"
        inputs = {"command": command} if command is not None else {"file_path": path}
        return events.permission_decision(
            self.crew.events,
            {
                "provider": provider,
                "cwd": str(self.project),
                "tool_name": tool,
                "tool_input": inputs,
            },
            reuse=reuse,
        )

    def test_done_keeps_reads_tests_protocol_and_last_owned_edits(self):
        self.finish()
        (self.project / "Makefile").write_text("test:\n\t@echo ok\n")
        for provider in ("pi", "codex"):
            for command in (
                "git status",
                "python -m unittest",
                "make test",
                f"{sys.executable} -P -m captain_barbossa ask Jack 'more work?'",
            ):
                with self.subTest(provider=provider, command=command):
                    self.assertEqual(self.permission(provider, command).verdict, Verdict.ALLOW_ONCE)
            self.assertEqual(self.permission(provider, path="a.txt").verdict, Verdict.ALLOW_ONCE)
            for command in (
                "git push origin main",
                "git reset --hard",
                "sleep 45",
                "git commit -m done -- a.txt",
                "touch new.txt",
            ):
                with self.subTest(provider=provider, command=command):
                    self.assertEqual(self.permission(provider, command).verdict, Verdict.DENY)
            self.assertEqual(self.permission(provider, path="new.txt").verdict, Verdict.DENY)
        self.assertTrue(self.decide(tool="Bash", command="git status")[0])
        self.assertTrue(
            self.decide(
                tool="Edit",
                changes=[{"path": str(self.project / "a.txt"), "kind": "add", "move": None}],
            )[0]
        )
        with protocol.checkpoint(self.session.directory) as state:
            self.assertEqual(state["assignments"][self.assignment["id"]]["paths"], ["a.txt"])

    def test_done_never_reuses_one_shot_grants(self):
        protocol.grant(self.crew, self.assignment["id"], "git push origin main")
        self.finish()
        for provider in ("pi", "codex"):
            decision = self.permission(
                provider,
                "git push origin main",
                reuse={
                    "code": "captain-grant",
                    "assignment": self.assignment["id"],
                },
            )
            self.assertEqual(decision.code, "flagged-outward")
            self.assertNotIn("verbatim", decision.reason)

    def test_done_respects_reassigned_descendants_without_blocking_siblings(self):
        self.finish(paths=["src"])
        with protocol.checkpoint(self.session.directory) as state:
            state["assignments"]["other"] = {
                "id": "other",
                "state": "working",
                "paths": ["src/held.txt"],
                "execution_root": str(self.project),
            }
        for provider in ("pi", "codex"):
            for path in ("src/held.txt", "src"):
                self.assertEqual(self.permission(provider, path=path).code, "flagged-crew")
            self.assertEqual(
                self.permission(provider, path="src/free.txt").verdict, Verdict.ALLOW_ONCE
            )
            self.assertEqual(self.permission(provider, "touch src/held.txt").code, "flagged-crew")

    def test_done_checks_other_sessions_and_keeps_lifetime_and_plugin_denials(self):
        self.finish()
        other = sessions.session(self.project, self.pane, session_id="c" * 32, create=True)
        with protocol.checkpoint(other.directory) as state:
            state["assignments"]["other"] = {
                "id": "other",
                "state": "working",
                "paths": ["a.txt"],
            }
        self.assertEqual(self.permission("pi", path="a.txt").code, "flagged-crew")
        with patch.object(events.lifetime, "revoked", return_value=True):
            self.assertEqual(self.permission("pi", "git status").code, "action-not-granted")
        self.session.meta["plugins"] = {"denials": [["git", "status"]]}
        store.write_json(self.session.meta_path, self.session.meta)
        self.assertEqual(self.permission("pi", "git status").code, "plugin-denied")
        for path in (".git/config", "AGENTS.md", str(self.project.parent / "outside.txt")):
            self.assertEqual(self.permission("pi", path=path).code, "flagged-boundary")

    def test_done_check_handler_uses_the_same_limited_scope(self):
        self.finish()
        args = SimpleNamespace(
            command="check",
            assignment=self.assignment["id"],
            incarnation="b" * 32,
            action="read",
            path=[],
        )
        for action, paths in (("read", []), ("search", []), ("test", []), ("edit", ["a.txt"])):
            args.action, args.path = action, paths
            self.assertTrue(protocol.change(self.crew, args, self.project)["allowed"])
        for action, paths in (("commit", ["a.txt"]), ("edit", ["new.txt"])):
            args.action, args.path = action, paths
            with self.assertRaises(CaptainError):
                protocol.change(self.crew, args, self.project)
        with protocol.checkpoint(self.session.directory) as state:
            state["assignments"]["other"] = {
                "id": "other",
                "state": "working",
                "paths": ["a.txt"],
            }
        args.action, args.path = "edit", ["a.txt"]
        with self.assertRaisesRegex(CaptainError, "flagged-crew"):
            protocol.change(self.crew, args, self.project)

    def test_done_ask_and_answer_do_not_reopen_assignment_or_revive_grants(self):
        protocol.grant(self.crew, self.assignment["id"], "git push origin main")
        self.finish()
        args = SimpleNamespace(
            command="ask",
            assignment=self.assignment["id"],
            incarnation="b" * 32,
            question="Can I push?",
        )
        question = protocol.change(self.crew, args, self.project)
        self.assertEqual(protocol.active_assignment(self.crew)["state"], "done")
        self.assertEqual(self.permission("pi", "git push origin main").code, "flagged-outward")
        with self.assertRaisesRegex(CaptainError, "Only one question"):
            protocol.change(self.crew, args, self.project)
        protocol.deliver(
            self.crew,
            "Use a new assignment first.",
            assignment_id=self.assignment["id"],
            question_id=question["question_id"],
            queue_only=True,
        )
        assignment = protocol.active_assignment(self.crew)
        self.assertEqual(assignment["state"], "done")
        self.assertIsNone(assignment["question"])
        self.assertEqual(self.permission("pi", "git push origin main").code, "flagged-outward")
        with self.assertRaisesRegex(CaptainError, "explicit handoff"):
            protocol.deliver(self.crew, "Unscoped followup", queue_only=True)
        with self.assertRaisesRegex(CaptainError, "stale-question-id"):
            protocol.deliver(self.crew, "Stale answer", question_id="old", queue_only=True)

    def test_changed_grant_command_explains_verbatim_retry_without_spending_it(self):
        protocol.grant(self.crew, self.assignment["id"], "git push origin main")
        for provider in ("pi", "codex"):
            decision = self.permission(provider, "git push origin main; echo done")
            self.assertEqual(decision.code, "flagged-outward")
            self.assertIn("rerun the granted command verbatim", decision.reason)
        allow, reason = self.decide(tool="Bash", command="git push origin main; echo done")
        self.assertFalse(allow)
        self.assertIn("rerun the granted command verbatim", reason)
        self.assertTrue(self.decide(tool="Bash", command="git push origin main")[0])
        self.assertFalse(self.decide(tool="Bash", command="git push origin main")[0])

    def test_owned_edit_passes_and_unreadable_requests_deny(self):
        owned = [{"path": str(self.project / "a.txt"), "kind": "add", "move": None}]
        self.assertTrue(self.decide(tool="Edit", changes=owned)[0])
        self.assertFalse(self.decide(tool="Edit", changes=[])[0])
        self.assertFalse(self.decide(tool="unknown")[0])
        self.assertFalse(protocol_owner.decide(None, self.launch, Event("permission"))[0])
