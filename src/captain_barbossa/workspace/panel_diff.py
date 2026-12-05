"""Unified diff display for the side panel: numbered rows, word emphasis, syntax tones, wrapping."""

import difflib
import re
from dataclasses import dataclass

from .text import cell

# Word emphasis is quadratic in a run of changed lines; larger runs stay plain.
MAX_RUN = 64
MAX_LINE = 2000
WORD_BUDGET = 250_000
_TOKEN = re.compile(r"\w+|[^\w\s]")
_HUNK = re.compile(r"@@ -((\d+)(?:,\d+)?) \+((\d+)(?:,\d+)?) @@ ?(.*)")
_SECTION = re.compile(r"(?:def|class)\s+\w+")
_SYNTAX = re.compile(
    r"(?P<comment>#.*)"
    r"|(?P<string>(?:\b[fFrRbBuU])?(?:\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'))"
    r"|(?P<keyword>\b(?:and|as|class|def|elif|else|for|from|if|import|in|is|not|or|return)\b)"
    r"|(?P<number>\b(?:None|True|False|\d+)\b)"
    r"|(?P<call>\b\w+(?=\())"
)


@dataclass
class Line:
    kind: str  # "@" hunk, " " context, "+" added, "-" removed, "!" note
    body: str
    number: int | None = None
    words: tuple[tuple[int, int], ...] = ()


@dataclass(frozen=True)
class DiffRow:
    kind: str
    spans: tuple[tuple[str, str], ...]  # (text, tone)


def _clean(text):
    text = text.expandtabs(4)
    text = "".join(char if char.isprintable() else "?" for char in text)
    return text if len(text) <= MAX_LINE else text[: MAX_LINE - 1] + "…"


def _weight(token):
    return 2 if token[0][0].isalnum() or token[0][0] == "_" else 1


def _words(old, new):
    """Matched token indexes on both sides and a similarity score; 0 means unrelated lines."""
    matcher = difflib.SequenceMatcher(None, [t[0] for t in old], [t[0] for t in new], False)
    pairs = [
        (block.a + k, block.b + k)
        for block in matcher.get_matching_blocks()
        for k in range(block.size)
    ]
    shared = sum(_weight(old[i]) for i, _ in pairs)
    total = sum(map(_weight, old)) + sum(map(_weight, new))
    words = any(_weight(old[i]) == 2 for i, _ in pairs)
    score = 2 * shared / total if words and total else 0
    return pairs, score if score >= 0.5 else 0


def _align(weights, columns):
    """Highest-weight order-preserving pairing of rows to columns."""
    rows = len(weights)
    best = [[0.0] * (columns + 1) for _ in range(rows + 1)]
    for i in range(rows - 1, -1, -1):
        for j in range(columns - 1, -1, -1):
            best[i][j] = max(best[i + 1][j], best[i][j + 1], weights[i][j] + best[i + 1][j + 1])
    pairs, i, j = [], 0, 0
    while i < rows and j < columns:
        if weights[i][j] and best[i][j] == weights[i][j] + best[i + 1][j + 1]:
            pairs.append((i, j))
            i, j = i + 1, j + 1
        elif best[i + 1][j] > best[i][j + 1]:
            i += 1
        else:
            j += 1
    return pairs


def _mark(run, budget):
    if not run or not budget:
        return budget
    removed = [line for line in run if line.kind == "-"]
    added = [line for line in run if line.kind == "+"]
    if not removed or not added or len(removed) > MAX_RUN or len(added) > MAX_RUN:
        return budget
    old = [list(_TOKEN.finditer(line.body)) for line in removed]
    new = [list(_TOKEN.finditer(line.body)) for line in added]
    # Charge for the token cross-product of every candidate pair, plus alignment cells.
    cost = sum(len(a) + 1 for a in old) * sum(len(b) + 1 for b in new)
    if cost > budget:
        return 0
    compared = [[_words(a, b) for b in new] for a in old]
    # Align the whole run so an inserted line does not shift every later pair.
    weights = [[score for _, score in row] for row in compared]
    for i, j in _align(weights, len(new)):
        pairs = compared[i][j][0]
        for line, tokens, side in ((removed[i], old[i], 0), (added[j], new[j], 1)):
            matched = {pair[side] for pair in pairs}
            line.words = tuple(
                token.span() for index, token in enumerate(tokens) if index not in matched
            )
    return budget - cost


