"""Background crew run files and whether an owner still holds them, read without the protocol."""

import fcntl
import os
from contextlib import contextmanager
from typing import NamedTuple

from ..foundation.runtime import CaptainError
from ..foundation.store import lock, private_dir, read_json

FAILED = ("failed", "cancelled", "lost")
REPORT_PAGE = 64 * 1024


UNRESERVED = "[background-start] recruitment stopped before it was reserved"


def stem(crew):
    return crew.session.directory / "background" / f"{crew.crew_id}-{crew.record['incarnation_id']}"


def paths(base):
    return {
        kind: base.with_name(f"{base.name}{suffix}")
        for kind, suffix in (
            ("record", ".json"),
            ("lock", ".lock"),
            ("cancel", ".cancel"),
            ("stdout", ".out"),
            ("stderr", ".err"),
            ("report", ".report.md"),
            ("log", ".owner.log"),
            ("launch", ".launch"),
            ("intent", ".intent"),
            ("claimed", ".claimed"),
            ("abandoned", ".abandoned"),
        )
    }


@contextmanager
def held(path):
    """Yield True when this process took the lock, False when someone else holds it."""
    with path.open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True


@contextmanager
def launching(crew):
    """The recruiter's lock until claim or withdrawal, so `alive` can tell a recruiter still
    deciding from one that died before any owner took over."""
    base = stem(crew)
    private_dir(base.parent)
    with lock(paths(base)["launch"]):
        yield


def alive(crew):
    """Whether a recruiter or an owner still holds this crew's run."""
    files = paths(stem(crew))
    try:
        record = read_json(files["record"])
    except CaptainError:
        # Preparation publishes the assignment before writing the run record.
        if files["launch"].exists():
            with held(files["launch"]) as free:
                return not free
        return False
    if record["state"] not in ("launching", "running"):
        return False
    for name in ("launch", "lock") if record["state"] == "launching" else ("lock",):
        with held(files[name]) as free:
            if not free:
                return True
    # A launch nobody holds was left by a dead recruiter; a late owner's claim finds its
    # assignment closed and withdraws.
    return False


def describe(crew, assignment):
    """(state, source, detail) for status, from the assignment first, then the owner."""
    if not assignment:
        return "failed", "process", UNRESERVED
    if assignment.get("outcome") in FAILED:
        return "failed", "process", assignment["report"]
    if assignment["state"] == "done":
        return "done", "mail", assignment.get("report") or "assignment completed"
    if alive(crew):
        return "working", "process", "background owner running"
    # A read path records nothing; the next wait closes it as lost and delivers that.
    return "failed", "process", "[background-lost] owner gone without an outcome"


class ReportPage(NamedTuple):
    """One bounded read of a stored report; next is None once the end was reached."""

    text: str
    start: int
    next: int | None
    total: int


def report_file(directory, assignment_id):
    """The stored report path of the run that served this assignment, or None."""
    for record_path in sorted((directory / "background").glob("*.json")):
        try:
            record = read_json(record_path)
        except CaptainError:
            continue
        if isinstance(record, dict) and record.get("assignment_id") == assignment_id:
            return paths(record_path.with_name(record_path.name.removesuffix(".json")))["report"]
    return None


def read_report(directory, assignment_id, offset):
    """At most REPORT_PAGE bytes of an assignment's report from a byte offset.

    The page starts and ends on UTF-8 character boundaries, so an offset inside a
    character moves forward to the next one and a page ending inside one stops short of it.
    """
    path = report_file(directory, assignment_id)
    if path is None:
        raise CaptainError(f"No background run for assignment {assignment_id} in this session.")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError as exc:
        raise CaptainError(
            f"Assignment {assignment_id} has no stored report; only a run that finished "
            "as done keeps one."
        ) from exc
    with os.fdopen(fd, "rb") as file:
        total = os.fstat(fd).st_size
        if offset > total:
            raise CaptainError(f"--offset {offset} is past the end of the {total}-byte report.")
        file.seek(offset)
        data = file.read(REPORT_PAGE + 3)
    start = offset
    while data and data[0] & 0xC0 == 0x80:
        data, start = data[1:], start + 1
    end = min(len(data), REPORT_PAGE)
    while end < len(data) and data[end] & 0xC0 == 0x80:
        end -= 1
    text = data[:end].decode("utf-8", "replace")
    following = start + end
    return ReportPage(text, start, following if following < total else None, total)
