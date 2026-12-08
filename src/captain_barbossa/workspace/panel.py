"""The captain's side panel: fixed-cell rows and a curses view of the session."""

import curses
import time
import unicodedata
from dataclasses import dataclass, field, replace
from queue import Empty, Queue
from threading import Thread

from ..foundation import config
from ..foundation.runtime import HERDR_ERRORS, CaptainError
from . import panel_diff, panel_input
from .panel_changes import UNTRACKED
from .text import cell, money, tokens, wrap_report

# Focus keys besides crew names: the changes row and one changed file.
CHANGES = ("changes",)
BACK = ("back",)


def file_key(path):
    return ("file", path)


_STYLES = {
    "grant": ("! grant", "red"),
    "asked": ("? asked", "amber"),
    "working": ("working", "green"),
    "idle": ("idle", "tertiary"),
    "unknown": ("unknown", "amber"),
    "done": ("done", "tertiary"),
    "running": ("running", "secondary"),
    "failed": ("failed", "red"),
    "cancelled": ("cancelled", "tertiary"),
    "lost": ("lost", "red"),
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
# Diff text on default, added and removed rows (xterm-256): code 252, gutter 244,
# keyword 183, string 151, number 222, call 153, comment 246.
_DIFF_TONES = {
    "code": 252,
    "gutter": 244,
    "keyword": 183,
    "string": 151,
    "number": 222,
    "call": 153,
    "comment": 246,
}
# Row 22/52, changed words 231 bold on 28/88, gutter 144/174; hunk rows 246 on 235.
_DIFF_ROWS = {"default": (-1, None, None), "add": (22, 28, 144), "del": (52, 88, 174)}
_DIFF_BASIC = {"add": curses.COLOR_GREEN, "del": curses.COLOR_RED}
_DIFF_KIND = {"+": "add", "-": "del", "@": "hunk"}
_DIFF_CHROME = 7  # blank, title, directory and rule rows above; rule, back, blank below


@dataclass(frozen=True)
class Span:
    text: str
    tone: str = "primary"


@dataclass(frozen=True)
class Row:
    spans: tuple[Span, ...]
    name: str | tuple[str, ...] | None = None
    selected: bool = False
    bg: str | None = None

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
    tail, remaining = [], width
    for span in right if isinstance(right, tuple) else (right,):
        text = _clip(span.text, remaining)
        tail.append(Span(text, span.tone))
        remaining -= _width(text)
    gap = min(gap, remaining) if left and remaining < width else 0
    remaining -= gap
    spans = [Span(pad)]
    for span in left:
        if remaining == 0:
            break
        text = _clip(span.text, remaining)
        spans.append(Span(text, span.tone))
        remaining -= _width(text)
    spans.extend((Span(" " * (remaining + gap)), *tail, Span(pad)))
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
            Span(
                ("seen " + _age(entry.observed_age_s))
                if entry.state == "unknown" and entry.observed_age_s is not None
                else _age(entry.age_s),
                "tertiary",
            ),
            name=entry.name,
            selected=selected,
            gap=2,
        ),
    )


