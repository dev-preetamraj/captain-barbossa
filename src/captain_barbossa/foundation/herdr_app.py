"""Local desktop terminals, through explicit app and Core sockets."""

import json
import os
import shlex
import socket
from pathlib import Path

from .host import Capabilities, TerminalIdentity, TerminalState
from .runtime import CaptainError

MAX_REPLY = 2 * 1024 * 1024


class TerminalAbsent(CaptainError):
    """The saved Core endpoint authoritatively reports a missing terminal."""


def incarnation(record):
    if not isinstance(record, dict) or any(
        type(record.get(key)) is not int or record[key] <= 0 for key in ("pid", "created_ms")
    ):
        raise CaptainError("Herdr app terminal incarnation evidence is missing or invalid.")
    # ponytail: Core hides program start time; eventual PID reuse remains a ceiling.
    return {key: record[key] for key in ("pid", "created_ms")}


def request(endpoint, payload, *, timeout=15):
    """One bounded JSON line, without starting or selecting a server."""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(timeout)
            connection.connect(str(endpoint))
            connection.sendall(json.dumps(payload).encode() + b"\n")
            with connection.makefile("rb") as stream:
                line = stream.readline(MAX_REPLY + 1)
        if len(line) > MAX_REPLY or not line.endswith(b"\n"):
            raise ValueError("oversized or incomplete reply")
        result = json.loads(line)
        if not isinstance(result, dict):
            raise ValueError("reply is not an object")
        if "error" in result and payload.get("jsonrpc") != "2.0":
            raise CaptainError(f"Herdr app/Core: {result['error']}")
        return result
    except (OSError, ValueError) as exc:
        raise CaptainError(f"Cannot read Herdr endpoint {endpoint}: {exc}") from exc


