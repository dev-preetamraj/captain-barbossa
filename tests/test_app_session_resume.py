"""App captains resume only within their saved endpoint and space namespace."""

import contextlib
import copy
from types import SimpleNamespace
from unittest.mock import patch

from captain_barbossa import cli
from captain_barbossa.commands import launch
from captain_barbossa.foundation import sessions, store
from captain_barbossa.foundation.runtime import CaptainError
from tests.home_isolation import GitProjectCase


class AppSessionResumeTests(GitProjectCase):
    def setUp(self):
        super().setUp()
        self.enterContext(contextlib.chdir(self.project))
        self.git("init", "-b", "main")
        self.pane = {
            "workspace_id": "space",
            "tab_id": "tab",
            "pane_id": "pane",
            "terminal_id": "terminal",
            "host": {
                "host": "herdr-app",
                "app_socket": "/app.sock",
                "endpoint": "/core.sock",
                "space": "space",
                "tab": "tab",
                "pane": "pane",
                "terminal_id": "terminal",
                "incarnation": "old",
            },
        }
        self.current = sessions.session(self.project, self.pane, create=True)
        self.args = SimpleNamespace(session=self.current.meta["id"], resume="saved")
        self.row = (str(self.project), "saved", self.args.session, 0, self.current.directory)
        self.enterContext(patch.object(cli, "active_project", return_value=self.project))
        self.enterContext(patch.object(cli, "find_session", return_value=self.row))
        self.enterContext(
            patch.object(cli.hosts, "detect", return_value=SimpleNamespace(name="herdr-app"))
        )
        self.enterContext(patch.object(cli, "current_pane", return_value=self.pane))

    def test_named_resume_and_picker_accept_same_namespace(self):
        for target in ("saved", ""):
            with (
                self.subTest(target=target),
                patch.object(cli, "project_sessions", return_value=[self.row]),
                patch.object(cli, "pick_session", return_value=self.args.session),
                patch.object(cli.sys.stdin, "isatty", return_value=True),
                patch.object(cli.os, "chdir") as chdir,
            ):
                self.args.resume = target
                self.assertEqual(cli.resume_target(self.args), self.project)
                chdir.assert_called_once()

    def test_mismatches_refuse_before_chdir_or_launch(self):
        for key in ("host", "app_socket", "endpoint", "workspace_id"):
            with self.subTest(key=key):
                pane = copy.deepcopy(self.pane)
                if key == "workspace_id":
                    pane[key] = "other"
                else:
                    pane["host"][key] = "other"
                with (
                    patch.object(cli, "current_pane", return_value=pane),
                    patch.object(cli.os, "chdir") as chdir,
                    patch.object(launch, "_launch") as start,
                    patch.object(launch, "_checkout_records") as registry,
                ):
                    with self.assertRaises(CaptainError):
                        cli.resume_target(self.args)
                    with self.assertRaises(CaptainError):
                        launch.launch(self.args, pane, self.project)
                    chdir.assert_not_called()
                    start.assert_not_called()
                    registry.assert_not_called()

    def test_session_flag_accepts_matching_app(self):
        with (
            patch.object(launch, "_checkout_records", return_value=[]),
            patch.object(launch, "_launch") as start,
        ):
            launch.launch(self.args, self.pane, self.project)
        start.assert_called_once()

    def test_publish_refreshes_captain_binding_without_touching_crew(self):
        with sessions.crew_meta(self.current.directory) as meta:
            meta["crew"] = {"jack": {"host": copy.deepcopy(self.pane["host"])}}
        before = sessions.read_session(self.project, self.args.session).meta
        binding = {**self.pane["host"], "terminal_id": "new", "incarnation": "new"}
        launch._publish_launch(self.current, {"host": binding, "terminal_id": "new"})
        after = sessions.read_session(self.project, self.args.session).meta
        self.assertEqual(after["host"], binding)
        self.assertEqual(after["crew"], before["crew"])
        self.assertEqual(store.read_json(self.current.directory / "captain.json")["host"], binding)

    def test_managed_checkout_refused_before_restore_or_cwd_change(self):
        with sessions.crew_meta(self.current.directory) as meta:
            meta["captain_checkout"] = "managed"
        with (
            patch.object(cli.os, "chdir") as chdir,
            patch.object(launch.captain_worktrees, "directory_lease") as lease,
        ):
            with self.assertRaisesRegex(CaptainError, "Managed captain checkouts"):
                cli.resume_target(self.args)
            with self.assertRaisesRegex(CaptainError, "Managed captain checkouts"):
                launch.launch(self.args, self.pane, self.project)
            chdir.assert_not_called()
            lease.assert_not_called()

    def test_pending_managed_checkout_refused_before_validation(self):
        with (
            patch.object(cli, "find_session", side_effect=CaptainError("missing")),
            patch.object(
                cli.captain_worktrees,
                "inventory",
                return_value=([{"creator_session": "saved"}], []),
            ),
            patch.object(cli.captain_worktrees, "validate") as validate,
            patch.object(cli.os, "chdir") as chdir,
        ):
            with self.assertRaisesRegex(CaptainError, "Managed captain checkouts"):
                cli.resume_target(self.args)
            validate.assert_not_called()
            chdir.assert_not_called()
