"""The terminal operations Captain needs, independent of presentation."""

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True)
class TerminalIdentity:
    host: str
    endpoint: str | dict | None
    terminal_id: str
    space: str
    tab: str | None
    pane: str | None
    incarnation: dict | None = None
    crew_labels: dict | None = None


@dataclass(frozen=True)
class Capabilities:
    splits: bool = False
    relayout: bool = False
    viewer: bool = False


@dataclass(frozen=True)
class TerminalState:
    live: bool
    status: str | None = None
    provider: str | None = None


class Host(Protocol):
    name: str
    capabilities: Capabilities

    def current_terminal(self) -> TerminalIdentity: ...

    def open_terminal(
        self,
        parent: TerminalIdentity,
        *,
        argv: list[str],
        cwd: Path,
        env: dict[str, str],
        name: str,
    ) -> TerminalIdentity: ...

    def split_terminal(
        self,
        parent: TerminalIdentity,
        *,
        pane: str,
        direction: str,
        cwd: Path,
        env: dict[str, str],
    ) -> TerminalIdentity: ...

    def read_screen(
        self,
        terminal: TerminalIdentity,
        *,
        lines: int = 80,
        ansi: bool = False,
        visible: bool = False,
    ) -> str: ...

    def send_text(self, terminal: TerminalIdentity, text: str) -> None: ...

    def send_keys(self, terminal: TerminalIdentity, keys: tuple[str, ...]) -> None: ...

    def terminal_state(self, terminal: TerminalIdentity) -> TerminalState: ...

    def rename_tab(self, terminal: TerminalIdentity, name: str) -> None: ...

    def focus(self, terminal: TerminalIdentity, *, current_tab: str | None = None) -> None: ...

    def close(self, terminal: TerminalIdentity) -> None: ...
