import contextlib
import io
import os
from unittest.mock import patch

from captain_barbossa import cli
from captain_barbossa.commands import agents
from captain_barbossa.coordination import protocol
from captain_barbossa.coordination.crew import Crew
from captain_barbossa.foundation import runtime, sessions, store
from captain_barbossa.native import pane as panes
from captain_barbossa.native.pane import Pane
from tests.home_isolation import HERDR, SessionCase, pane_transport


class CrewTabLabelTests(SessionCase):
    def setUp(self):
        super().setUp()
        pane_transport(self)
        self.enterContext(patch.dict(os.environ, HERDR))
        self.enterContext(patch.object(panes, "READY_POLLS", 1))
        # These fakes don't model a realistic agent status for the mail doorbell; give
        # delivery a clean ring by default (test_submit.py covers nudge_block/nudge directly).
        self.enterContext(patch.object(Pane, "nudge_block", return_value=None))
        self.enterContext(patch.object(Pane, "nudge"))
        self.directory, self.meta = sessions.session(self.project, self.pane, create=True)
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def args(self, *args):
        return cli.parser().parse_args(["--session", self.meta["id"], *args])

    def test_equal_tab_ids_on_different_servers_do_not_share_labels(self):
        endpoint = {"name": "cb-test"}
        self.meta["crew"] = {
            "will": {"name": "Will", "tab": self.pane["tab_id"], "status": "started"},
            "gibbs": {
                "name": "Gibbs",
                "tab": self.pane["tab_id"],
                "herdr": {"name": "other"},
                "status": "started",
            },
        }
        store.write_json(self.directory / "session.json", self.meta)
        args = self.args("crew", "jack", "--agent", "claude", "--task", "build")
        created = {
            "root_pane": {
                "pane_id": "w1:p2",
                "terminal_id": "crew-terminal",
                "tab_id": self.pane["tab_id"],
            }
        }
        with (
            patch(
                "captain_barbossa.workspace.placement.config.flag",
                side_effect=lambda section, key: section == "panel",
            ),
            patch.object(
                agents.crew_server,
                "recruitable",
                return_value={"endpoint": endpoint, "workspace": "hidden"},
            ),
            patch.object(runtime, "herdr", return_value=created) as api,
            patch.object(agents, "executable", return_value="/bin/claude"),
            patch.object(agents, "shell_ready_for_input", return_value=True),
            patch.object(Pane, "wait_for_crew", return_value="idle"),
        ):
            agents.create_crew(args, self.pane, self.project)
        labels = [call for call in api.call_args_list if call.args[:2] == ("tab", "rename")]
        self.assertEqual(len(labels), 1)
        self.assertEqual(labels[0].args, ("tab", "rename", self.pane["tab_id"], "Jack"))
        self.assertEqual(labels[0].kwargs["endpoint"], endpoint)
        current = sessions.read_session(self.project, self.meta["id"], self.pane)
        self.assertEqual(Crew.tab_label(current, self.pane["tab_id"]), "Will")
        self.assertEqual(Crew.tab_label(current, self.pane["tab_id"], endpoint), "Jack")

    def test_tab_label_shows_all_crew_occupants(self):
        """Tab labels update on second crew join and on dismissal."""
        created_jack = {
            "pane": {
                "pane_id": "w1:p2",
                "terminal_id": "crew-terminal-jack",
                "tab_id": "w1:t9",
                "agent": "claude",
                "agent_status": "idle",
            },
            "root_pane": {
                "pane_id": "w1:p2",
                "tab_id": "w1:t9",
                "terminal_id": "crew-terminal-jack",
            },
            "tab_id": "w1:t9",
            "agent": {"name": f"c-{self.meta['id'][:8]}-jack", "agent_status": "working"},
        }
        created_will = {
            "pane": {
                "pane_id": "w1:p3",
                "terminal_id": "crew-terminal-will",
                "tab_id": "w1:t9",
                "agent": "claude",
                "agent_status": "idle",
            },
            "root_pane": {
                "pane_id": "w1:p3",
                "tab_id": "w1:t9",
                "terminal_id": "crew-terminal-will",
            },
            "tab_id": "w1:t9",
            "agent": {"name": f"c-{self.meta['id'][:8]}-will", "agent_status": "working"},
        }

        args_jack = self.args(
            "crew",
            "jack",
            "--agent",
            "claude",
            "--task",
            "build",
            "--placement",
            "tab",
        )
        with (
            patch.object(
                runtime,
                "herdr",
                side_effect=lambda *call, **_: (
                    "❯"
                    if call[:2] == ("agent", "read")
                    else "~/project $ "
                    if call[:2] == ("pane", "read")
                    else created_jack
                ),
            ),
            patch.object(agents, "executable", return_value="/bin/claude"),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            agents.create_crew(args_jack, self.pane, self.project)

        herdr_calls = []

        def track_herdr(*call, **_):
            herdr_calls.append(call)
            if call[:2] == ("agent", "read"):
                return "❯"
            if call[:2] == ("pane", "read"):
                return "~/project $ "
            if call[:2] == ("tab", "rename"):
                return {}
            return created_will

        args_will = self.args(
            "crew", "will", "--agent", "claude", "--task", "review", "--placement", "tab"
        )
        with (
            patch.object(runtime, "herdr", side_effect=track_herdr),
            patch.object(agents, "executable", return_value="/bin/claude"),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            agents.create_crew(args_will, self.pane, self.project)

        rename_calls = [c for c in herdr_calls if c[:2] == ("tab", "rename")]
        self.assertEqual(len(rename_calls), 1, "Should rename tab once when second crew joins")
        self.assertEqual(rename_calls[0][2], "w1:t9", "Should rename the crew tab")
        self.assertEqual(rename_calls[0][3], "Jack +1", "Label should show first crew and +1")

        herdr_calls.clear()

        def track_dismiss(*call, **_):
            herdr_calls.append(call)
            return {}

        args_dismiss = self.args("dismiss", "jack")
        current = sessions.read_session(self.project, self.meta["id"], self.pane)
        crew = Crew.resolve(current, "Jack")
        unread_messages = protocol.unread(crew)
        protocol.receipt(
            crew.session.directory, crew.crew_id, [msg["id"] for msg in unread_messages]
        )
        protocol.change(
            crew,
            self.args(
                "done",
                "Jack",
                "--assignment",
                crew.record["assignment_id"],
                "--report",
                "Fixture complete; no files changed; no blockers",
            ),
            self.project,
        )
        delivery = protocol.poll(crew)
        protocol.poll(crew, delivery["delivery_id"])
        with (
            patch.object(runtime, "herdr", side_effect=track_dismiss),
            patch.object(agents.retirement, "retire", return_value={"lifetime": {"ok": True}}),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            agents.dismiss_crew(args_dismiss, self.pane, self.project)

        rename_calls = [c for c in herdr_calls if c[:2] == ("tab", "rename")]
        self.assertEqual(len(rename_calls), 1, "Should rename tab when crew dismissed")
        self.assertEqual(rename_calls[0][2], "w1:t9", "Should rename the crew tab")
        self.assertEqual(rename_calls[0][3], "Will", "Label should show only remaining crew")
