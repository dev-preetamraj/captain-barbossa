"""The captain's side panel: fixed-cell rows and a curses view of the session."""

import curses
import time
import unicodedata
from dataclasses import dataclass

from ..foundation import config
from ..foundation.runtime import HERDR_ERRORS, CaptainError
from .text import cell, money, tokens, wrap_report

_STYLES = {
    "grant": ("! grant", "red"),
    "asked": ("? asked", "amber"),
    "working": ("working", "green"),
    "idle": ("idle", "tertiary"),
    "done": ("done", "tertiary"),
    "running": ("running", "secondary"),
}
# xterm-256 palette and basic terminal fallback.
_PALETTE = {
    "primary": (-1, -1),
    "secondary": (248, -1),
    "tertiary": (244, -1),
    "rule": (235, -1),
    "green": (115, curses.COLOR_GREEN),
    "red": (210, curses.COLOR_RED),
    "amber": (222, curses.COLOR_YELLOW),
    "selection": (236, curses.COLOR_BLUE),
}
_TEXT_TONES = tuple(tone for tone in _PALETTE if tone != "selection")


@dataclass(frozen=True)
class Span:
    text: str
    tone: str = "primary"


@dataclass(frozen=True)
class Row:
    spans: tuple[Span, ...]
    name: str | None = None
    selected: bool = False

    @property
    def text(self) -> str:
        return "".join(span.text for span in self.spans)


def _width(text):
    return sum(map(cell, text))


def _clip(text, width):
    if width <= 0:
        return ""
    # Session/Git strings are data, not terminal controls or extra rows.
    text = "".join(char if char.isprintable() else " " for char in text)
    text = unicodedata.normalize("NFC", text)
    start = next((i for i, char in enumerate(text) if cell(char)), len(text))
    text = text[start:]
    if _width(text) <= width:
        return text
    used = 0
    for index, char in enumerate(text):
        used += cell(char)
        if used >= width:
            return text[:index] + "…"


