"""Local desktop terminals, through explicit app and Core sockets."""

import json
import os
import re
import select
import shlex
import socket
import struct
import time
from pathlib import Path
from urllib.parse import quote

from .host import Capabilities, TerminalIdentity, TerminalState
from .runtime import CaptainError

MAX_REPLY = 2 * 1024 * 1024
OBSERVE_TIMEOUT = 0.15
FRAME = struct.Struct("<IBI")  # Core generation 1: channel, kind, payload bytes.
SGR = re.compile(rb"\x1b\[[\d;:]*m")
# Cursor, keyboard and charset restores are safe only after the last footer text.
PAINT_END = re.compile(rb"(?:\x1b\[(?:\d+;\d+H|>4;\d+m|=\d+;\d+u|\?9001[hl])|\x1b[()*+][0B])*")
OSC = re.compile(rb"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")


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

    def core(self, endpoint: str, method: str, **params: object) -> dict[str, object]:
        response = request(
            endpoint, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        )
        return self._result(response, method, 1)

    @staticmethod
    def _result(response: object, method: str, request_id: int) -> dict[str, object]:
        if (
            not isinstance(response, dict)
            or response.get("jsonrpc") != "2.0"
            or type(response.get("id")) is not int
            or response["id"] != request_id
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

    def resolve(self, endpoint, terminal_id, *, crew_labels=None):
        if not isinstance(endpoint, str) or not Path(endpoint).is_absolute():
            raise CaptainError("Herdr app needs an explicit absolute Core socket path.")
        if not isinstance(terminal_id, str) or not terminal_id or "/" in terminal_id:
            raise CaptainError("Only local Herdr app terminals are supported.")
        matches = []
        local_spaces = []
        try:
            for space in self.app()["spaces"]:
                if "machine" in space and space["machine"] is None:
                    local_spaces.append(space["id"])
                for tab in space["tabs"]:
                    for terminal in tab["terminals"]:
                        if terminal["terminal"] == terminal_id:
                            if "machine" not in space or space["machine"] is not None:
                                raise CaptainError("Remote Herdr app spaces are not supported.")
                            matches.append((space["id"], tab["id"], terminal["pane"]))
        except (KeyError, TypeError, AttributeError) as exc:
            raise CaptainError("Herdr app returned an invalid terminal inventory.") from exc
        if len(matches) != 1 and (matches or crew_labels is None):
            raise CaptainError("Core terminal must belong to exactly one Herdr app model pane.")
        record = self.core(endpoint, "terminal.get", terminal=terminal_id)
        labels = record.get("labels", {})
        if crew_labels is not None:
            required = ("session", "project", "parent", "crew", "space", "incarnation")
            if (
                not isinstance(crew_labels, dict)
                or not isinstance(labels, dict)
                or any(
                    not isinstance(crew_labels.get(f"captain.{key}"), str)
                    or not crew_labels[f"captain.{key}"]
                    for key in required
                )
                or any(labels.get(key) != value for key, value in crew_labels.items())
                or record.get("address") != terminal_id
            ):
                raise CaptainError("Core terminal crew identity labels changed.")
        if not matches:
            space = crew_labels["captain.space"]
            if local_spaces.count(space) != 1 or "herdr.space" in labels or "herdr.tab" in labels:
                raise CaptainError("Invalid pane-less Herdr app terminal placement.")
            return TerminalIdentity(
                self.name,
                endpoint,
                terminal_id,
                space,
                None,
                None,
                incarnation=incarnation(record),
                crew_labels=crew_labels,
            ), record
        space, tab, pane = matches[0]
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
            self.name,
            endpoint,
            terminal_id,
            space,
            tab,
            pane,
            incarnation=incarnation(record),
            crew_labels=crew_labels,
        ), record

    def checked(self, terminal, *, live=False):
        if terminal.host != self.name:
            raise CaptainError("Terminal belongs to another host.")
        incarnation(terminal.incarnation)
        options = {"crew_labels": terminal.crew_labels} if terminal.crew_labels is not None else {}
        actual, record = self.resolve(terminal.endpoint, terminal.terminal_id, **options)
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

    def label_captain(self, terminal, *, session, project, model):
        actual, _ = self.checked(terminal, live=True)
        self.core(
            actual.endpoint,
            "terminal.label",
            terminal=actual.terminal_id,
            labels={
                "captain.session": session,
                "captain.project": str(project),
                "captain.model": model or "",
            },
        )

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
            if env.get("CAPTAIN_CREW"):
                labels = {
                    "captain.parent": actual.terminal_id,
                    "captain.crew": env["CAPTAIN_CREW"],
                }
                if env.get("CAPTAIN_MODEL"):
                    labels["captain.model"] = env["CAPTAIN_MODEL"]
                self.core(
                    terminal.endpoint,
                    "terminal.label",
                    terminal=terminal.terminal_id,
                    labels=labels,
                )
            return terminal
        except CaptainError as exc:
            raise CaptainError(
                f"Created app terminal {created.get('terminal')} in tab {created.get('tab')}, "
                f"but could not validate it: {exc} Preserved for inspection; do not retry blindly."
            ) from exc

    def open_panel_terminal(self, parent, *, argv, cwd, env, name):
        actual, _ = self.checked(parent, live=True)
        labels = {
            "captain.session": env["CAPTAIN_SESSION"],
            "captain.project": env["CAPTAIN_PROJECT"],
            "captain.parent": actual.terminal_id,
            "captain.crew": env["CAPTAIN_CREW"],
            "captain.incarnation": env["CAPTAIN_INCARNATION"],
            "captain.model": env.get("CAPTAIN_MODEL", ""),
            "captain.space": actual.space,
        }
        created = self.core(
            actual.endpoint,
            "terminal.run",
            argv=argv,
            cwd=str(cwd),
            env={**({"PATH": os.environ["PATH"]} if "PATH" in os.environ else {}), **env},
            labels=labels,
            parent=actual.terminal_id,
            no_notify=True,
            outlive_parent=True,
            size={"cols": 120, "rows": 40},
        )
        try:
            terminal, _ = self.resolve(actual.endpoint, created.get("address"), crew_labels=labels)
            if terminal.pane is not None or terminal.incarnation != incarnation(created):
                raise CaptainError("Core created an unexpected terminal identity.")
            return terminal
        except CaptainError as exc:
            raise CaptainError(
                f"Created Core terminal {created.get('address')}, but could not validate it: "
                f"{exc} Preserved for inspection; do not retry blindly."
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

    def styled_row(self, terminal: TerminalIdentity, tail: list[str]) -> str | None:
        """Observe the first row of a just-read screen tail, only if the tail still matches."""
        if not isinstance(terminal.endpoint, str) or len(tail) < 2:
            return None
        deadline = time.monotonic() + OBSERVE_TIMEOUT
        budget = MAX_REPLY
        pending = bytearray()

        def set_timeout() -> None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            connection.settimeout(remaining)

        def receive() -> None:
            nonlocal budget
            set_timeout()
            chunk = connection.recv(min(65536, budget))
            if not chunk:
                raise ValueError("incomplete Core paint")
            pending.extend(chunk)
            budget -= len(chunk)

        def frame(channel: int) -> bytes:
            while len(pending) < FRAME.size:
                receive()
            stream, kind, size = FRAME.unpack_from(pending)
            end = FRAME.size + size
            if stream != channel or kind != 0 or not size or end > len(pending) + budget:
                raise ValueError("invalid Core data frame")
            while len(pending) < end:
                receive()
            payload = bytes(pending[FRAME.size : end])
            del pending[:end]
            return payload

        try:
            with socket.socket(socket.AF_UNIX) as connection:
                set_timeout()
                connection.connect(terminal.endpoint)
                set_timeout()
                connection.sendall(
                    b'{"jsonrpc":"2.0","id":0,"method":"hello","params":{"framed":true}}\n'
                )
                while b"\n" not in pending:
                    receive()
                hello = self._result(json.loads(pending), "hello", 0)
                pending.clear()
                features = hello.get("features")
                if (
                    hello.get("framed") is not True
                    or not isinstance(features, list)
                    or "attach" not in features
                ):
                    return None
                # Core requires viewer dimensions even for observers, who never resize the PTY.
                params = {
                    "terminal": terminal.terminal_id,
                    "cols": 80,
                    "rows": 24,
                    "history": 0,
                    "observe": True,
                }
                attach = {"jsonrpc": "2.0", "id": 1, "method": "terminal.attach", "params": params}
                payload = json.dumps(attach).encode()
                set_timeout()
                connection.sendall(FRAME.pack(0, 0, len(payload)) + payload)
                result = self._result(json.loads(frame(0)), "terminal.attach", 1)
                channel, record = result.get("channel"), result.get("terminal")
                if (
                    type(channel) is not int
                    or channel <= 0
                    or incarnation(record) != terminal.incarnation
                    or record.get("address") != terminal.terminal_id
                ):
                    return None

                # A DATA frame can split even a UTF-8 glyph. The footer below the row
                # distinguishes a complete composer from a prefix or an old transcript line.
                *expected, footer = (line.strip().encode() for line in tail)
                paint = bytearray()
                while time.monotonic() < deadline:
                    paint.extend(frame(channel))
                    if pending:
                        continue
                    # Titles and links are not screen rows, even across DATA frames.
                    screen = OSC.sub(b"", paint)
                    if b"\x1b]" in screen:
                        continue
                    *rows, last = screen.split(b"\r\n")
                    label, esc, modes = SGR.sub(b"", last).partition(b"\x1b")
                    if label.strip(b" ") != footer or not PAINT_END.fullmatch(esc + modes):
                        continue
                    visible = [(row, SGR.sub(b"", row).strip(b" ")) for row in rows]
                    visible = [pair for pair in visible if pair[1]][-len(expected) :]
                    if (
                        [plain for _, plain in visible] == expected
                        and not select.select([connection], [], [], 0)[0]
                        and time.monotonic() < deadline
                    ):
                        return visible[0][0].decode()
        except (OSError, ValueError, RecursionError, CaptainError):
            return None
        return None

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
        if actual.tab is not None:
            self.app("tab.rename", id=actual.tab, name=name)

    def focus(self, terminal, *, current_tab=None):
        actual, _ = self.checked(terminal, live=True)
        if actual.pane is None:
            labels = actual.crew_labels
            payload = {
                "terminal": actual.terminal_id,
                "space": actual.space,
                "session": labels["captain.session"],
                "incarnation": labels["captain.incarnation"],
                **actual.incarnation,
            }
            self.app("space.select", id=actual.space)
            # The mod owns inline state and the return panel, just as for an avatar click.
            self.app("captain-crew.focus/" + quote(json.dumps(payload), safe=""))
        else:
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
        if actual.pane is None:
            self.core(actual.endpoint, "terminal.kill", terminal=actual.terminal_id)
        else:
            self.app("pane.close", pane=actual.pane)
