"""Text formatting shared by the dashboard, the side panel and its viewers."""

import re
import unicodedata
from collections.abc import Iterator

_UNITS = ((10**9, "B"), (10**6, "M"), (10**3, "k"))


def tokens(value: int | None) -> str:
    """Decimal suffix at three significant digits: 999, 1.00k, 130k, 2.70M."""
    if value is None:
        return "-"
    for scale, suffix in _UNITS:
        scaled = value / scale
        # Rounding decides the unit, so 999,999 promotes from 1000k to 1.00M.
        if scaled >= 0.9995:
            decimals = 2 if scaled < 9.995 else 1 if scaled < 99.95 else 0
            return f"{scaled:.{decimals}f}{suffix}"
    return str(value)


def money(value: float | None) -> str:
    """USD at two decimals; `$?` when pricing is unknown, never a fabricated zero."""
    if value is None:
        return "$?"
    if 0 < value < 0.005:
        return "<$0.01"
    return f"${value:.2f}"


def cell(char: str) -> int:
    if unicodedata.category(char) in {"Mn", "Me"}:
        return 0
    return 2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1


def wrap_report(text: str, width: int) -> Iterator[str]:
    for line in text.splitlines():
        line = "".join(char if char.isprintable() else " " for char in line)
        row, used = [], 0
        for gap, word in re.findall(r"( *)([^ ]+)", line.rstrip(" ")):
            if width == 1:
                word = "".join("�" if cell(char) == 2 else char for char in word)
            widths = [cell(char) for char in word]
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