class HerdrApp:
    name = "herdr-app"
    capabilities = Capabilities()

    def __init__(self, app_socket=None):
        self.app_socket = str(
            app_socket
            or Path(os.environ.get("HERDR_APP_HOME", Path.home() / ".config/herdr-app"))
            / "herdr-app.sock"
        )
        if not Path(self.app_socket).is_absolute():
            raise CaptainError("Herdr app needs an absolute app control socket path.")

    @staticmethod
    def candidate(environment):
        return any(environment.get(key) for key in ("HC_TERMINAL_ID", "HC_TERMINAL_SOCKET"))

    def app(self, command=None, **args):
        payload = {"do": command, "args": args} if command else {"ls": True}
        return request(self.app_socket, payload, timeout=50 if command == "tab.new" else 15)

    def core(self, endpoint, method, **params):
        response = request(
            endpoint, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        )
        if (
            response.get("jsonrpc") != "2.0"
            or type(response.get("id")) is not int
            or response["id"] != 1
        ):
            raise CaptainError("Core returned an invalid RPC reply.")
        if "error" in response:
            error = response["error"]
            if (
                method == "terminal.get"
                and "result" not in response
                and isinstance(error, dict)
                and type(error.get("code")) is int
                and error["code"] == -32000
                and isinstance(error.get("data"), dict)
                and error["data"].get("kind") == "not_found"
            ):
                raise TerminalAbsent("Herdr app Core terminal is absent.")
            raise CaptainError(f"Herdr app/Core: {error}")
        if not isinstance(response.get("result"), dict):
            raise CaptainError("Core returned an invalid RPC reply.")
        return response["result"]

    def resolve(self, endpoint, terminal_id):
        if not isinstance(endpoint, str) or not Path(endpoint).is_absolute():
            raise CaptainError("Herdr app needs an explicit absolute Core socket path.")
        if not isinstance(terminal_id, str) or not terminal_id or "/" in terminal_id:
            raise CaptainError("Only local Herdr app terminals are supported.")
        matches = []
        try:
            for space in self.app()["spaces"]:
                for tab in space["tabs"]:
                    for terminal in tab["terminals"]:
                        if terminal["terminal"] == terminal_id:
                            if "machine" not in space or space["machine"] is not None:
                                raise CaptainError("Remote Herdr app spaces are not supported.")
                            matches.append((space["id"], tab["id"], terminal["pane"]))
        except (KeyError, TypeError, AttributeError) as exc:
            raise CaptainError("Herdr app returned an invalid terminal inventory.") from exc
        if len(matches) != 1:
            raise CaptainError("Core terminal must belong to exactly one Herdr app model pane.")
        space, tab, pane = matches[0]
        record = self.core(endpoint, "terminal.get", terminal=terminal_id)
        labels = record.get("labels", {})
        if not isinstance(labels, dict) or not all(
            isinstance(value, str) and value for value in (space, tab, pane)
        ):
            raise CaptainError("Invalid Herdr app terminal placement labels.")
        if record.get("address") != terminal_id or (
            labels.get("herdr.space"),
            labels.get("herdr.tab"),
        ) != (space, tab):
            raise CaptainError("Core endpoint does not match the Herdr app terminal placement.")
        return TerminalIdentity(
            self.name, endpoint, terminal_id, space, tab, pane, incarnation=incarnation(record)
        ), record

    def checked(self, terminal, *, live=False):
        if terminal.host != self.name:
            raise CaptainError("Terminal belongs to another host.")
        incarnation(terminal.incarnation)
        actual, record = self.resolve(terminal.endpoint, terminal.terminal_id)
        if actual.incarnation != terminal.incarnation:
            raise CaptainError("Herdr app terminal incarnation changed; refusing operation.")
        # Placement may move; resolve proved unique local membership and matching Core labels.
        if live and record.get("state") != "live":
            raise CaptainError("Herdr app terminal is not live.")
        if record.get("state") not in ("live", "finished"):
            raise CaptainError("Herdr app terminal liveness is unknown.")
        return actual, record

    def current_terminal(self):
        terminal, record = self.resolve(
            os.environ.get("HC_TERMINAL_SOCKET"), os.environ.get("HC_TERMINAL_ID")
        )
        if record.get("state") != "live":
            raise CaptainError("The current Herdr app terminal is not live.")
        return terminal

    def open_terminal(self, parent, *, argv, cwd, env, name):
        actual, _ = self.checked(parent, live=True)
        command = shlex.join(["env", *[f"{key}={value}" for key, value in env.items()], *argv])
        created = self.app(
            "tab.new",
            space=actual.space,
            folder=str(cwd),
            argv=["/bin/sh", "-c", f"exec {command}"],
            name=name,
            focus=False,
        )
        try:
            terminal, record = self.resolve(parent.endpoint, created.get("terminal"))
            if (terminal.space, terminal.tab) != (actual.space, created.get("tab")):
                raise CaptainError("App created an unexpected placement.")
            # App's run API leaves notify enabled, but without a parent there is no recipient.
            if "parent" not in record or record["parent"] is not None:
                raise CaptainError("App terminal unexpectedly has a parent.")
            return terminal
        except CaptainError as exc:
            raise CaptainError(
                f"Created app terminal {created.get('terminal')} in tab {created.get('tab')}, "
                f"but could not validate it: {exc} Preserved for inspection; do not retry blindly."
            ) from exc

    def read_screen(self, terminal, *, lines=80, ansi=False, visible=False):
        self.checked(terminal)
        # Request only the screen: Core history reads may scroll a native TUI.
        result = self.core(
            terminal.endpoint, "terminal.read", terminal=terminal.terminal_id, lines=0
        )
        text = result.get("text")
        if not isinstance(text, str):
            raise CaptainError("Core returned no screen text.")
        # Core returns plain text. Never invent styling for composer suggestion checks.
        return "".join(text.splitlines(keepends=True)[-lines:]) if lines > 0 else text

    def send_text(self, terminal, text):
        self.checked(terminal, live=True)
        self.core(terminal.endpoint, "terminal.send", terminal=terminal.terminal_id, text=text)

    def send_keys(self, terminal, keys):
        self.checked(terminal, live=True)
        self.core(
            terminal.endpoint,
            "terminal.keys",
            terminal=terminal.terminal_id,
            keys=["esc" if key == "escape" else key for key in keys],
        )

    def terminal_state(self, terminal):
        _, record = self.checked(terminal)
        status = record.get("status")
        provider = status.get("app") if isinstance(status, dict) else None
        status = status.get("state") if isinstance(status, dict) else status
        if not isinstance(provider, str) or not provider:
            provider = None
        elif provider == "claude-code":
            provider = "claude"
        return TerminalState(
            record["state"] == "live",
            status if isinstance(status, str) else None,
            provider,
        )

    def rename_tab(self, terminal, name):
        actual, _ = self.checked(terminal, live=True)
        self.app("tab.rename", id=actual.tab, name=name)

    def focus(self, terminal, *, current_tab=None):
        actual, _ = self.checked(terminal, live=True)
        self.app("pane.focus", pane=actual.pane)

    def terminal_absent(self, terminal):
        """Only a typed response from the saved Core endpoint proves absence."""
        if terminal.host != self.name:
            raise CaptainError("Terminal belongs to another host.")
        incarnation(terminal.incarnation)
        if (
            not isinstance(terminal.endpoint, str)
            or not Path(terminal.endpoint).is_absolute()
            or not isinstance(terminal.terminal_id, str)
            or not terminal.terminal_id
            or "/" in terminal.terminal_id
        ):
            raise CaptainError("Invalid saved local Core terminal identity.")
        try:
            self.core(terminal.endpoint, "terminal.get", terminal=terminal.terminal_id)
        except TerminalAbsent:
            return True
        return False

    def close(self, terminal):
        actual, _ = self.checked(terminal)
        self.app("pane.close", pane=actual.pane)
