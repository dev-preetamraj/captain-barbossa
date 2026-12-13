"""Presentation implementations belong to the workspace, not terminal transports."""

import contextlib
import sys
from collections.abc import Callable
from dataclasses import dataclass

from ..foundation import config, runtime
from ..foundation.runtime import HERDR_ERRORS, CaptainError
from . import app_panel, dashboard
from .dashboard import start_dashboard


def start_panel(pane, project, overrides):
    environment = dict(overrides, CAPTAIN_PANEL_PYTHON=sys.executable)
    split = [
        "--pane",
        pane["pane_id"],
        "--direction",
        "right",
        "--ratio",
        str(config.number("panel", "ratio", below=1)),
        "--cwd",
        str(project),
        "--no-focus",
    ]
    for name, value in environment.items():
        split.extend(["--env", f"{name}={value}"])
    panel = runtime.herdr("pane", "split", *split).get("pane", {})
    pane_id = panel.get("pane_id")
    if not isinstance(pane_id, str) or not pane_id:
        raise CaptainError("Herdr split a pane for the side panel but returned no pane ID.")
    try:
        terminal = panel.get("terminal_id") or runtime.created_terminal_id(
            pane_id, pane["workspace_id"], pane["tab_id"]
        )
        if not isinstance(terminal, str) or not terminal:
            raise CaptainError("Herdr gave the side panel no terminal identity.")
        runtime.herdr("pane", "rename", pane_id, "Side panel")
        runtime.herdr(
            "pane",
            "run",
            pane_id,
            '"$CAPTAIN_PANEL_PYTHON" -I -m captain_barbossa panel',
            expect_output=False,
        )
    except HERDR_ERRORS:
        with contextlib.suppress(*HERDR_ERRORS):
            runtime.herdr("pane", "close", pane_id)
        raise
    return {"panel": pane_id, "panel_terminal_id": terminal}


def run_dashboard(args, pane, project):
    return dashboard.run_dashboard(args, pane, project)


@dataclass(frozen=True)
class Presentation:
    panel: Callable | None = None
    dashboard: Callable | None = None
    dashboard_runner: Callable | None = None
    owned_crew_server: bool = False


IMPLEMENTATIONS = {
    "herdr-tui": Presentation(
        panel=start_panel,
        dashboard=start_dashboard,
        dashboard_runner=run_dashboard,
        owned_crew_server=True,
    ),
    "herdr-app": Presentation(
        panel=app_panel.start_panel,
        dashboard=dashboard.start_app_dashboard,
        dashboard_runner=run_dashboard,
    ),
}


def for_host(name):
    return IMPLEMENTATIONS.get(name, Presentation())
