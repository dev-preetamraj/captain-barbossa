import contextlib
import io
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from captain_barbossa.commands import launch
from captain_barbossa.foundation.runtime import CaptainError
from tests.home_isolation import SessionCase


class LaunchSurvivesUnreadableMemoryTests(SessionCase):
    def setUp(self):
        super().setUp()
        self.args = SimpleNamespace(
            agent="pi",
            session=None,
            prompt=None,
            no_dashboard=True,
            no_plugins=True,
        )
        real_lookup = launch.config.lookup
        real_text = launch.config.text
        self.enterContext(patch.object(launch.sys.stdin, "isatty", return_value=True))
        self.enterContext(patch.object(launch, "check_for_update"))
        self.enterContext(patch.object(launch, "executable", return_value="/bin/pi"))
        self.enterContext(patch.object(launch.runtime, "herdr", return_value={}))
        self.enterContext(patch.object(launch, "close_panes_on_exit"))
        self.enterContext(
            patch.object(
                launch.config,
                "lookup",
                side_effect=lambda section, key, **kwargs: (
                    False
                    if (section, key) == ("panel", "enabled")
                    else real_lookup(section, key, **kwargs)
                ),
            )
        )
        self.enterContext(
            patch.object(
                launch.config,
                "text",
                side_effect=lambda section, key: (
                    None if (section, key) == ("captain", "model") else real_text(section, key)
                ),
            )
        )
        self.execvpe = self.enterContext(patch.object(os, "execvpe"))

    def test_launch_warns_and_continues_when_add_memory_fails(self):
        for exc in (
            CaptainError("corrupt graph"),
            OSError("permission denied"),
        ):
            with self.subTest(exc=type(exc).__name__):
                self.execvpe.reset_mock()
                stderr = io.StringIO()
                with (
                    patch.object(launch, "add_memory", side_effect=exc) as mocked,
                    contextlib.redirect_stderr(stderr),
                ):
                    launch.launch(self.args, self.pane, self.project)
                graph_path = mocked.call_args.args[0]
                self.assertIsInstance(graph_path, Path)
                self.assertIn(
                    f"captain: skipped memory {graph_path}: {exc}",
                    stderr.getvalue(),
                )
                self.execvpe.assert_called_once()
