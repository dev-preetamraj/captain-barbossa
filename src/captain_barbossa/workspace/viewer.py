"""In-panel native attach and wrapped, read-only background reports."""

import curses
import os
import stat

from ..coordination import background_state
from ..coordination.crew import Crew
from ..foundation import config, runtime
from ..foundation.runtime import CaptainError
from ..foundation.sessions import Session
from ..foundation.store import read_json, write_json
from . import panel_binding, panel_input
from .text import wrap_report

STATE_LIMIT = 1024 * 1024
CAPTAIN_LIMIT = 65536
REQUEST_LIMIT = 4096
REPORT_LIMIT = 512 * 1024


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


def open(session, name, screen=None, interval=None, *, mouse=None):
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
            show_report(screen, session, name, interval, mouse=mouse)
        return
    interval = config.number("panel", "interval") if interval is None else interval
    if not panel_binding.installed():
        raise CaptainError(
            "Reopen the panel to confirm or re-confirm the return binding, or apply this "
            f"binding in {panel_binding.config_path()} and reload Herdr config:\n{panel_binding.stanza()}"
        )
    target = crew.record.get("pane")
    if not target:
        raise CaptainError(f"{crew.display_name} has no native pane to view.")
    actual = crew.pane.herdr("pane", "get", target).get("pane", {})
    terminal = crew.record.get("terminal_id")
    if not terminal or actual.get("terminal_id") != terminal:
        raise CaptainError("Crew terminal identity changed; refusing to attach.")
    mouse = mouse or panel_input.Mouse()
    with mouse.suspended(), panel_binding.attached():
        curses.def_prog_mode()
        curses.endwin()
        try:
            runtime.herdr(
                "agent", "attach", target, endpoint=crew.record.get("herdr"), interactive=True
            )
        finally:
            curses.reset_prog_mode()
            screen.clearok(True)
            panel_input._timeout(screen, interval)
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


def _retained(crew):
    """The full report kept beside the background run, bounded; None when absent or unreadable."""
    path = background_state.paths(background_state.stem(crew))["report"]
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as file:
            if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                return None
            data = file.read(REPORT_LIMIT + 1)
    except (OSError, KeyError):
        return None
    cut = len(data) > REPORT_LIMIT
    data = data[:REPORT_LIMIT]
    text = data.decode("utf-8", "replace")
    return f"{text}\n(report truncated at {REPORT_LIMIT // 1024} KiB)" if cut else text


def report(session, name):
    """The retained full report, else the assignment's summary; no receipts or mutations."""
    try:
        crew = Crew.resolve(session, name)
        full = _retained(crew)
        if full is not None:
            return full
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


def _find(lines, term, start, step):
    """Index of the next line containing `term` (case-insensitive), wrapping; else None."""
    term = term.lower()
    for i in range(1, len(lines) + 1):
        index = (start + step * i) % len(lines)
        if term in lines[index].lower():
            return index
    return None


def _prompt(screen, mouse, millis, margin, width):
    """Read a search term in the footer row; None when cancelled."""
    height = screen.getmaxyx()[0]
    term = ""
    while True:
        try:
            screen.move(height - 1, 0)
            screen.clrtoeol()
            screen.addnstr(height - 1, margin, "/" + term, max(0, width - margin - 1))
        except curses.error:
            pass
        screen.refresh()
        key = mouse.read(screen, millis)[0]
        if key == 27:
            return None
        if key in (10, 13, curses.KEY_ENTER):
            return term
        if key in (8, 127, curses.KEY_BACKSPACE):
            term = term[:-1]
        elif 32 <= key < 127:
            term += chr(key)


def show_report(screen, session, name, interval=None, *, mouse=None):
    """A scrollable, searchable read-only report, refreshed while the background crew runs."""
    mouse = mouse or panel_input.Mouse()
    interval = config.number("panel", "interval") if interval is None else interval
    millis = panel_input._timeout(screen, interval)
    offset, term, note, match = 0, "", "", None
    while True:
        height, width = screen.getmaxyx()
        margin = min(2, max(0, (width - 1) // 2))
        content_width = max(1, width - 2 * margin)
        lines = list(wrap_report(report(session, name), content_width))
        visible = max(0, height - 1)
        last = max(0, len(lines) - max(1, visible))
        offset = min(offset, last)
        screen.erase()
        for row, text in enumerate(lines[offset : offset + visible]):
            try:
                screen.addstr(row, margin, text)
            except curses.error:
                pass
        end = min(len(lines), offset + visible)
        where = f"{offset + 1}-{end}/{len(lines)}" if lines else "empty"
        footer = note or f"Read-only · {where} · ↑↓ PgUp/PgDn g/G / n/N search · x/Esc exit"
        try:
            screen.addnstr(
                height - 1,
                margin,
                footer,
                min(content_width, max(0, width - margin - 1)),
            )
        except curses.error:
            pass
        screen.refresh()
        key, _, _ = mouse.read(screen, millis)
        if key != -1:
            note = ""
        page = max(1, visible - 1)
        if key in (27, ord("x"), ord("q")):
            return
        if key in (curses.KEY_DOWN, ord("j")):
            offset += 1
        elif key in (curses.KEY_UP, ord("k")):
            offset = max(0, offset - 1)
        elif key in (curses.KEY_NPAGE, ord(" ")):
            offset += page
        elif key in (curses.KEY_PPAGE, ord("b")):
            offset = max(0, offset - page)
        elif key in (ord("g"), curses.KEY_HOME):
            offset = 0
        elif key in (ord("G"), curses.KEY_END):
            offset = last
        if key in (ord("n"), ord("N"), ord("/")):
            # Searching resumes after the last match; scrolling elsewhere restarts at the top line.
            start = offset - 1 if match is None else match
            if key == ord("/"):
                entered = _prompt(screen, mouse, millis, margin, width)
                if entered:
                    term, start, key = entered, offset - 1, ord("n")
            if term and key != ord("/"):
                hit = _find(lines, term, start, -1 if key == ord("N") else 1)
                if hit is None:
                    note = f"No match: {term}"
                else:
                    match, offset = hit, min(hit, last)
        elif key != -1:
            match = None
