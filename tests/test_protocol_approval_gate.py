"""A protocol owner answers a native approval request with the crew hook gate's verdict:
a flagged command is denied back to the model, a captain grant allows exactly one exact
retry, an owned edit passes and anything the gate cannot read is denied."""

import contextlib
import io
import json
import os
from unittest.mock import patch

from home_isolation import SessionCase

from captain_barbossa import events, protocol, protocol_owner, sessions, store
from captain_barbossa.crew import Crew
from captain_barbossa.protocol_state import Event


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

    def test_owned_edit_passes_and_unreadable_requests_deny(self):
        owned = [{"path": str(self.project / "a.txt"), "kind": "add", "move": None}]
        self.assertTrue(self.decide(tool="Edit", changes=owned)[0])
        self.assertFalse(self.decide(tool="Edit", changes=[])[0])
        self.assertFalse(self.decide(tool="unknown")[0])
        self.assertFalse(protocol_owner.decide(None, self.launch, Event("permission"))[0])
