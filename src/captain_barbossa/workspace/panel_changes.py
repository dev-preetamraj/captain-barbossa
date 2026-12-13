"""Changes against HEAD for the side panel, untracked files included: bounded, hardened reads."""

import os
import re
import selectors
import subprocess
import time
from dataclasses import dataclass

from ..foundation import read_cache
from ..foundation.processes import terminate_process_group
from ..foundation.runtime import CaptainError
from ..foundation.safe_read import (
    byte_reader,
    check_deadline,
    decode_text,
    git_command,
    private_git,
    read_bytes,
)

# One flag set for the counts, the file list and each file's diff, so they agree.
DIFF = (
    "diff",
    "--no-ext-diff",
    "--no-textconv",
    "--no-color",
    "--no-renames",
    "--ignore-submodules=all",
)
LIST_LIMIT = 1024 * 1024
DIFF_LIMIT = 512 * 1024
UNTRACKED = "?"
_NUMSTAT = re.compile(r"(\d+|-)\t(\d+|-)\t(.*)", re.DOTALL)


class UntrackedLimitError(ValueError):
    pass


@dataclass(frozen=True)
class FileChange:
    status: str
    path: str
    added: int | None  # None for binary files
    removed: int | None


@dataclass(frozen=True)
class Changes:
    added: int
    removed: int
    count: int
    files: tuple[FileChange, ...]  # empty when the list exceeded LIST_LIMIT


def run(executable, root, args, timeout, limit):
    """Git stdout capped at `limit` bytes; the process group is reaped either way."""
    with private_git(root, metadata_only=args[0] in ("symbolic-ref", "rev-parse")) as env:
        return _run(executable, root, args, timeout, limit, env)