def _line(cols, left=(), right=Span("", "tertiary"), *, name=None, selected=False, gap=1):
    pad = " " * min(2, cols // 2)
    width = cols - 2 * len(pad)
    right_text = _clip(right.text, width)
    remaining = width - _width(right_text)
    gap = min(gap, remaining) if left and right_text else 0
    remaining -= gap
    spans = [Span(pad)]
    for span in left:
        if remaining == 0:
            break
        text = _clip(span.text, remaining)
        spans.append(Span(text, span.tone))
        remaining -= _width(text)
    spans.extend((Span(" " * (remaining + gap)), Span(right_text, right.tone), Span(pad)))
    return Row(tuple(spans), name, selected)


def _age(seconds):
    if seconds is None:
        return ""
    value = int(max(0, seconds))
    for suffix, unit in (("s", 60), ("m", 60), ("h", 24)):
        if value < unit:
            return f"{value}{suffix}"
        value //= unit
    if value < 100:
        return f"{value}d"
    if value < 365:
        return f"{value // 7}w"
    return f"{min(value // 365, 99)}y"


def _entry(cols, entry, selected):
    status, tone = _STYLES[entry.state]
    marker = "› " if selected else "  "
    return (
        _line(
            cols,
            (Span(marker + entry.name),),
            Span(status, tone),
            name=entry.name,
            selected=selected,
        ),
        _line(
            cols,
            (Span("  " + entry.text, "secondary"),),
            Span(_age(entry.age_s), "tertiary"),
            name=entry.name,
            selected=selected,
            gap=2,
        ),
    )


def _detail(cols, entry):
    model = f"{entry.provider or '-'} / {entry.model or '-'}"
    cost = money(entry.cost_usd) if entry.cost_usd is not None else ""
    return (
        _line(cols, (Span(model, "secondary"),)),
        _line(cols, (Span(entry.name, "secondary"),), Span(cost, "secondary")),
    )


def render(snapshot, cols: int, selected: str | None) -> list[Row]:
    """Render fixed-width rows. Selection defaults to the first crew member."""
    cols = max(0, cols)
    width = max(0, cols - 4)
    entries = (*snapshot.crew, *snapshot.background)
    active = next((entry for entry in entries if entry.name == selected), None)
    if active is None and entries:
        active = entries[0]
    blank = _line(cols)
    rule = _line(cols, (Span("─" * width, "rule"),))
    branch = _clip(snapshot.branch or "-", width // 2)
    project = _clip(snapshot.project, width - _width(branch) - bool(branch))
    diff = (
        (Span(f"+{snapshot.added}", "green"), Span(" "), Span(f"−{snapshot.removed}", "red"))
        if snapshot.added is not None and snapshot.removed is not None
        else (Span("-", "tertiary"),)
    )
    rows = [
        blank,
        _line(cols, (Span(project),), Span(branch, "secondary")),
        _line(cols, diff, Span(_age(snapshot.age_s), "tertiary")),
        blank,
        _line(cols, (Span("Crew", "secondary"),), Span(str(len(snapshot.crew)), "tertiary")),
    ]
    for entry in snapshot.crew:
        rows.extend(_entry(cols, entry, entry is active))
    if not snapshot.crew:
        for text in ("No crew yet.", "Recruit from captain pane."):
            rows.append(_line(cols, (Span(text, "tertiary"),)))
    if snapshot.background:
        count = Span(str(len(snapshot.background)), "tertiary")
        rows.extend((blank, _line(cols, (Span("Background", "secondary"),), count)))
        for entry in snapshot.background:
            rows.extend(_entry(cols, entry, entry is active))
    rows.extend((blank, rule))
    if active is not None:
        rows.extend((*_detail(cols, active), blank))
    total = f"{money(snapshot.cost_usd)} · {tokens(snapshot.tokens)} tok"
    rows.append(_line(cols, (Span("Session", "tertiary"),), Span(total, "secondary")))
    if active is not None:
        rows.append(_line(cols, (Span("↑↓ select · ↵ open", "tertiary"),)))
    rows.append(blank)
    return rows


def _colors():
    if not curses.has_colors():
        return {}
    try:
        curses.use_default_colors()
    except curses.error:
        return {}
    indexed = curses.COLORS >= 256
    indices = {tone: xterm if indexed else basic for tone, (xterm, basic) in _PALETTE.items()}
    attributes = {}
    try:
        for bg, background in (("default", -1), ("selection", indices["selection"])):
            for tone in _TEXT_TONES:
                pair = len(attributes) + 1
                curses.init_pair(pair, indices[tone], background)
                attributes[tone, bg] = curses.color_pair(pair)
    except curses.error:
        return {}
    return attributes


def _draw(screen, rows, colors):
    screen.erase()
    for y, row in enumerate(rows):
        x = 0
        bg = "selection" if row.selected else "default"
        for span in row.spans:
            if not span.text:
                continue
            attr = colors.get((span.tone, bg), curses.A_REVERSE if row.selected else 0)
            try:
                screen.addstr(y, x, span.text, attr)
            except curses.error:
                # ncurses can report an error after successfully painting the last cell.
                pass
            x += _width(span.text)
    screen.refresh()


def _scroll(rows, index, top, height):
    top = min(top, max(0, len(rows) - height))
    if index is None:
        return top
    # Keep both lines of the selected entry visible when they fit.
    return min(index, max(top, index + min(2, height) - height))


def _timeout(screen, interval):
    screen.timeout(max(1, round(interval * 1000)))


def _run(screen, load, open_viewer, return_hint=None, requested=lambda: None, interval=None):
    interval = config.number("panel", "interval") if interval is None else interval
    try:
        curses.curs_set(0)
    except curses.error:
        pass
    mouse = curses.BUTTON1_CLICKED | curses.BUTTON1_DOUBLE_CLICKED
    curses.mousemask(mouse)
    _timeout(screen, interval)
    colors = _colors()
    selected, top, refresh_at = None, 0, 0
    while True:
        request = requested()
        if request:
            selected = request
            _open(open_viewer, selected, screen, interval)
            refresh_at = 0
        now = time.monotonic()
        if now >= refresh_at:
            snapshot = load()
            refresh_at = now + interval
        height, cols = screen.getmaxyx()
        rows = render(snapshot, cols, selected)
        if return_hint:
            rows.insert(-1, _line(cols, (Span(f"{return_hint} return", "tertiary"),)))
        entries = [
            (idx, row)
            for idx, row in enumerate(rows)
            if row.name is not None and (idx == 0 or rows[idx - 1].name != row.name)
        ]
        current = next((idx for idx, (_, row) in enumerate(entries) if row.selected), None)
        index, active = entries[current] if current is not None else (None, None)
        selected = active.name if active else None
        top = _scroll(rows, index, top, height)
        visible = rows[top : top + height]
        _draw(screen, visible, colors)
        key = screen.getch()
        if current is None:
            continue
        if key in (curses.KEY_UP, ord("k")):
            selected = entries[max(0, current - 1)][1].name
        elif key in (curses.KEY_DOWN, ord("j")):
            selected = entries[min(len(entries) - 1, current + 1)][1].name
        elif key in (curses.KEY_ENTER, 10, 13):
            _open(open_viewer, selected, screen, interval)
            refresh_at = 0
        elif key == curses.KEY_MOUSE:
            try:
                _, _, y, _, buttons = curses.getmouse()
            except curses.error:
                continue
            if not buttons & mouse or not 0 <= y < len(visible):
                continue
            name = visible[y].name
            if name is not None:
                if buttons & curses.BUTTON1_DOUBLE_CLICKED:
                    _open(open_viewer, name, screen, interval)
                    refresh_at = 0
                selected = name


def _open(open_viewer, name, screen, interval):
    try:
        open_viewer(name)
    except (*HERDR_ERRORS, ValueError) as exc:
        _message(screen, f"{exc}\n\nEsc to return", interval=interval)


def _message(screen, text, *, interval, confirm=False):

    offset = 0
    screen.timeout(-1)
    try:
        while True:
            height, width = screen.getmaxyx()
            lines = list(wrap_report(text, max(1, width - 1)))
            offset = min(offset, max(0, len(lines) - max(1, height - 1)))
            screen.erase()
            for row, line in enumerate(lines[offset : offset + max(0, height - 1)]):
                try:
                    screen.addstr(row, 0, line)
                except curses.error:
                    pass
            try:
                screen.addnstr(
                    height - 1,
                    0,
                    "↑↓ scroll · y confirm · Esc cancel" if confirm else "↑↓ scroll · Esc back",
                    max(0, width - 1),
                )
            except curses.error:
                pass
            screen.refresh()
            key = screen.getch()
            if confirm and key in (ord("y"), ord("Y")):
                return True
            if key in (27, ord("n"), ord("N"), 10, 13):
                return False
            if key in (curses.KEY_DOWN, ord("j")):
                offset += 1
            elif key in (curses.KEY_UP, ord("k")):
                offset = max(0, offset - 1)
    finally:
        _timeout(screen, interval)


def _start(screen, session, interval, query_timeout, git_recheck):
    from . import panel_binding, panel_state, viewer

    # Do not hold a lone Esc for the default second while matching keypad sequences.
    curses.set_escdelay(25)
    return_hint = None
    try:
        if panel_binding.install(
            lambda text: _message(screen, text, confirm=True, interval=interval)
        ):
            return_hint = panel_binding.hint()
    except (*HERDR_ERRORS, ValueError) as exc:
        _message(screen, f"{exc}\n\nEsc to continue", interval=interval)
    _run(
        screen,
        lambda: panel_state.snapshot(session, query_timeout, git_recheck),
        lambda name: viewer.open(session, name, screen, interval),
        return_hint,
        lambda: viewer.requested(session),
        interval,
    )


def main(session) -> int:
    interval = config.number("panel", "interval")
    query_timeout = config.number("panel", "query_timeout")
    git_recheck = config.number("panel", "git_recheck")
    try:
        curses.wrapper(_start, session, interval, query_timeout, git_recheck)
    except KeyboardInterrupt:
        return 130
    except curses.error as exc:
        raise CaptainError(f"Could not run the side panel: {exc}") from exc
    return 0
