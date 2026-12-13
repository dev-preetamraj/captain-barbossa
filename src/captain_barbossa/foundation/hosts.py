"""Host selection; saved bindings never follow the caller's keyboard focus."""

import os
from dataclasses import asdict

from .herdr_app import HerdrApp
from .herdr_tui import HerdrTui
from .host import Host, TerminalIdentity
from .runtime import CaptainError

REGISTRY: dict[str, type[Host]] = {host.name: host for host in (HerdrTui, HerdrApp)}


def detect(environment=None):
    environment = os.environ if environment is None else environment
    candidates = [host for host in REGISTRY.values() if host.candidate(environment)]
    if len(candidates) > 1:
        raise CaptainError(
            "Conflicting Herdr TUI and Core terminal identities; refusing detection."
        )
    return candidates[0]() if candidates else None


def for_name(name, *, app_socket=None):
    try:
        implementation = REGISTRY[name]
    except KeyError as exc:
        raise CaptainError(f"Unsupported terminal host: {name}") from exc
    return implementation(app_socket=app_socket) if app_socket else implementation()


def current_pane():
    host = detect()
    if host is None:
        raise CaptainError("Run captain inside a Herdr workspace.")
    terminal = host.current_terminal()
    pane = {
        "workspace_id": terminal.space,
        "tab_id": terminal.tab,
        "pane_id": terminal.pane,
        "terminal_id": terminal.terminal_id,
    }
    if host.name != "herdr-tui":
        pane["host"] = binding(host, terminal)
    return pane


def binding(host, terminal):
    result = asdict(terminal)
    if terminal.crew_labels is None:
        result.pop("crew_labels")
    if hasattr(host, "app_socket"):
        result["app_socket"] = host.app_socket
    return result


def restore(record):
    saved = record.get("host")
    if saved is not None and not isinstance(saved, dict):
        raise CaptainError("Invalid saved terminal host binding.")
    if saved is None:
        return HerdrTui(
            agent_name=record.get("agent"), plain=record.get("execution") == "protocol"
        ), TerminalIdentity(
            "herdr-tui",
            record.get("herdr"),
            record.get("terminal_id", ""),
            record.get("workspace", ""),
            record.get("tab", ""),
            record.get("pane", ""),
        )
    try:
        host = for_name(saved["host"], app_socket=saved.get("app_socket"))
        if hasattr(host, "app_socket") and host.app_socket != saved.get("app_socket"):
            raise CaptainError("Saved host binding has no app endpoint; refusing default fallback.")
        terminal = TerminalIdentity(
            **{
                key: saved[key]
                for key in ("host", "endpoint", "terminal_id", "space", "tab", "pane")
            },
            incarnation=saved.get("incarnation"),
            crew_labels=saved.get("crew_labels"),
        )
    except (KeyError, TypeError) as exc:
        raise CaptainError("Invalid saved terminal host binding.") from exc
    return host, terminal
