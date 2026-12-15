"""A session's checkout supplies content without moving its coordination namespace."""

import contextlib
import io
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from captain_barbossa import cli, memory
from captain_barbossa.checkout import execution
from captain_barbossa.commands import agents, do, inspection, launch
from captain_barbossa.coordination import events, protocol
from captain_barbossa.coordination.crew import Crew
from captain_barbossa.foundation import checkout_identity, config, sessions, store
from captain_barbossa.foundation.runtime import CaptainError
from captain_barbossa.workspace import onboarding, panel_state
from tests.home_isolation import GitProjectCase


class CaptainCheckoutBindingTests(GitProjectCase):
    def setUp(self):
        super().setUp()
        self.checkout = self.base / "linked"
        self.git("worktree", "add", "-b", "feature", str(self.checkout))
        previous = Path.cwd()
        os.chdir(self.checkout)
        self.addCleanup(os.chdir, previous)
        self.addCleanup(config.settings.cache_clear)
        config.settings.cache_clear()
        self.session = sessions.session(self.project, None, create=True)
        self.env = self.enterContext(
            patch.dict(
                os.environ,
                {"CAPTAIN_PROJECT": str(self.project), "CAPTAIN_SESSION": self.session.meta["id"]},
            )
        )

    def test_canonical_namespace_and_explicit_override(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(store.project_root(), self.project)
        self.assertEqual(store.project_root(), self.project)
        self.assertEqual(
            store.read_storage(self.base, store.project_root()),
            store.read_storage(self.base, self.project),
        )
        with patch.dict(os.environ, {"CAPTAIN_PROJECT": str(self.checkout)}):
            self.assertEqual(store.project_root(), self.checkout)

    def test_old_worktree_namespace_is_reported_not_migrated(self):
        namespace = store.read_storage(self.base / "state", self.checkout)
        namespace.mkdir(parents=True)
        (namespace / "graph.json").write_text("{}")
        with patch.dict(os.environ, {"CAPTAIN_MEMORY_ROOT": str(self.base / "state")}, clear=True):
            with self.assertRaisesRegex(CaptainError, "worktree-local"):
                store.project_root()
        self.assertTrue((namespace / "graph.json").exists())

    def test_separate_git_dir_and_submodule_keep_local_identity(self):
        separate = self.base / "separate"
        separate.mkdir()
        self.git("init", "--separate-git-dir", str(self.base / "git-storage"), root=separate)
        self.git(
            "-c",
            "protocol.file.allow=always",
            "submodule",
            "add",
            str(self.checkout),
            "sub",
        )
        for checkout in (separate, self.project / "sub"):
            with self.subTest(checkout=checkout), contextlib.chdir(checkout):
                with patch.dict(os.environ, {}, clear=True):
                    self.assertEqual(store.project_root(), checkout)
                self.assertEqual(checkout_identity.canonical(checkout), checkout)
                meta = {"project": str(checkout), "checkout": checkout_identity.bind(checkout)}
                self.assertEqual(checkout_identity.resolve(meta), checkout)

    def _conflict_crews(self):
        os.chdir(self.project)
        main = sessions.session(self.project, None, create=True)
        with contextlib.chdir(self.checkout):
            linked = sessions.session(self.project, None, create=True)
        crews = []
        for name, current in (("jack", main), ("will", linked)):
            crew = Crew(name, {"name": name, "provider": "pi", "incarnation_id": name}, current)
            current.meta["crew"][name] = crew.record
            store.write_json(current.meta_path, current.meta)
            crews.append(crew)
        return crews

    def test_absolute_and_relative_ownership_conflict_in_both_recruitment_orders(self):
        absolute = str(self.project / "src/x.py")
        for reverse in (False, True):
            main, linked = self._conflict_crews()
            first, owned, second, proposed = (
                (main, "src/x.py", linked, absolute)
                if reverse
                else (linked, absolute, main, "src/x.py")
            )
            assignment = protocol.begin(first, self.project, "task", [owned], ["read"])
            with self.assertRaisesRegex(CaptainError, "owned-path-conflict"):
                protocol.begin(second, self.project, "task", [proposed], ["read"])
            with protocol.checkpoint(first.session.directory) as state:
                state["assignments"][assignment["id"]]["state"] = "done"

    def test_auto_claim_checks_absolute_ownership_against_its_own_checkout(self):
        main, linked = self._conflict_crews()
        target = self.project / "src/x.py"
        target.parent.mkdir()
        target.write_text("old")
        self.git("add", "src/x.py")
        self.git(
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.test",
            "commit",
            "-m",
            "file",
        )
        protocol.begin(linked, self.project, "task", [str(target)], ["read"])
        protocol.begin(main, self.project, "task", ["other.py"], ["edit"])
        decision = events.permission_decision(
            main.events,
            {
                "provider": "pi",
                "tool_name": "edit",
                "cwd": str(self.project),
                "tool_input": {"path": "src/x.py", "oldText": "old", "newText": "new"},
            },
        )
        self.assertEqual(decision.code, "flagged-crew")
        self.assertNotIn("src/x.py", protocol.active_assignment(main)["paths"])

    def test_binding_is_immutable_and_legacy_stays_on_project(self):
        self.assertEqual(execution.root(self.session, {}), self.checkout)
        os.chdir(self.project)
        reopened = sessions.session(self.project, None, self.session.meta["id"])
        self.assertEqual(reopened.meta["checkout"], self.session.meta["checkout"])
        with self.assertRaisesRegex(CaptainError, "immutable"):
            with sessions.crew_meta(self.session.directory) as meta:
                meta["checkout"]["path"] = str(self.project)
        legacy = self.session._replace(meta={"project": str(self.project)})
        self.assertEqual(execution.root(legacy, {}), self.project)

    def test_device_number_changes_are_allowed_but_inode_changes_are_refused(self):
        for checkout in (self.project, self.checkout):
            with self.subTest(checkout=checkout):
                binding = checkout_identity.bind(checkout)
                stamps = [key for key in binding if key.endswith("identity") and binding[key]]
                for key in stamps:
                    device, inode = binding[key]
                    binding[key] = [device + 1, inode]
                meta = {"project": str(self.project), "checkout": binding}
                self.assertEqual(checkout_identity.resolve(meta), checkout)
                for key in stamps:
                    with self.subTest(stamp=key):
                        device, inode = binding[key]
                        changed = meta | {"checkout": binding | {key: [device, inode + 1]}}
                        with self.assertRaisesRegex(CaptainError, "checkout identity changed"):
                            checkout_identity.resolve(changed)

    def test_missing_replaced_or_repointed_checkout_never_falls_back(self):
        os.chdir(self.project)
        moved = self.base / "moved"
        self.checkout.rename(moved)
        with self.assertRaises(CaptainError):
            checkout_identity.resolve(self.session.meta)
        self.checkout.mkdir()
        with self.assertRaises(CaptainError):
            checkout_identity.resolve(self.session.meta)

    def test_reciprocal_git_identity_and_null_binding_are_refused(self):
        admin = Path(self.session.meta["checkout"]["gitdir"])
        (admin / "gitdir").write_text(str(self.project / ".git"))
        with self.assertRaises(CaptainError):
            checkout_identity.resolve(self.session.meta)
        with self.assertRaises(CaptainError):
            checkout_identity.resolve({"project": str(self.project), "checkout": None})

    def test_legacy_metadata_is_not_upgraded_and_keeps_main_content(self):
        legacy = dict(self.session.meta)
        legacy.pop("checkout")
        store.write_json(self.session.meta_path, legacy)
        reopened = sessions.session(self.project, None, legacy["id"])
        self.assertNotIn("checkout", reopened.meta)
        self.assertEqual(execution.current(self.project), self.project)
        self.assertEqual(config.project_settings(), self.project / ".captain/settings.toml")
        self.assertEqual(memory.repo_graph(self.project), self.project / ".captain/graph.json")

    def test_rulebook_and_explicit_session_context_follow_checkout(self):
        (self.project / "AGENTS.md").write_text("## Rules\n- Main rule.\n")
        (self.checkout / "AGENTS.md").write_text("## Rules\n- Linked rule.\n")
        os.chdir(self.project)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            memory.init_repo_memory(self.project, apply=True)
        self.assertIn("Linked rule", output.getvalue())
        self.assertNotIn("Main rule", output.getvalue())
        with patch.dict(os.environ, {"CAPTAIN_SESSION": ""}):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = cli.main(
                    ["--session", self.session.meta["id"], "memory", "show", "--scope", "repo"]
                )
            self.assertEqual(code, 0)
            self.assertIn("Linked rule", output.getvalue())

    def test_settings_cache_and_repo_memory_follow_session_not_cwd(self):
        for root, value in ((self.project, "main"), (self.checkout, "feature")):
            (root / ".captain").mkdir()
            (root / ".captain/settings.toml").write_text(f'[captain]\nmodel = "{value}"\n')
        os.chdir(self.project)
        self.assertEqual(config.text("captain", "model"), "feature")
        memory.add_repo_memory(self.project, "team", "convention", "linked", "test")
        self.assertTrue((self.checkout / ".captain/graph.json").exists())
        self.assertFalse((self.project / ".captain/graph.json").exists())
        with patch.dict(os.environ, {"CAPTAIN_SESSION": ""}):
            self.assertEqual(config.text("captain", "model"), "main")
        self.assertEqual(config.text("captain", "model"), "feature")

    def test_inspect_do_and_quiet_use_checkout(self):
        (self.project / "which").write_text("main")
        (self.checkout / "which").write_text("linked")
        args = SimpleNamespace(
            inspection_command="read", path="which", session=self.session.meta["id"]
        )
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            inspection.run(args, self.project)
        self.assertIn("linked", output.getvalue())
        with patch.object(do, "_quiet", return_value=None) as quiet:
            do.run(
                SimpleNamespace(do_command="quiet"),
                self.session.directory,
                self.project,
                self.session.meta,
            )
        self.assertEqual(quiet.call_args.args[1], self.checkout)
        with (
            patch.object(do, "_act", return_value="") as act,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            do.run(
                SimpleNamespace(do_command="fetch"),
                self.session.directory,
                self.project,
                self.session.meta,
            )
        self.assertEqual(act.call_args.args[0], self.checkout)

    def test_panel_summary_and_diff_read_linked_content(self):
        with patch.object(panel_state, "_git", return_value=("feature", 0, 0, 0, ())) as git:
            panel_state.snapshot(self.session, query_timeout=1, git_recheck=1)
        self.assertEqual(git.call_args.args[0], self.checkout)
        with (
            patch.object(panel_state, "_checked", return_value=(self.checkout, "git")) as checked,
            patch.object(panel_state.panel_changes, "diff"),
        ):
            panel_state.diff(self.session, "which", query_timeout=1, git_recheck=1)
        self.assertEqual(checked.call_args.args[0], self.checkout)

    def test_shared_recruitment_and_isolated_refusal(self):
        crew = SimpleNamespace(session=self.session, record={"checkout": "shared"})
        args = SimpleNamespace(task="task", owns=["which"], allow=["read"], handoff=None)
        with patch.object(agents.protocol, "begin") as begin:
            agents.begin_recruitment(crew, self.project, args)
        self.assertEqual(crew.record["execution_root"], str(self.checkout))
        self.assertEqual(begin.call_args.args[1], self.project)
        crew.record["checkout"] = "worktree"
        with self.assertRaisesRegex(CaptainError, "worktree-nested"):
            agents.begin_recruitment(crew, self.project, args)

    def test_launch_plan_checkout_and_canonical_environment(self):
        args = cli.parser(plan=True).parse_args(
            ["launch-plan", "--agent", "pi", "--model", "provider/model"]
        )
        with (
            patch.object(launch, "session", return_value=self.session),
            patch.object(launch, "executable", return_value="/bin/pi"),
            patch.object(
                launch,
                "prepare_launch",
                return_value=(["pi"], {"CAPTAIN_PROJECT": str(self.project)}),
            ),
        ):
            plan = launch.launch_plan(args, self.project)
        self.assertEqual(plan["cwd"], str(self.checkout))
        self.assertEqual(plan["env"]["CAPTAIN_PROJECT"], str(self.project))

    def test_onboarding_uses_checkout_cwd_and_project_state(self):
        args = SimpleNamespace(agent="pi", session=None, prompt=None)
        with (
            patch.object(onboarding, "start_server"),
            patch.object(
                onboarding.runtime, "herdr", return_value={"root_pane": {"pane_id": "p"}}
            ) as herdr,
            patch.object(onboarding.runtime, "executable", return_value="herdr"),
            patch.object(onboarding.os, "execv"),
        ):
            onboarding.open_workspace(args, self.project)
        create = herdr.call_args_list[0].args
        self.assertEqual(create[create.index("--cwd") + 1], str(self.checkout))
        self.assertTrue((store.storage(self.project) / "onboard.sh").is_file())

    def assigned_crew(self):
        crew = Crew(
            "jack",
            {"name": "Jack", "agent": "jack", "provider": "pi", "incarnation_id": "first"},
            self.session,
        )
        self.session.meta["crew"]["jack"] = crew.record
        store.write_json(self.session.meta_path, self.session.meta)
        (self.checkout / "Makefile").write_text("test:\n\t@echo linked-checkout\n")
        assignment = protocol.begin(
            crew, self.project, "task", ["which"], ["read", "test"], verify="test"
        )
        return crew, assignment

    def test_ownership_approvals_and_done_verification_use_checkout(self):
        crew, assignment = self.assigned_crew()
        self.assertEqual(assignment["execution_root"], str(self.checkout))
        decision = events.permission_decision(
            crew.events,
            {
                "provider": "pi",
                "tool_name": "read",
                "tool_input": {"path": "which"},
                "cwd": str(self.checkout),
            },
        )
        self.assertEqual(decision.code, "granted")
        receipt = protocol.verified(crew, assignment["id"])
        self.assertEqual(receipt["exit"], 0)
        self.assertIn("linked-checkout", Path(receipt["output"]).read_text())

    def test_dismissal_and_exit_cleanup_cannot_hide_dirty_linked_work(self):
        crew, assignment = self.assigned_crew()
        (self.checkout / "which").write_text("unlanded")
        with patch.object(agents, "never_read", return_value=False):
            with self.assertRaisesRegex(CaptainError, "has not landed"):
                agents.dismiss_blocker(crew, assignment, self.project, allow_unreported=True)
        crew.record["pane"] = "crew-pane"
        with (
            patch.object(launch.Crew, "members", return_value=[crew]),
            patch.object(launch.crew_server, "launch_record", return_value={}),
            patch.object(launch.protocol, "unlanded", return_value=["dirty"]) as unlanded,
            contextlib.redirect_stderr(io.StringIO()),
        ):
            launch._close_crew_panes(self.session, self.project)
        self.assertEqual(unlanded.call_args.args[0], self.checkout)