def parse(text, truncated=False):
    """Hunk, context and changed lines with line numbers; file headers are dropped."""
    lines, run, old, new, started = [], [], 0, 0, False
    budget = WORD_BUDGET
    for raw in text.split("\n"):
        if not raw:
            continue
        kind = raw[0]
        if kind not in "+-":
            budget = _mark(run, budget)
            run = []
        if raw.startswith("@@"):
            match = _HUNK.match(raw)
            if not match:
                continue
            started = True
            old, new = int(match[2]), int(match[4])
            section = _clean(match[5])
            name = _SECTION.match(section)
            title = f"-{match[1]} +{match[3]} {name[0] if name else section}"
            lines.append(Line("@", title.rstrip()))
        elif started and raw.startswith("\\"):
            lines.append(Line("!", _clean(raw[1:].strip())))
        elif not started or kind not in " +-":
            continue
        else:
            line = Line(kind, _clean(raw[1:]), old if kind == "-" else new)
            cut = len(raw[1:].expandtabs(4)) > MAX_LINE
            old += kind != "+"
            new += kind != "-"
            if budget and kind != " ":
                run.append(line)
            lines.append(line)
            if cut:
                lines.append(Line("!", f"line cut at {MAX_LINE} characters"))
    _mark(run, budget)
    if truncated:
        lines.append(Line("!", "diff truncated"))
    elif not started:
        binary = text.startswith("Binary") or "\nBinary files " in text
        lines.append(Line("!", "binary file" if binary else "no text changes"))
    return lines


def _tones(body, python):
    tones = ["code"] * len(body)
    if python:
        for match in _SYNTAX.finditer(body):
            tones[match.start() : match.end()] = [match.lastgroup] * (match.end() - match.start())
    return tones


def _wrap(body, width):
    start = 0
    while True:
        used, end = 0, start
        while end < len(body) and used + cell(body[end]) <= width:
            used += cell(body[end])
            end += 1
        if end == start and end < len(body):
            end += 1
        if end < len(body):
            space = body.rfind(" ", start, end) + 1
            if space >= start + width / 2 and body[start:space].strip():
                end = space
        yield start, end
        if end >= len(body):
            return
        start = end


def rows(lines, path, width):
    """Display rows `width` cells wide; wrapped rows leave the gutter blank."""
    digits = max((len(str(line.number)) for line in lines if line.number is not None), default=1)
    gutter = digits + 3
    room = max(1, width - gutter)
    python = path.endswith(".py")
    result = []
    for line in lines:
        if line.kind in "@!":
            body, used = line.body, 0
            for index, char in enumerate(body):
                used += cell(char)
                if used > room:
                    body = body[: max(0, index - 1)] + "…"
                    break
            result.append(DiffRow("@", (("⋯".rjust(digits) + "   " + body, "hunk"),)))
            continue
        tones = _tones(line.body, python)
        for start, end in line.words:
            tones[start:end] = ["word"] * (end - start)
        for start, end in _wrap(line.body, room):
            label = " " * gutter if start else f"{line.number:>{digits}} {line.kind} "
            spans = [(label, "gutter")]
            index = start
            while index < end:
                stop = index + 1
                while stop < end and tones[stop] == tones[index]:
                    stop += 1
                spans.append((line.body[index:stop], tones[index]))
                index = stop
            result.append(DiffRow(line.kind, tuple(spans)))
    return result
