"""The existing Herdr TUI terminal operations."""

import shlex

from . import runtime
from .host import Capabilities, TerminalIdentity, TerminalState
from .runtime import CaptainError


class HerdrTui:
    name = "herdr-tui"
    capabilities = Capabilities(splits=True, relayout=True, viewer=True)

    def __init__(self, agent_name=None, plain=False):
        self.agent_name = agent_name
        self.plain = plain

    @staticmethod
    def route(terminal):
        return {"endpoint": terminal.endpoint} if terminal.endpoint else {}

    @staticmethod
    def candidate(environment):
        return any(
            environment.get(key) for key in ("HERDR_WORKSPACE_ID", "HERDR_TAB_ID", "HERDR_PANE_ID")
        )

    def identity(self, pane, endpoint=None):
        if not all(pane.get(key) for key in ("workspace_id", "tab_id", "pane_id")):
            raise CaptainError("Could not identify the Herdr TUI terminal.")
        return TerminalIdentity(
            self.name,
            endpoint,
            pane.get("terminal_id", ""),
            pane["workspace_id"],
            pane["tab_id"],
            pane["pane_id"],
        )

    def current_terminal(self):
        return self.identity(runtime.current_pane())

    def checked(self, terminal):
        actual = runtime.herdr(
            "pane", "get", terminal.pane, endpoint=terminal.endpoint, timeout=5
        ).get("pane", {})
        if terminal.host != self.name or (
            actual.get("workspace_id"),
            actual.get("terminal_id"),
        ) != (terminal.space, terminal.terminal_id):
            raise CaptainError("Herdr TUI terminal identity changed; refusing operation.")
        return actual

    def open_terminal(self, parent, *, argv, cwd, env, name):
        environment = [part for key, value in env.items() for part in ("--env", f"{key}={value}")]
        result = runtime.herdr(
            "tab",
            "create",
            "--workspace",
            parent.space,
            "--cwd",
            str(cwd),
            "--label",
            name,
            "--no-focus",
            *environment,
            **self.route(parent),
        )
        pane = result.get("root_pane", {})
        if not pane.get("pane_id"):
            raise CaptainError(
                "Herdr created a layout but returned no pane ID. "
                "Inspect the workspace before retrying."
            )
        terminal = TerminalIdentity(
            self.name,
            parent.endpoint,
            pane.get("terminal_id"),
            parent.space,
            result.get("tab_id") or pane.get("tab_id"),
            pane["pane_id"],
        )
        if argv:
            runtime.herdr(
                "pane",
                "run",
                terminal.pane,
                shlex.join(argv),
                endpoint=parent.endpoint,
                expect_output=False,
            )
        return terminal

    def split_terminal(self, parent, *, pane, direction, cwd, env):
        environment = [part for key, value in env.items() for part in ("--env", f"{key}={value}")]
        result = runtime.herdr(
            "pane",
            "split",
            "--pane",
            pane,
            "--direction",
            direction,
            "--cwd",
            str(cwd),
            "--no-focus",
            *environment,
            **self.route(parent),
        ).get("pane", {})
        return TerminalIdentity(
            self.name,
            parent.endpoint,
            result.get("terminal_id"),
            parent.space,
            result.get("tab_id") or parent.tab,
            result.get("pane_id"),
        )

    def read_screen(self, terminal, *, lines=80, ansi=False, visible=False):
        options = ["--lines", str(lines)]
        if ansi:
            options.extend(["--format", "ansi"])
        if visible:
            options[0:0] = ["--source", "visible"]
        return runtime.herdr(
            "agent",
            "read",
            self.agent_name or terminal.pane,
            *options,
            raw=True,
            timeout=10,
            **self.route(terminal),
        )

    def send_text(self, terminal, text):
        runtime.herdr(
            "agent", "prompt", self.agent_name or terminal.pane, text, **self.route(terminal)
        )

    def send_keys(self, terminal, keys):
        runtime.herdr(
            "agent", "send-keys", self.agent_name or terminal.pane, *keys, **self.route(terminal)
        )

    def terminal_state(self, terminal):
        if self.agent_name:
            agent = runtime.herdr(
                "agent", "get", self.agent_name, timeout=5, **self.route(terminal)
            ).get("agent", {})
            return TerminalState(True, agent.get("agent_status"), agent.get("agent"))
        pane = self.checked(terminal)
        return TerminalState(True, pane.get("agent_status"), pane.get("agent"))

    def rename_tab(self, terminal, name):
        runtime.herdr("tab", "rename", terminal.tab, name, **self.route(terminal))

    def focus(self, terminal, *, current_tab=None):
        target = self.agent_name or terminal.pane
        agent = (
            {}
            if self.plain
            else runtime.herdr("agent", "get", target, **self.route(terminal)).get("agent", {})
        )
        tab = agent.get("tab_id") or terminal.tab
        if tab and tab != current_tab:
            runtime.herdr("tab", "focus", tab, **self.route(terminal))
        if not self.plain:
            runtime.herdr("agent", "focus", target, **self.route(terminal))

    def close(self, terminal):
        # Managed retirement verifies writer and terminal identity before reaching here.
        runtime.herdr("pane", "close", terminal.pane, **self.route(terminal))
