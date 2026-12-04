"""In-panel native attach and wrapped, read-only background reports."""

import curses
import os

from ..coordination.crew import Crew
from ..foundation import config, runtime
from ..foundation.runtime import CaptainError
from ..foundation.sessions import Session
from ..foundation.store import read_json, write_json
from . import panel_binding
from .text import wrap_report

STATE_LIMIT = 1024 * 1024
CAPTAIN_LIMIT = 65536
REQUEST_LIMIT = 4096


def _timeout(screen, interval):
    screen.timeout(max(1, round(interval * 1000)))


def _read_record(path, limit, *fields):
    """A bounded JSON object whose named fields are non-empty strings; else CaptainError."""
    record = read_json(path, max_bytes=limit)
    if not isinstance(record, dict) or not all(
        isinstance(record.get(field), str) and record[field] for field in fields
    ):
        raise CaptainError(f"Invalid record at {path}.")
    return record


def _current(session):
    meta = read_json(session.meta_path, max_bytes=STATE_LIMIT)
    crew = meta.get("crew") if isinstance(meta, dict) else None
    if not isinstance(crew, dict) or not all(
        isinstance(record, dict) and isinstance(record.get("agent"), str)
        for record in crew.values()
    ):
        raise CaptainError(f"Invalid record at {session.meta_path}.")
    return Session(session.directory, meta)


def open(session, name, screen=None, interval=None):
    """Temporarily hand this pane to Herdr; the crew's own pane stays parked."""
    session = _current(session)
    crew = Crew.resolve(session, name)
    if crew.is_dismissed:
        if screen is not None:
            # A row or queued focus request can go stale before the viewer opens.
            return
        raise CaptainError(f"{crew.display_name} has been dismissed.")
    if screen is None:
        try:
            record = _read_record(
                session.directory / "captain.json", CAPTAIN_LIMIT, "panel", "panel_terminal_id"
            )
        except CaptainError as exc:
            raise CaptainError(
                "This session has no side panel; open the crew from its native pane."
            ) from exc
        pane = record["panel"]
        actual = runtime.herdr("pane", "get", pane).get("pane", {})
        if actual.get("terminal_id") != record["panel_terminal_id"]:
            raise CaptainError("Panel terminal identity changed; refusing to open.")
        write_json(
            session.directory / "panel-open.json",
            {"name": crew.display_name, "incarnation": crew.record.get("incarnation_id")},
        )
        runtime.herdr("tab", "focus", actual["tab_id"])
        return
    if crew.is_background:
        with panel_binding.attached():
            show_report(screen, session, name, interval)
        return
    interval = config.number("panel", "interval") if interval is None else interval
    if not panel_binding.installed():
        raise CaptainError(
            f"Add this binding to {panel_binding.config_path()}, then reload Herdr config:"
            f"\n{panel_binding.stanza()}"
        )
    target = crew.record.get("pane")
    if not target:
        raise CaptainError(f"{crew.display_name} has no native pane to view.")
    actual = crew.pane.herdr("pane", "get", target).get("pane", {})
    terminal = crew.record.get("terminal_id")
    if not terminal or actual.get("terminal_id") != terminal:
        raise CaptainError("Crew terminal identity changed; refusing to attach.")
    with panel_binding.attached():
        curses.def_prog_mode()
        curses.endwin()
        try:
            runtime.herdr(
                "agent", "attach", target, endpoint=crew.record.get("herdr"), interactive=True
            )
        finally:
            curses.reset_prog_mode()
            screen.clearok(True)
            _timeout(screen, interval)
            screen.refresh()


def requested(session):
    """Consume the pending focus request; one written after the claim waits for the next poll."""
    path = session.directory / "panel-open.json"
    claim = path.with_name("panel-open.claim")
    try:
        os.replace(path, claim)
    except OSError:
        return None
    try:
        request = _read_record(claim, REQUEST_LIMIT, "name", "incarnation")
        crew = Crew.resolve(_current(session), request["name"])
        if not crew.is_dismissed and crew.record.get("incarnation_id") == request["incarnation"]:
            return crew.display_name
    except (OSError, ValueError, KeyError, TypeError, CaptainError):
        return None
    finally:
        claim.unlink(missing_ok=True)


def report(session, name):
    """Read only the active incarnation's assignment; no mail receipts or mutations."""
    try:
        crew = Crew.resolve(session, name)
        state = read_json(session.directory / "protocol.json", max_bytes=STATE_LIMIT)
        assignments, active = state.get("assignments", {}), state.get("active", {})
        assignment = assignments.get(active.get(crew.crew_id), {})
        if not isinstance(assignment, dict):
            raise CaptainError("Invalid protocol state.")
        if assignment.get("incarnation_id") != crew.record.get("incarnation_id"):
            return "No report for this incarnation yet."
        return str(
            assignment.get("report") or assignment.get("outcome") or "Still running; no report yet."
        )
    except (CaptainError, OSError, ValueError, KeyError, TypeError, AttributeError):
        return "Report unavailable."


def show_report(screen, session, name, interval=None):
    """A scrollable read-only report, refreshed while the background crew runs."""
    interval = config.number("panel", "interval") if interval is None else interval
    _timeout(screen, interval)
    offset, detach_prefix = 0, False
    while True:
        height, width = screen.getmaxyx()
        margin = min(2, max(0, (width - 1) // 2))
        content_width = max(1, width - 2 * margin)
        lines = list(wrap_report(report(session, name), content_width))
        visible = max(0, height - 1)
        offset = min(offset, max(0, len(lines) - max(1, visible)))
        screen.erase()
        for row, text in enumerate(lines[offset : offset + visible]):
            try:
                screen.addstr(row, margin, text)
            except curses.error:
                pass
        try:
            screen.addnstr(
                height - 1,
                margin,
                "Read-only · ↑↓ scroll · x/Esc exit",
                min(content_width, max(0, width - margin - 1)),
            )
        except curses.error:
            pass
        screen.refresh()
        key = screen.getch()
        if key == 2:
            detach_prefix = True
            continue
        if detach_prefix and key == ord("q"):
            return
        if key != -1:
            detach_prefix = False
        if key in (27, ord("x"), ord("q")):
            return
        if key in (curses.KEY_DOWN, ord("j")):
            offset += 1
        elif key in (curses.KEY_UP, ord("k")):
            offset = max(0, offset - 1)
