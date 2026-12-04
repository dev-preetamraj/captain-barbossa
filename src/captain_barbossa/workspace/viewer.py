"""In-panel native attach and wrapped, read-only background reports."""

import curses
import re
import unicodedata

from ..coordination.crew import Crew
from ..foundation import runtime
from ..foundation.runtime import CaptainError
from ..foundation.sessions import Session
from ..foundation.store import read_json, write_json
from . import panel_binding


def open(session, name, screen=None):
    """Temporarily hand this pane to Herdr; the crew's own pane stays parked."""
    session = Session(session.directory, read_json(session.meta_path))
    crew = Crew.resolve(session, name)
    if crew.is_dismissed:
        if screen is not None:
            # A row or queued focus request can go stale before the viewer opens.
            return
        raise CaptainError(f"{crew.display_name} has been dismissed.")
    if screen is None:
        record = read_json(session.directory / "captain.json")
        pane = record.get("panel")
        if not pane or not record.get("panel_terminal_id"):
            raise CaptainError(
                "This session has no side panel; open the crew from its native pane."
            )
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
            show_report(screen, session, name)
        return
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
            screen.timeout(1000)
            screen.refresh()


def requested(session):
    path = session.directory / "panel-open.json"
    try:
        request = read_json(path)
        path.unlink()
        current = Session(session.directory, read_json(session.meta_path))
        crew = Crew.resolve(current, request["name"])
        if not crew.is_dismissed and crew.record.get("incarnation_id") == request["incarnation"]:
            return crew.display_name
    except (OSError, ValueError, KeyError, TypeError, CaptainError):
        return None


def report(session, name):
    """Read only the active incarnation's assignment; no mail receipts or mutations."""
    try:
        crew = Crew.resolve(session, name)
        state = read_json(session.directory / "protocol.json")
        assignment = state.get("assignments", {}).get(state.get("active", {}).get(crew.crew_id), {})
        if assignment.get("incarnation_id") != crew.record.get("incarnation_id"):
            return "No report for this incarnation yet."
        return str(
            assignment.get("report") or assignment.get("outcome") or "Still running; no report yet."
        )
    except (CaptainError, OSError, ValueError, KeyError, TypeError):
        return "Report unavailable."


def _cell(char):
    if unicodedata.category(char) in {"Mn", "Me"}:
        return 0
    return 2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1


def _wrap_report(text, width):
    for line in text.splitlines():
        line = "".join(char if char.isprintable() else " " for char in line)
        row, used = [], 0
        for gap, word in re.findall(r"( *)([^ ]+)", line.rstrip(" ")):
            if width == 1:
                word = "".join("�" if _cell(char) == 2 else char for char in word)
            widths = [_cell(char) for char in word]
            size = sum(widths)
            if used and used + len(gap) + size > width:
                yield "".join(row)
                row, used, gap = [], 0, ""
            if gap and len(gap) + min(size, width) <= width:
                row.append(gap)
                used += len(gap)
            for char, cells in zip(word, widths, strict=True):
                if used + cells > width:
                    yield "".join(row)
                    row, used = [], 0
                if cells or row:
                    row.append(char)
                    used += cells
        yield "".join(row)


def show_report(screen, session, name):
    """A scrollable read-only report, refreshed while the background crew runs."""
    screen.timeout(1000)
    offset, detach_prefix = 0, False
    while True:
        height, width = screen.getmaxyx()
        margin = min(2, max(0, (width - 1) // 2))
        content_width = max(1, width - 2 * margin)
        lines = list(_wrap_report(report(session, name), content_width))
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