def _run(executable, root, args, timeout, limit, env):
    deadline = time.monotonic() + timeout
    process = subprocess.Popen(
        [*git_command(executable), "-C", str(root), *args],
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    chunks, size = [], 0
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while size <= limit:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(args, timeout)
                if not selector.select(remaining):
                    continue
                chunk = os.read(process.stdout.fileno(), 65536)
                if not chunk:
                    break
                chunks.append(chunk)
                size += len(chunk)
        if size > limit:
            terminate_process_group(process)
        else:
            process.wait(max(0.0, deadline - time.monotonic()))
    except BaseException:
        terminate_process_group(process)
        raise
    finally:
        process.stdout.close()
    if size <= limit and process.returncode:
        raise subprocess.CalledProcessError(process.returncode, args)
    return b"".join(chunks)[:limit], size > limit


def head_label(executable, root, timeout):
    try:
        label, cut = run(
            executable, root, ("symbolic-ref", "--quiet", "--short", "HEAD"), timeout, 4096
        )
    except subprocess.CalledProcessError as exc:
        if exc.returncode != 1:
            raise
        label, cut = run(executable, root, ("rev-parse", "--short", "HEAD"), timeout, 4096)
    return "-" if cut else label.decode("utf-8", errors="replace").rstrip("\n")


def _count(value):
    return None if value == "-" else int(value)


def parse(data):
    """Pair `--raw` statuses with `--numstat` counts from one `-z` diff."""
    statuses, stats, path_next = {}, {}, None
    for token in data.decode("utf-8", errors="replace").split("\0"):
        if path_next is not None:
            statuses[token] = path_next
            path_next = None
        elif token.startswith(":"):
            path_next = token.split(" ")[-1][:1] or "M"
        elif match := _NUMSTAT.fullmatch(token):
            stats[match[3]] = _count(match[1]), _count(match[2])
    files = tuple(
        FileChange(status, path, *stats.get(path, (None, None)))
        for path, status in statuses.items()
    )
    return Changes(
        sum(file.added or 0 for file in files),
        sum(file.removed or 0 for file in files),
        len(files),
        files,
    )


def _base(executable, root, timeout):
    try:
        base, cut = run(
            executable, root, ("rev-parse", "--verify", "--quiet", "HEAD"), timeout, 4096
        )
    except subprocess.CalledProcessError as exc:
        if exc.returncode != 1:
            raise
        # Only an unborn symbolic HEAD gets the empty-tree fallback.
        run(executable, root, ("symbolic-ref", "--quiet", "HEAD"), timeout, 4096)
        base, cut = run(executable, root, ("hash-object", "-t", "tree", "--stdin"), timeout, 4096)
    if cut:
        raise ValueError("Git diff base exceeded the output limit.")
    return base.decode("ascii").strip()


def _read_text(root, path, *, reader=None):
    try:
        data, cut = reader(path, DIFF_LIMIT) if reader else read_bytes(root, path, DIFF_LIMIT)
        if cut:
            data = data[: data.rfind(b"\n") + 1]
        return decode_text(data), cut
    except (CaptainError, OSError):
        return None, False


def _lines(text):
    lines = text.split("\n")
    if not lines[-1]:
        lines.pop()
    return lines


def _tracked(executable, root, base, timeout):
    data, cut = run(
        executable, root, (*DIFF, "--raw", "--numstat", "-z", base, "--"), timeout, LIST_LIMIT
    )
    if not cut:
        return parse(data), False
    # Too many files to list: counts still come from the same diff.
    text = run(executable, root, (*DIFF, "--shortstat", base, "--"), timeout, 4096)[0].decode()
    counts = [re.search(rf"(\d+) {unit}", text) for unit in ("insertion", "deletion", "file")]
    added, removed, count = (int(match[1]) if match else 0 for match in counts)
    return Changes(added, removed, count, ()), True


def _untracked(executable, root, timeout):
    data, cut = run(
        executable,
        root,
        ("ls-files", "--others", "--exclude-standard", "-z", "--"),
        timeout,
        LIST_LIMIT,
    )
    if cut:
        raise UntrackedLimitError("Too many untracked files to read.")
    deadline = time.monotonic() + timeout
    paths = [path for path in data.decode("utf-8", errors="replace").split("\0") if path]
    if not paths:
        return (), 0, 0
    try:
        with read_cache.transaction(
            "untracked:" + read_cache.key([str(root), DIFF_LIMIT])
        ) as cache:
            return _untracked_entries(root, paths, deadline, cache)
    except read_cache.ERRORS:
        return _untracked_entries(root, paths, deadline)


def _untracked_entries(root, paths, deadline, cache=None):
    entries, added = [], 0
    with byte_reader(root) as reader:
        for path in paths:
            check_deadline(deadline)
            count = _untracked_count(root, path, reader, cache)
            added += count or 0
            entries.append(FileChange(UNTRACKED, path, count, None if count is None else 0))
    return tuple(entries), added, len(paths)


def _untracked_count(root, path, reader, cache):
    stamp = None
    if cache is not None:
        try:
            stamp = read_cache.signature(reader.metadata(path))
        except (CaptainError, OSError):
            return None
        saved = cache.get(path)
        if saved is not None and saved[0] == stamp:
            count = saved[1]
            if count is None or type(count) is int and count >= 0:
                return count
            raise ValueError("Invalid cached line count")
    # A file past DIFF_LIMIT undercounts, just as its bounded diff does.
    text, _ = _read_text(root, path, reader=reader)
    count = None if text is None else text.count("\n") + bool(text and not text.endswith("\n"))
    if cache is not None and stamp == read_cache.signature(reader.metadata(path)):
        cache.put(path, [stamp, count])
    return count


def read(executable, root, timeout):
    try:
        tracked, tracked_cut = _tracked(executable, root, "HEAD", timeout)
    except subprocess.CalledProcessError as exc:
        if exc.returncode != 128:
            raise
        tracked, tracked_cut = _tracked(executable, root, _base(executable, root, timeout), timeout)
    entries, added, count = _untracked(executable, root, timeout)
    files = (*tracked.files, *entries) if not tracked_cut else ()
    return Changes(
        tracked.added + added,
        tracked.removed,
        tracked.count + count,
        files,
    )


def diff(executable, root, path, timeout, *, untracked=False):
    """One file's diff against HEAD, cut at DIFF_LIMIT; untracked files diff as all added."""
    if untracked:
        text, cut = _read_text(root, path)
        if text is None:
            return "Binary files differ\n", cut
        lines = _lines(text)
        body = (f"@@ -0,0 +1,{len(lines)} @@\n" + "".join(f"+{line}\n" for line in lines)).encode()
        if len(body) > DIFF_LIMIT:
            body = body[: body.rfind(b"\n", 0, DIFF_LIMIT) + 1]
            cut = True
        return body.decode(), cut
    base = _base(executable, root, timeout)
    data, cut = run(executable, root, (*DIFF, base, "--", path), timeout, DIFF_LIMIT)
    return data.decode("utf-8", errors="replace"), cut
