"""Recruiting a crew: the selections it requires, and what it creates once answered."""

import contextlib
import io
import json
import os
import pty
import shlex
import subprocess
import sys
import unittest
from unittest.mock import patch

from captain_barbossa import cli, memory
from captain_barbossa.commands import agents, launch
from captain_barbossa.coordination.crew import Crew
from captain_barbossa.foundation import config, hosts, runtime, sessions, store
from captain_barbossa.foundation.herdr_app import HerdrApp
from captain_barbossa.foundation.host import TerminalIdentity
from captain_barbossa.native import codex_history, models
from captain_barbossa.native import instructions as instruction_prompts
from captain_barbossa.native import pane as panes
from captain_barbossa.native.pane import Pane

# Imported for its side effect: HOME and the captain memory roots are temp directories
# for every test in this process. tests/test_isolation.py guards it.
from tests.home_isolation import HERDR, SessionCase, pane_transport

# create_crew's shell_ready_for_input polls a raw `pane read`, which needs text; a
# fixture built to return a dict for every herdr call would otherwise blow up on it.
SETTLED_SHELL_TEXT = "~/project $ "


def pane_stub(base):
    """Wrap a herdr stub so a `pane read` returns settled shell text instead of
    whatever `base` answers everything else with (a dict, `base` being callable or not)."""

    def api(*call, **kwargs):
        if call[:2] == ("pane", "read"):
            return SETTLED_SHELL_TEXT
        result = base(*call, **kwargs) if callable(base) else base
        if call[:2] in (("pane", "split"), ("tab", "create")):
            result = dict(result)
            key = "pane" if call[0] == "pane" else "root_pane"
            if key in result:
                result[key] = {"terminal_id": "crew-terminal", "tab_id": "w1:t1", **result[key]}
        return result

    return api