def _detail(cols, entry):
    model = (entry.model or "").split("/", 1)[-1] or "-"
    cost = money(entry.cost_usd) if entry.cost_usd is not None else ""
    context = Span("")
    if entry.context is not None and entry.limit:
        pct = (100 * entry.context + entry.limit // 2) // entry.limit
        tone = "red" if pct >= 95 else "amber" if pct >= 80 else "secondary"
        context = Span(f"{tokens(entry.context)}/{tokens(entry.limit)} {pct}%", tone)
    return (
        _line(cols, (Span(entry.name, "secondary"),), Span(cost, "secondary")),
        _line(cols, (Span(model, "secondary"),), context),
    )


def _stats(change):
    if change.added is None or change.removed is None:
        return (Span("bin", "tertiary"),)
    return (Span(f"+{change.added}", "green"), Span(" "), Span(f"−{change.removed}", "red"))


def _status(change):
    return Span(change.status, {"A": "green", "D": "red"}.get(change.status, "amber"))


def _short_path(path, width):
    """Directory and name in `width` cells; leading directories shorten to …/."""
    directory, _, base = _clip(path, 2 * len(path)).rpartition("/")
    parts = directory.split("/") if directory else []
    for drop in range(len(parts) + 1):
        prefix = ("…/" if drop else "") + "".join(part + "/" for part in parts[drop:])
        if _width(prefix) + _width(base) <= width:
            return prefix, base
    return "", _tail(base, width)


def _file_row(cols, change, selected):
    stats = _stats(change)
    room = cols - 8 - sum(_width(span.text) for span in stats) - 1
    directory, base = _short_path(change.path, room)
    left = (
        Span("› " if selected else "  "),
        _status(change),
        Span(" "),
        Span(directory, "secondary"),
        Span(base),
    )
    return _line(cols, left, stats, name=file_key(change.path), selected=selected)


def _hint(focus, opened):
    if focus == CHANGES:
        return "↑↓ select · ↵ hide" if opened else "↑↓ select · ↵ files"
    return "↑↓ select · ↵ diff · esc" if focus else "↑↓ select · ↵ open"


def render(
    snapshot, cols: int, selected: str | None, focus=None, *, opened=False, window=None
) -> list[Row]:
    """Render fixed-width rows. Selection defaults to the first crew member.

    `focus` is CHANGES or a file key when the header has the cursor; `opened` shows
    the changed-file list, limited to the `(first, count)` window when given.
    """
    active = _active_entry((*snapshot.crew, *snapshot.background), selected)
    return [
        *_list_body(snapshot, cols, active, focus, opened, window),
        *_list_footer(snapshot, cols, active, focus, opened),
    ]


def _active_entry(entries, selected):
    if not entries:
        return None
    return next((entry for entry in entries if entry.name == selected), entries[0])


def _list_body(snapshot, cols, active, focus, opened=False, window=None):
    cols = max(0, cols)
    width = max(0, cols - 4)
    entries = (*snapshot.crew, *snapshot.background)
    blank = _line(cols)
    no_repository = snapshot.git_error == "No Git repository"
    branch = snapshot.branch if snapshot.branch and snapshot.branch != "-" else "Branch unavailable"
    branch = _clip(branch, width // 2)
    project = _clip(snapshot.project, width - _width(branch) - bool(branch))
    diff = (
        (Span(f"+{snapshot.added}", "green"), Span(" "), Span(f"−{snapshot.removed}", "red"))
        if snapshot.added is not None and snapshot.removed is not None
        else (Span(snapshot.git_error or "Git unavailable", "amber"),)
    )
    if snapshot.files is not None:
        noun = "file" if snapshot.files == 1 else "files"
        diff += (Span(f" · {snapshot.files} {noun}", "secondary"),)
    expandable = bool(snapshot.files) and not no_repository
    if expandable:
        diff = (Span("▾ " if opened else "▸ ", "tertiary"), *diff)
    rows = [
        _line(cols, (Span("Changes vs HEAD", "tertiary"),)),
        _line(cols, (Span(project),), Span(branch, "secondary")),
        _line(
            cols,
            diff,
            Span(_age(snapshot.age_s), "tertiary"),
            name=CHANGES if expandable else None,
            selected=expandable and focus == CHANGES,
        ),
    ]
    if no_repository:
        rows = [
            _line(cols, (Span(snapshot.project),)),
            _line(cols, (Span("No Git repository", "secondary"),)),
        ]
    if expandable and opened:
        files = snapshot.changes
        first, count = window or (0, len(files))
        for change in files[first : first + count]:
            rows.append(_file_row(cols, change, focus == file_key(change.path)))
        if not files:
            text = "No matching files." if snapshot.filtered else "Too many files to list."
            rows.append(_line(cols, (Span("  " + text, "tertiary"),)))
        elif count < len(files):
            shown = f"  {first + 1}–{first + count} of {len(files)} files"
            rows.append(_line(cols, (Span(shown, "tertiary"),)))
    waiting = sum(entry.state in ("asked", "grant") for entry in entries)
    if waiting:
        rows.append(_line(cols, (Span(f"{waiting} waiting on you", "amber"),)))
    rows.append(blank)
    rows.append(
        _line(cols, (Span("Crew", "secondary"),), Span(str(len(snapshot.crew)), "tertiary"))
    )
    for entry in snapshot.crew:
        rows.extend(_entry(cols, entry, entry is active and focus is None))
    if not snapshot.crew:
        empty = (
            ("No matching crew.", "Esc clears filters.")
            if snapshot.filtered
            else ("No crew yet.", "Recruit from captain pane.")
        )
        for text in empty:
            rows.append(_line(cols, (Span(text, "tertiary"),)))
    if snapshot.background:
        count = Span(str(len(snapshot.background)), "tertiary")
        rows.extend((blank, _line(cols, (Span("Background", "secondary"),), count)))
        for entry in snapshot.background:
            rows.extend(_entry(cols, entry, entry is active and focus is None))
    return rows


def _list_footer(snapshot, cols, active, focus, opened, height=None):
    if height == 0:
        return []
    rows = []
    if height != 1:
        rows.append(_line(cols, (Span("─" * max(0, cols - 4), "rule"),)))
        if active is not None:
            # Reserve one row each for the rule and Session before fitting details.
            details = _detail(cols, active)
            rows.extend(details if height is None else details[: height - 2])
    cost = money(snapshot.cost_usd) + ("+?" if snapshot.cost_unknown else "")
    count = tokens(snapshot.tokens) + ("+?" if snapshot.tokens_unknown else "")
    total = f"{cost} · {count} tok"
    rows.append(_line(cols, (Span("Session", "tertiary"),), Span(total, "secondary")))
    if (active is not None or focus is not None) and (height is None or len(rows) < height):
        rows.append(_line(cols, (Span(_hint(focus, opened), "tertiary"),)))
    return rows


@dataclass
class DiffView:
    """One open file diff: parsed once, laid out again only when the width changes."""

    change: object
    lines: list
    offset: int = 0
    cols: int = -1
    rows: tuple = ()
    read_at: float = field(default_factory=time.time)


def _tail(text, width):
    if _width(text) <= width:
        return text
    tail, used = "", 1
    for char in reversed(text):
        if used + cell(char) > width:
            break
        tail, used = char + tail, used + cell(char)
    return "…" + tail if width > 0 else ""


def _diff_row(cols, row):
    fill = "hunk" if row.kind == "@" else "code"
    # panel_diff already replaced tabs and control characters.
    spans = [Span(" ", fill), *(Span(text, tone) for text, tone in row.spans)]
    spans.append(Span(" " * max(0, cols - sum(_width(span.text) for span in spans)), fill))
    return Row(tuple(spans), bg=_DIFF_KIND.get(row.kind))


def render_diff(view, cols, height) -> list[Row]:
    """The open diff: file header, a scrolled page of diff rows, and the way back."""
    cols = max(0, cols)
    if view.cols != cols:
        lines = panel_diff.rows(view.lines, view.change.path, max(0, cols - 2))
        view.cols, view.rows = cols, tuple(_diff_row(cols, row) for row in lines)
    body = max(1, height - _DIFF_CHROME)
    total = len(view.rows)
    view.offset = max(0, min(view.offset, total - body))
    blank = _line(cols)
    rule = _line(cols, (Span("─" * max(0, cols - 4), "rule"),))
    visible = list(view.rows[view.offset : view.offset + body])
    visible += [blank] * (body - len(visible))
    change = view.change
    directory, slash, base = change.path.rpartition("/")
    directory = _tail(_clip(directory + slash, 2 * len(directory) + 2), max(0, cols - 4))
    shown = f"{view.offset + 1}–{min(total, view.offset + body)}/{total}"
    read_time = time.strftime("%H:%M:%S", time.localtime(view.read_at))
    return [
        _line(cols, (Span(f"Read {read_time} · r refresh · ? help", "tertiary"),)),
        _line(cols, (_status(change), Span(" "), Span(base)), _stats(change)),
        _line(cols, (Span(directory, "tertiary"),)),
        rule,
        *visible,
        rule,
        _line(
            cols,
            (Span("Esc  back to files", "secondary"),),
            Span(shown, "tertiary"),
            name=BACK,
        ),
        blank,
    ]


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
    try:
        _diff_colors(attributes, indexed)
    except curses.error:
        pass  # Diff rows fall back to plain text with reversed changed words.
    return attributes


def _diff_colors(attributes, indexed):
    pairs = [len(attributes)]  # Text tone pairs are numbered 1..N already.

    def pair(fg, bg, attr=0):
        pairs[0] += 1
        curses.init_pair(pairs[0], fg, bg)
        return curses.color_pair(pairs[0]) | attr

    if indexed:
        for bg, (row, word, gutter) in _DIFF_ROWS.items():
            for tone, fg in _DIFF_TONES.items():
                attributes[tone, bg] = pair(gutter if tone == "gutter" and gutter else fg, row)
            if word is not None:
                attributes["word", bg] = pair(231, word, curses.A_BOLD)
        hunk = (246, 235)
    else:
        for bg, color in _DIFF_BASIC.items():
            attr = pair(color, -1)
            attributes.update({(tone, bg): attr for tone in _DIFF_TONES})
            attributes["word", bg] = attr | curses.A_REVERSE | curses.A_BOLD
        hunk = (curses.COLOR_CYAN, -1)
    attributes["hunk", "hunk"] = attributes["code", "hunk"] = pair(*hunk)


def _draw(screen, rows, colors):
    screen.erase()
    for y, row in enumerate(rows):
        x = 0
        bg = row.bg or ("selection" if row.selected else "default")
        for span in row.spans:
            if not span.text:
                continue
            if span.tone == "word":
                fallback = curses.A_REVERSE | curses.A_BOLD
            else:
                fallback = curses.A_REVERSE if row.selected else 0
            attr = colors.get((span.tone, bg), fallback)
            try:
                screen.addstr(y, x, span.text, attr)
            except curses.error:
                # ncurses can report an error after successfully painting the last cell.
                pass
            x += _width(span.text)
    screen.refresh()


def _scroll(rows, index, top, height, size=2):
    top = min(top, max(0, len(rows) - height))
    if index is None:
        return top
    # Keep every line of the selected entry visible when they fit.
    return min(index, max(top, index + min(size, height) - height))


def _order(snapshot, opened):
    """Cursor stops top to bottom: the changes row, its files when open, then crew."""
    order = []
    if snapshot.files:
        order.append(CHANGES)
        if opened:
            order.extend(file_key(change.path) for change in snapshot.changes)
    order.extend(entry.name for entry in (*snapshot.crew, *snapshot.background))
    return order


def _window(count, index, first, room):
    """The visible file slice: three files at least, more only while the crew still fits."""
    size = min(count, max(min(3, count), room))
    if size < count:
        size = max(1, size - 1)  # The range row takes one line.
    if index is not None:
        first = max(min(first, index), index - size + 1)
    return max(0, min(first, count - size)), size


def _open_diff(read_diff, snapshot, key, screen, interval, mouse):
    change = next((c for c in snapshot.changes if file_key(c.path) == key), None)
    if change is None or read_diff is None:
        return None
    try:
        text, cut = read_diff(change.path, untracked=change.status == UNTRACKED)
    except (CaptainError, OSError, ValueError) as exc:
        _message(screen, f"{exc}\n\nEsc to return", interval=interval, mouse=mouse)
        return None
    return DiffView(change, panel_diff.parse(text, cut))


# Dispatch and help share these per-view bindings.
_KEYS = {
    "down": ((curses.KEY_DOWN, ord("j")), "↓/j", "next"),
    "up": ((curses.KEY_UP, ord("k")), "↑/k", "previous"),
    "page_down": ((curses.KEY_NPAGE, ord(" ")), "PgDn/Space", "page down"),
    "page_up": ((curses.KEY_PPAGE, ord("b")), "PgUp/b", "page up"),
    "home": ((curses.KEY_HOME, ord("g")), "Home/g", "first"),
    "end": ((curses.KEY_END, ord("G")), "End/G", "last"),
    "help": ((ord("?"),), "?", "help"),
}
_LIST_KEYS = {
    **_KEYS,
    "open": ((curses.KEY_ENTER, 10, 13), "Enter", "open selection"),
    "back": ((27,), "Esc", "clear filter / collapse files"),
    "filter": ((ord("/"),), "/", "filter name/task or file path"),
    "attention": ((ord("!"),), "!", "toggle needs attention"),
    "active": ((ord("a"),), "a", "toggle active"),
}
_DIFF_KEYS = {
    **_KEYS,
    "back": ((27, ord("q")), "Esc/q", "back to files"),
    "refresh": ((ord("r"),), "r", "reread diff"),
}


def _action(key, diff=False):
    table = _DIFF_KEYS if diff else _LIST_KEYS
    return next((action for action, (keys, _, _) in table.items() if key in keys), None)


def _help(diff=False):
    table = _DIFF_KEYS if diff else _LIST_KEYS
    return "\n".join(f"{label}: {description}" for _, label, description in table.values())


def _filtered(snapshot, query, mode):
    query = query.casefold()
    states = {
        "attention": {"asked", "grant", "failed", "lost", "unknown"},
        "active": {"working", "running"},
    }.get(mode)

    def match(entry):
        return (not states or entry.state in states) and query in (
            entry.name + " " + entry.text
        ).casefold()

    changes = tuple(c for c in snapshot.changes if query in c.path.casefold())
    return replace(
        snapshot,
        crew=tuple(filter(match, snapshot.crew)),
        background=tuple(filter(match, snapshot.background)),
        changes=changes,
        filtered=bool(query or mode),
    )


def _diff_key(view, key, page, rows, y=-1, buttons=0):
    """Scroll the open diff; True when the key or click returns to the file list."""
    action = _action(key, diff=True)
    steps = {"down": 1, "up": -1, "page_down": page, "page_up": -page}
    if action == "back":
        return True
    if action in steps:
        view.offset = max(0, view.offset + steps[action])
    elif action == "home":
        view.offset = 0
    elif action == "end":
        view.offset = len(view.rows)
    elif key == curses.KEY_MOUSE:
        return bool(buttons & panel_input.CLICK) and 0 <= y < len(rows) and rows[y].name == BACK
    return False


def _run(
    screen,
    load,
    open_viewer,
    requested=lambda: None,
    interval=None,
    read_diff=None,
    *,
    mouse=None,
):
    mouse = mouse or panel_input.Mouse()
    interval = config.number("panel", "interval") if interval is None else interval
    try:
        curses.curs_set(0)
    except curses.error:
        pass
    if not mouse.legacy:
        curses.mousemask(panel_input.CLICK | panel_input.WHEEL_UP | panel_input.WHEEL_DOWN)
    millis = panel_input._timeout(screen, interval)
    colors = _colors()
    selected, focus, opened, view = None, None, False, None
    top, first, refresh_at = 0, 0, 0
    query, mode, typing = "", None, False
    while True:
        request = requested()
        if request:
            selected, focus, view = request, None, None
            _open(open_viewer, selected, screen, interval, mouse)
            refresh_at = 0
        now = time.monotonic()
        if now >= refresh_at:
            source = load()
            refresh_at = now + interval
        snapshot = _filtered(source, query, mode)
        height, cols = screen.getmaxyx()
        if view is not None:
            rows = render_diff(view, cols, height)
            _draw(screen, rows, colors)
            page = max(1, height - _DIFF_CHROME - 2)
            key, y, buttons = mouse.read(screen, millis)
            action = _action(key, diff=True)
            if action == "help":
                _message(screen, _help(True), interval=interval, mouse=mouse)
            elif action == "refresh":
                refreshed = _open_diff(
                    read_diff,
                    replace(snapshot, changes=(view.change,)),
                    file_key(view.change.path),
                    screen,
                    interval,
                    mouse,
                )
                if refreshed is not None:
                    refreshed.offset = view.offset
                    view = refreshed
            elif _diff_key(view, key, page, rows, y, buttons):
                focus, view = file_key(view.change.path), None
            continue
        order = _order(snapshot, opened)
        entries = (*snapshot.crew, *snapshot.background)
        crew = [entry.name for entry in entries]
        active = _active_entry(entries, selected)
        selected = active.name if active is not None else None
        opened = opened and CHANGES in order
        if focus is not None and focus not in order:
            # A file left the diff, or the changes row went away.
            focus = CHANGES if CHANGES in order else None
        footer = _list_footer(snapshot, cols, active, focus, opened, height)
        body_height = height - len(footer)
        window = None
        if opened and snapshot.changes:
            files = [file_key(change.path) for change in snapshot.changes]
            room = body_height - len(_list_body(snapshot, cols, active, focus))
            index = files.index(focus) if focus in files else None
            first, size = _window(len(files), index, first, room)
            window = first, size
        rows = _list_body(snapshot, cols, active, focus, opened, window)
        marked = [idx for idx, row in enumerate(rows) if row.selected]
        top = _scroll(rows, marked[0] if marked else None, top, body_height, len(marked))
        visible = rows[top : top + body_height]
        visible.extend([_line(cols)] * (body_height - len(visible)))
        visible.extend(footer)
        if (typing or query or mode) and visible:
            hint = f"/{query} [{mode or 'all'}]"
            hint += " · Enter apply" if typing else " · Esc clear"
            visible[-1] = _line(cols, (Span(hint, "amber"),))
        _draw(screen, visible, colors)
        key, y, buttons = mouse.read(screen, millis)
        current = focus if focus is not None else selected
        action = _action(key)
        if typing:
            if key in (10, 13, curses.KEY_ENTER):
                typing = False
                focus = None if crew else CHANGES if snapshot.files else None
            elif key == 27:
                query, typing = "", False
            elif key in (curses.KEY_BACKSPACE, 127, 8):
                query = query[:-1]
            elif 32 <= key < curses.KEY_MIN and chr(key).isprintable():
                query += chr(key)
            continue
        if action == "filter":
            typing = True
        elif action in ("attention", "active"):
            mode = None if mode == action else action
        elif action == "help":
            _message(screen, _help(), interval=interval, mouse=mouse)
        elif action == "back" and (query or mode):
            query, mode = "", None
        elif action in ("up", "down", "page_up", "page_down", "home", "end") and order:
            page = max(1, body_height // 2)
            step = {
                "up": -1,
                "down": 1,
                "page_up": -page,
                "page_down": page,
                "home": -len(order),
                "end": len(order),
            }[action]
            index = order.index(current) if current in order else -1
            target = order[max(0, min(len(order) - 1, index + step))]
            focus, selected = (None, target) if target in crew else (target, selected)
        elif action == "back" and focus is not None and opened:
            focus, opened = CHANGES, False
        elif action == "open" and current is not None:
            if focus == CHANGES:
                opened = not opened
            elif focus is not None:
                view = _open_diff(read_diff, snapshot, focus, screen, interval, mouse)
            else:
                _open(open_viewer, selected, screen, interval, mouse)
                refresh_at = 0
        elif key == curses.KEY_MOUSE:
            if not buttons & panel_input.CLICK or not 0 <= y < len(visible):
                continue
            name = visible[y].name
            if name == CHANGES:
                focus, opened = CHANGES, not opened
            elif name in crew:
                if buttons & curses.BUTTON1_DOUBLE_CLICKED:
                    _open(open_viewer, name, screen, interval, mouse)
                    refresh_at = 0
                focus, selected = None, name
            elif name is not None:
                focus = name
                view = _open_diff(read_diff, snapshot, focus, screen, interval, mouse)


def _open(open_viewer, name, screen, interval, mouse):
    try:
        open_viewer(name)
    except (*HERDR_ERRORS, ValueError) as exc:
        _message(screen, f"{exc}\n\nEsc to return", interval=interval, mouse=mouse)


def _message(screen, text, *, interval, confirm=False, mouse=None):
    mouse = mouse or panel_input.Mouse()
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
            key, _, _ = mouse.read(screen, -1)
            if confirm and key in (ord("y"), ord("Y")):
                return True
            if key in (27, ord("n"), ord("N"), 10, 13):
                return False
            if key in (curses.KEY_DOWN, ord("j")):
                offset += 1
            elif key in (curses.KEY_UP, ord("k")):
                offset = max(0, offset - 1)
    finally:
        panel_input._timeout(screen, interval)


class _Poller:
    """One bounded reader in flight; the curses thread never waits for I/O."""

    def __init__(self, load, initial):
        self.load, self.value = load, initial
        self.results = Queue(maxsize=1)
        self.worker = None

    def _read(self):
        try:
            self.results.put(self.load())
        except Exception:
            self.results.put(
                replace(
                    self.value,
                    git_error="Snapshot unavailable",
                    added=None,
                    removed=None,
                    files=None,
                    crew=tuple(replace(row, state="unknown") for row in self.value.crew),
                    background=tuple(
                        replace(row, state="unknown") for row in self.value.background
                    ),
                )
            )

    def __call__(self):
        try:
            self.value = self.results.get_nowait()
        except Empty:
            pass
        if self.worker is None or not self.worker.is_alive():
            self.worker = Thread(target=self._read, daemon=True)
            self.worker.start()
        return self.value


def _start(screen, session, interval, query_timeout, git_recheck):
    from . import panel_binding, panel_state, viewer

    # Do not hold a lone Esc for the default second while matching keypad sequences.
    curses.set_escdelay(panel_input.ESC_DELAY)
    try:
        panel_binding.install(lambda text: _message(screen, text, confirm=True, interval=interval))
    except (*HERDR_ERRORS, ValueError) as exc:
        _message(screen, f"{exc}\n\nEsc to continue", interval=interval)
    mouse = panel_input.Mouse(legacy=not panel_input.WHEEL_DOWN)
    with mouse.reporting():
        _run(
            screen,
            _Poller(
                lambda: panel_state.snapshot(session, query_timeout, git_recheck),
                panel_state.Snapshot("Loading…", "", None, None, None, None, (), (), None, None),
            ),
            lambda name: viewer.open(session, name, screen, interval, mouse=mouse),
            requested=lambda: viewer.requested(session),
            interval=interval,
            read_diff=lambda path, untracked: panel_state.diff(
                session, path, query_timeout, git_recheck, untracked=untracked
            ),
            mouse=mouse,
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