class RecruitTests(SessionCase):
    def setUp(self):
        super().setUp()
        pane_transport(self)
        self.enterContext(patch.dict(os.environ, HERDR))
        self.enterContext(patch.object(panes, "READY_POLLS", 1))
        # nudge_block/nudge read a realistic agent status these ad hoc herdr fakes don't model;
        # a mail doorbell is not what these tests exercise, so give delivery a clean ring by
        # default. test_submit.py covers nudge_block/nudge themselves against real fakes.
        self.enterContext(patch.object(Pane, "nudge_block", return_value=None))
        self.enterContext(patch.object(Pane, "nudge"))
        self.directory, self.meta = sessions.session(self.project, self.pane, create=True)
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def args(self, *args):
        return cli.parser().parse_args(["--session", self.meta["id"], *args])

    def app_session(self):
        parent = TerminalIdentity("herdr-app", "/core.sock", "t1", "w1", "w1:t1", "w1:p1")
        self.pane["host"] = hosts.binding(HerdrApp("/app.sock"), parent)
        self.meta["host"] = self.pane["host"]
        store.write_json(self.directory / "session.json", self.meta)
        return TerminalIdentity("herdr-app", "/core.sock", "t2", "w1", "w1:t2", "w1:p2")

    def test_app_recruit_routes_creation_and_launcher_without_tui_calls(self):
        self.assert_app_tab_recruitment()

    def test_app_pane_placement_falls_back_to_tab(self):
        self.assert_app_tab_recruitment("--placement", "pane")

    def test_app_auto_split_flags_fall_back_to_tab(self):
        self.assert_app_tab_recruitment(
            "--placement", "pane", "--direction", "auto", "--split-pane", "auto"
        )

    def assert_app_tab_recruitment(self, *flags):
        child = self.app_session()
        args = self.args(
            "crew", "Jack", "--agent", "pi", "--model", "openai/test", "--task", "review", *flags
        )
        with (
            contextlib.redirect_stderr(io.StringIO()) as stderr,
            patch.object(agents, "executable", return_value="/bin/pi"),
            patch.object(models, "resolve_model", return_value="openai/test"),
            patch.object(HerdrApp, "open_terminal", return_value=child) as opened,
            patch.object(HerdrApp, "send_text") as sent,
            patch.object(Pane, "wait_for_crew", return_value="idle"),
            patch.object(runtime, "herdr") as tui,
        ):
            agents.create_crew(args, self.pane, self.project)
        tui.assert_not_called()
        self.assertEqual(opened.call_args.kwargs["argv"], ["/bin/sh"])
        self.assertEqual(opened.call_args.kwargs["cwd"], self.project)
        self.assertEqual(opened.call_args.kwargs["env"]["CAPTAIN_CREW"], "jack")
        sent.assert_called_once_with(child, '/bin/sh "$CAPTAIN_CREW_LAUNCHER"')
        saved = store.read_json(self.directory / "session.json")["crew"]["jack"]
        self.assertEqual(saved["host"]["terminal_id"], "t2")
        self.assertEqual(saved["host"]["app_socket"], "/app.sock")
        self.assertEqual(saved["placement"], "tab")
        self.assertIn('"placement": "Herdr app tabs"', stderr.getvalue())
        self.assertEqual(saved["status"], "started")
        lifetime = store.read_json(self.directory / "lifetimes" / f"{saved['lifetime_id']}.json")
        self.assertEqual(lifetime["pane"]["host"], saved["host"])

    def test_app_explicit_split_refuses_before_terminal_creation(self):
        self.app_session()
        for flags in (("--direction", "vertical"), ("--split-pane", "w1:p1")):
            args = self.args(
                "crew", "--agent", "pi", "--task", "review", "--placement", "pane", *flags
            )
            with (
                self.subTest(flags=flags),
                patch.object(HerdrApp, "open_terminal") as opened,
                patch.object(runtime, "herdr") as tui,
            ):
                with self.assertRaisesRegex(runtime.CaptainError, "splits are not supported"):
                    agents.create_crew(args, self.pane, self.project)
                opened.assert_not_called()
                tui.assert_not_called()
                self.assertEqual(store.read_json(self.directory / "session.json")["crew"], {})

    def test_recruitment_stores_an_optional_task_label(self):
        current = sessions.Session(self.directory, self.meta)
        crew = Crew(
            "jack",
            {"name": "Jack", "incarnation_id": "first", "checkout": "shared"},
            current,
        )
        current.meta["crew"][crew.crew_id] = crew.record
        store.write_json(current.meta_path, current.meta)
        args = self.args(
            "crew", "Jack", "--task", "Review panel changes", "--label", "Panel review"
        )

        assignment = agents.begin_recruitment(crew, self.project, args)

        stored = store.read_json(self.directory / "protocol.json")["assignments"][assignment["id"]]
        self.assertEqual(stored["label"], "Panel review")
        self.assertEqual(stored["original_task"], "Review panel changes")

    def test_legacy_shared_recruitment_stays_unmanaged_without_migration(self):
        from captain_barbossa import lifetime
        from captain_barbossa.native import native_history

        args = self.args(
            "crew",
            "jack",
            "--agent",
            "codex",
            "--task",
            "review",
            "--checkout",
            "shared",
            "--placement",
            "tab",
        )
        created = {"root_pane": {"pane_id": "w1:p9"}, "tab_id": "w1:t9"}
        with (
            patch.object(agents, "is_durable", return_value=False),
            patch.object(agents, "executable", return_value="/bin/codex"),
            patch.object(runtime, "herdr", side_effect=pane_stub(created)),
            patch.object(Pane, "wait_for_crew"),
            patch.object(native_history, "prepare") as history,
            patch.object(lifetime, "prepare") as prepare,
            contextlib.redirect_stderr(io.StringIO()) as error,
        ):
            agents.create_crew(args, self.pane, self.project)
        history.assert_not_called()
        prepare.assert_not_called()
        saved = store.read_json(self.directory / "session.json")["crew"]["jack"]
        self.assertEqual(saved["execution_root"], str(self.project))
        self.assertEqual(saved["outside_dirs"], [])
        self.assertNotIn("lifetime_id", saved)
        self.assertIn("cleanup is unavailable", error.getvalue())
        self.assertIn("exec /bin/codex", (self.directory / "crew-jack.sh").read_text())

    def test_linked_captain_checkout_refuses_isolation_before_native_launch(self):
        (self.project / ".git").write_text("gitdir: /unrelated/admin\n")
        with (
            patch.object(runtime, "herdr") as herdr,
            patch.object(config, "flag", return_value=True),
            self.assertRaisesRegex(runtime.CaptainError, "unsupported-checkout.*--checkout shared"),
        ):
            agents.create_crew(
                self.args("crew", "--task", "edit src", "--checkout", "worktree"),
                self.pane,
                self.project,
            )
        herdr.assert_not_called()
        self.assertEqual(store.read_json(self.directory / "session.json")["crew"], {})

    def test_failed_worktree_creation_keeps_identity_but_releases_crew_name(self):
        from captain_barbossa.checkout import worktrees

        current = sessions.Session(self.directory, self.meta)
        crew = Crew(
            "jack",
            {
                "id": "jack",
                "name": "Jack",
                "incarnation_id": "a" * 32,
                "checkout": "worktree",
                "provider": "codex",
            },
            current,
        )
        with (
            patch.object(config, "flag", return_value=True),
            patch.object(worktrees, "reserve", return_value={"id": "a" * 32}),
            patch.object(worktrees, "create", side_effect=runtime.CaptainError("creation failed")),
            patch.object(runtime, "herdr") as herdr,
            self.assertRaisesRegex(runtime.CaptainError, "creation failed"),
        ):
            agents.begin_recruitment(crew, self.project, self.args("crew", "--task", "edit src"))
        saved = store.read_json(current.meta_path)["crew"]["jack"]
        self.assertEqual(saved["status"], "dismissed")
        self.assertEqual(saved["worktree_id"], "a" * 32)
        self.assertIn("creation failed", saved["startup_error"])
        self.assertFalse(Crew.name_reserved(current, "jack"))
        herdr.assert_not_called()

    def test_interrupted_foreground_recruit_stays_on_the_roster_until_dismissed(self):
        from captain_barbossa.coordination import protocol

        def recruit(module, name):
            args = self.args(
                "crew", "jack", "--agent", "codex", "--task", "edit src", "--owns", "src",
                "--allow", "edit", "--checkout", "shared", "--placement", "tab",
            )  # fmt: skip
            with (
                patch.object(agents, "executable", return_value="/bin/codex"),
                patch.object(runtime, "herdr", side_effect=pane_stub({})),
                patch.object(module, name, side_effect=SystemExit("recruiter killed")),
                self.assertRaises(SystemExit),
            ):
                agents.create_crew(args, self.pane, self.project)
            return store.read_json(self.directory / "session.json")["crew"]["jack"]

        def dismiss():
            with patch.object(runtime, "herdr", return_value={}):
                agents.dismiss_crew(self.args("dismiss", "jack"), self.pane, self.project)

        def wait(*name):
            with (
                patch.object(runtime, "herdr", side_effect=runtime.CaptainError("pane_not_found")),
                contextlib.redirect_stdout(io.StringIO()) as output,
            ):
                agents.wait_crew(
                    self.args("wait", *(name or ["--all"]), "--timeout", "0", "--json"),
                    self.pane,
                    self.project,
                )
            return json.loads(output.getvalue())

        recruiter = lambda: store.lock(self.directory / "crew.lock")  # noqa: E731
        # Killed before begin: published, reported as unreserved, and retired by dismiss.
        record = recruit(protocol, "begin")
        self.assertEqual(record["status"], "starting")
        current = sessions.Session(self.directory, store.read_json(self.directory / "session.json"))
        self.assertTrue(agents.unreserved(Crew("jack", record, current)))
        with recruiter():  # a recruiter still holding the crew lock is launching, not failed
            self.assertEqual(wait()["deliveries"], [])
        self.assertIn("[recruit-start]", wait()["deliveries"][0]["summary"])
        with contextlib.redirect_stdout(io.StringIO()) as output:
            agents.status_crew(self.args("status"), self.pane, self.project)
        self.assertIn("[recruit-start]", output.getvalue())
        dismiss()
        # Killed after begin: wait reports it once no recruiter is live, and dismiss releases it.
        record = recruit(protocol, "outside_dirs")
        assignment = protocol.active_assignment(Crew("jack", record, current))
        self.assertEqual(assignment["incarnation_id"], record["incarnation_id"])
        with recruiter():
            self.assertEqual(wait("jack")["status"], "timeout")
            self.assertEqual(wait()["deliveries"], [])
        response = wait("jack")
        self.assertEqual(response["status"], "error")
        self.assertIn("startup failed", response["summary"])
        dismiss()
        self.assertEqual(protocol.active_assignment(Crew("jack", record, current))["state"], "done")

    def test_ordinary_begin_failure_records_the_error_and_frees_the_name(self):
        args = self.args(
            "crew", "jack", "--agent", "codex", "--task", "edit {{path}}", "--checkout",
            "shared", "--placement", "tab",
        )  # fmt: skip
        with (
            patch.object(agents, "executable", return_value="/bin/codex"),
            patch.object(runtime, "herdr", side_effect=pane_stub({})) as herdr,
            self.assertRaisesRegex(runtime.CaptainError, "placeholder"),
        ):
            agents.create_crew(args, self.pane, self.project)
        current = sessions.Session(self.directory, store.read_json(self.directory / "session.json"))
        self.assertEqual(current.meta["crew"]["jack"]["status"], "dismissed")
        self.assertIn("placeholder", current.meta["crew"]["jack"]["startup_error"])
        self.assertFalse(Crew.name_reserved(current, "jack"))
        self.assertNotIn(("tab", "create"), [call.args[:2] for call in herdr.call_args_list])

    def test_crew_name_is_case_insensitive_and_refusals_are_distinct(self):
        self.meta["crew"] = {"jack": {"id": "jack", "name": "Jack", "agent": "c-jack"}}
        store.write_json(self.directory / "session.json", self.meta)
        base = ("crew", "--agent", "claude", "--task", "x", "--placement", "pane")
        with (
            patch.object(
                runtime,
                "herdr",
                side_effect=pane_stub(
                    {
                        "tabs": [{"tab_id": self.pane["tab_id"]}],
                        "panes": [self.pane],
                    }
                ),
            ),
            patch.object(agents, "executable", side_effect=lambda name: f"/bin/{name}"),
        ):
            with self.assertRaisesRegex(runtime.CaptainError, "'Jack' already exists"):
                agents.create_crew(self.args(base[0], "Jack", *base[1:]), self.pane, self.project)
            with self.assertRaisesRegex(runtime.CaptainError, "'Nobody' is not on the crew roster"):
                agents.create_crew(self.args(base[0], "Nobody", *base[1:]), self.pane, self.project)

    def test_captain_requires_an_agent_selection(self):
        for provider in ("claude", "codex"):
            with (
                self.subTest(provider=provider),
                patch.object(runtime, "herdr"),
                patch.object(launch, "executable", side_effect=lambda name: f"/bin/{name}"),
                patch.object(os, "execvpe") as execute,
                patch.object(sys.stdin, "isatty", return_value=True),
                patch(
                    "captain_barbossa.workspace.prompts.questionary.select",
                    **{"return_value.unsafe_ask.return_value": provider},
                ) as ask,
            ):
                launch.launch(self.args(), self.pane, self.project)
                self.assertEqual(execute.call_args.args[0], f"/bin/{provider}")
                self.assertIn("Choose your captain", ask.call_args.args[0])
        with (
            patch.object(sys.stdin, "isatty", return_value=True),
            patch(
                "captain_barbossa.workspace.prompts.questionary.select",
                **{"return_value.unsafe_ask.return_value": None},
            ),
            patch.object(runtime, "herdr") as api,
        ):
            with self.assertRaisesRegex(runtime.CaptainError, "cancelled"):
                launch.launch(self.args(), self.pane, self.project)
            api.assert_not_called()

    def test_crew_requires_choices_and_cancellation_creates_nothing(self):
        for flags in (
            (),
            ("--placement", "pane"),
        ):
            args = self.args("crew", "--task", "build", *flags)
            with (
                self.subTest(flags=flags),
                patch.object(sys.stdin, "isatty", return_value=False),
                patch.object(runtime, "herdr") as api,
            ):
                with self.assertRaisesRegex(runtime.CaptainError, "Ask the user"):
                    agents.create_crew(args, self.pane, self.project)
                api.assert_not_called()
        for answers in ([None],):
            with (
                patch.object(sys.stdin, "isatty", return_value=True),
                patch(
                    "captain_barbossa.workspace.prompts.questionary.select",
                    **{"return_value.unsafe_ask.side_effect": answers},
                ),
                patch.object(runtime, "herdr") as api,
            ):
                with self.assertRaisesRegex(runtime.CaptainError, "cancelled"):
                    agents.create_crew(
                        self.args("crew", "--task", "build"), self.pane, self.project
                    )
                api.assert_not_called()

    def pane_list(self):
        return {
            "panes": [
                {"pane_id": "w1:p1", "tab_id": "w1:t1", "terminal_title_stripped": "zsh"},
                {"pane_id": "w1:p5", "tab_id": "w1:t1", "label": "Will", "agent": "claude"},
                {"pane_id": "w1:p9", "tab_id": "w1:t2", "terminal_title_stripped": "vim"},
                {"pane_id": "w1:p8", "tab_id": "w1:t3"},
                {"pane_id": None, "tab_id": "w1:t1"},
                {"pane_id": "w1:p7", "tab_id": None},
                "junk",
            ]
        }

    def tab_list(self):
        return {
            "tabs": [
                {"tab_id": "w1:t1", "label": "Captain Barbossa", "number": 1},
                {"tab_id": "w1:t2", "number": 2},
                {"tab_id": None, "label": "ghost"},
            ]
        }

    def listing(self, *call, **_):
        if call[:2] == ("tab", "list"):
            return self.tab_list()
        if call[:2] == ("pane", "list"):
            return self.pane_list()
        if call[:2] == ("agent", "read"):
            return self.EMPTY_COMPOSER
        return None

    EMPTY_COMPOSER = "› Ask Codex to do anything"

    LISTING_CALLS = (("tab", "list", "--workspace", "w1"), ("pane", "list", "--workspace", "w1"))

    def test_crew_creates_chosen_topology_then_starts_native_agent(self):
        for placement, provider, name, display_name in (
            ("pane", "codex", "jack", "Jack"),
            ("tab", "claude", "will", "Will"),
        ):
            with self.subTest(placement=placement):
                task = 'Check quotes " and $() and `backticks`\nThen report.'
                args = self.args(
                    "crew",
                    "--task",
                    task,
                    "--placement",
                    placement,
                    *(
                        ["--direction", "vertical", "--split-pane", "w1:p1"]
                        if placement == "pane"
                        else []
                    ),
                )
                created = {
                    "pane": {"pane_id": "w1:p2", "agent": provider, "agent_status": "idle"},
                    "root_pane": {"pane_id": "w1:p3"},
                    "tab_id": "w1:t9",
                    "agent": {
                        "name": f"c-{self.meta['id'][:8]}-{name}",
                        "agent_status": "working",
                    },
                }
                with (
                    patch.object(
                        runtime,
                        "herdr",
                        side_effect=pane_stub(lambda *call, **_: self.listing(*call) or created),
                    ) as api,
                    patch.object(agents, "executable", return_value=f"/bin/{provider}"),
                    patch.object(sys.stdin, "isatty", return_value=True),
                    patch(
                        "captain_barbossa.workspace.prompts.questionary.select",
                        **{
                            "return_value.unsafe_ask.side_effect": [provider, placement]
                            + (["vertical", "w1:p1"] if placement == "pane" else [])
                        },
                    ) as ask,
                    contextlib.redirect_stdout(io.StringIO()) as output,
                ):
                    agents.create_crew(args, self.pane, self.project)
                result = json.loads(output.getvalue())
                self.assertEqual(result["name"], display_name)
                self.assertEqual(result["status"], "started")
                self.assertNotIn("task", result)
                # The composer read that confirms the task left the input box is not topology.
                calls = [call for call in api.call_args_list if call.args[:2] != ("agent", "read")]
                self.assertIn("Choose your crew agent", ask.call_args_list[0].args[0])
                self.assertEqual(ask.call_count, 1)
                if placement == "pane":
                    self.assertEqual(calls[0].args[:2], ("pane", "split"))
                    self.assertEqual(calls[0].args[calls[0].args.index("--pane") + 1], "w1:p1")
                    self.assertEqual(calls[0].args[calls[0].args.index("--direction") + 1], "right")
                    self.assertEqual(result["direction"], "vertical")
                    self.assertEqual(result["split_pane"], "w1:p1")
                    self.assertEqual(result["tab"], "w1:t1")
                else:
                    self.assertEqual(len(ask.call_args_list), 1)
                    self.assertEqual(calls[0].args[:2], ("tab", "create"))
                    self.assertIsNone(result["direction"])
                    self.assertEqual(result["tab"], "w1:t9")
                self.assertIn(f"CAPTAIN_SESSION={self.meta['id']}", calls[0].args)
                run = next(call for call in calls if call.args[:2] == ("pane", "run"))
                self.assertEqual(run.args[-1], '/bin/sh "$CAPTAIN_CREW_LAUNCHER"')
                self.assertEqual(run.kwargs, {"expect_output": False})
                # The task is mailed, not typed; the fake agent status ("working") also
                # holds the doorbell, so no "agent prompt" call carries it either.
                self.assertNotIn(("agent", "prompt"), [call.args[:2] for call in calls])
                (mail_path,) = (self.directory / "mail" / name).glob("*.json")
                mail = json.loads(mail_path.read_text())
                self.assertEqual(mail["text"], task)
                self.assertNotIn(result["assignment_id"], mail["text"])
                self.assertEqual(
                    [call.args[:2] for call in calls].count(("agent", "send-keys")),
                    0,
                )
                saved = store.read_json(self.directory / "session.json")["crew"][name]
                self.assertEqual(saved["task"], task)
                self.assertEqual(saved["id"], name)
                self.assertEqual(saved["name"], display_name)
                self.assertEqual(saved["agent"], f"c-{self.meta['id'][:8]}-{name}")
                self.assertEqual(saved["status"], "started")
                self.assertEqual(saved["provider"], provider)
                self.assertIn(
                    ("pane", "rename", saved["pane"], display_name), [call.args for call in calls]
                )
                if placement == "tab":
                    self.assertEqual(
                        calls[0].args[calls[0].args.index("--label") + 1], display_name
                    )
                launcher = self.directory / f"crew-{name}.sh"
                from captain_barbossa import lifetime

                launch = lifetime.read(
                    sessions.Session(self.directory, self.meta), saved["lifetime_id"]
                )
                self.assertIn(f"crew member {display_name}", " ".join(launch["argv"]))
                self.assertIn("lifetime import run", launcher.read_text())
                labels = {
                    label
                    for row in memory.rows(self.directory / "graph.json")
                    for label in (row["source"], row["target"])
                }
                self.assertIn(display_name, labels)
                self.assertIn(task, labels)
                self.assertIn(f"CAPTAIN_CREW_LAUNCHER={launcher}", calls[0].args)
                self.assertEqual(launcher.stat().st_mode & 0o777, 0o600)
                self.assertEqual(list(self.project.iterdir()), [])

    def test_long_native_instructions_survive_canonical_terminal_input(self):
        # The pty is not a controlling terminal: launch must still run, without a handoff.
        native = self.root / "fake agent's cli"
        received = self.root / "received.json"
        capture = "import json, os, sys; from pathlib import Path; Path(os.environ['CAPTAIN_TEST_ARGS']).write_text(json.dumps(sys.argv[1:]))"
        native.write_text(
            "#!/bin/sh\nexec " + shlex.join([sys.executable, "-c", capture]) + ' "$@"\n'
        )
        native.chmod(0o700)
        for provider, name in (("codex", "jack"), ("claude", "gibbs")):
            with self.subTest(provider=provider):
                instructions = (
                    "Long instructions: " + "quotes ' \" `false` $(false) \\ and newlines\n" * 100
                )
                args = self.args(
                    "crew",
                    name,
                    "--agent",
                    provider,
                    "--task",
                    "check",
                    "--placement",
                    "pane",
                    "--direction",
                    "vertical",
                    "--split-pane",
                    "w1:p1",
                )
                created = {"pane": {"pane_id": "w1:p2", "agent": provider, "agent_status": "idle"}}
                created["agent"] = {"name": f"c-{self.meta['id'][:8]}-{name}"}
                with (
                    patch.object(runtime, "herdr", side_effect=pane_stub(created)) as api,
                    patch.object(agents, "executable", return_value=str(native)),
                    patch.object(
                        instruction_prompts, "agent_instructions", return_value=instructions
                    ),
                    patch(
                        "captain_barbossa.native.native_history.prepare",
                        return_value={"argv": ["--session-id", "owned-native-session"], "env": {}},
                    ),
                ):
                    agents.create_crew(args, self.pane, self.project)
                command = next(
                    call.args[-1] for call in api.call_args_list if call.args[:2] == ("pane", "run")
                )
                env = dict(
                    os.environ,
                    CAPTAIN_CREW_LAUNCHER=str(self.directory / f"crew-{name}.sh"),
                    CAPTAIN_TEST_ARGS=str(received),
                )
                master, slave = pty.openpty()
                try:
                    self.assertLess(len(command.encode()), os.fpathconf(slave, "PC_MAX_CANON"))
                    # read waits in canonical mode, as a newly opened terminal can do.
                    with subprocess.Popen(
                        ["/bin/sh", "-c", 'IFS= read -r command; eval "$command"'],
                        stdin=slave,
                        stdout=slave,
                        stderr=slave,
                        env=env,
                    ) as process:
                        try:
                            os.write(master, (command + "\n").encode())
                            self.assertEqual(process.wait(timeout=10), 0)
                        finally:
                            if process.poll() is None:
                                process.kill()
                    expected_instructions = instructions
                    if provider == "codex":
                        incarnation = store.read_json(self.directory / "session.json")["crew"][
                            name
                        ]["incarnation_id"]
                        expected_instructions += "\n" + codex_history.marker(incarnation) + "\n"
                    self.assertEqual(
                        json.loads(received.read_text()),
                        instruction_prompts.native_args(
                            provider,
                            expected_instructions,
                            models.tiers_for(provider)["cheap"],
                            events=Crew(
                                name,
                                store.read_json(self.directory / "session.json")["crew"][name],
                                sessions.Session(self.directory, self.meta),
                            ).events,
                        )
                        + ["--session-id", "owned-native-session"],
                    )
                finally:
                    os.close(master)
                    os.close(slave)


if __name__ == "__main__":
    unittest.main()
