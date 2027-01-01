"""Graph memory in four scopes: session and project outside the checkout, repo in the
committed .captain/graph.json the team shares, and the user's cross-project preferences."""

import hashlib
import json
import os
import re
import stat
import sys
from itertools import islice
from pathlib import Path

# Old native hook settings import append_event through this module.
from .coordination.events import append_event as append_event
from .foundation import config
from .foundation.runtime import CaptainError, check_text
from .foundation.sessions import checkout_root, read_session, session
from .foundation.store import (
    USER_NAMESPACE,
    lock,
    private_dir,
    read_json,
    read_namespace,
    read_storage,
    state_root,
    state_storage,
    temp_root,
    user_storage,
    write_json,
    write_text,
)
from .lifecycle.retention import prune_sessions


def empty_graph():
    return {"directed": True, "multigraph": True, "graph": {}, "nodes": [], "links": []}


LABEL_LIMIT = 300


def truncate_label(label, maxlen=LABEL_LIMIT):
    """Truncate label to maxlen chars with ellipsis if needed."""
    if len(label) <= maxlen:
        return label
    return label[: maxlen - 3] + "..."


def note_name(label):
    return hashlib.sha256(label.encode("utf-8")).hexdigest()[:12] + ".txt"


def store_label(path, label):
    """Cap a stored label, spilling the full text to a note file beside the graph.

    Long labels cost context in every `memory show`;
    the marker keeps the full text one file read away.
    """
    if len(label) <= LABEL_LIMIT:
        return label
    name = note_name(label)
    marker = f" see notes/{name}"
    note = private_dir(path.parent / "notes") / name
    if not note.exists():
        write_text(note, label)
    return truncate_label(label, LABEL_LIMIT - len(marker)) + marker


def node_id(label):
    """Hash the label alone, so ids stay stable across memory roots and scopes."""
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


LINE_LIMIT = 4 * 1024 * 1024


LEGACY_LIMIT = 16 * 1024 * 1024


READ_BLOCK = 64 * 1024


def _valid_fact(record):
    return isinstance(record, dict) and all(
        isinstance(record.get(field), str) for field in ("subject", "relation", "object")
    )


def _append(path, record):
    if not _valid_fact(record):
        raise CaptainError(f"Cannot append memory at {path}: invalid fact record.")
    line = json.dumps(record, ensure_ascii=False, separators=(",", ":")).encode()
    if len(line) > LINE_LIMIT:
        raise CaptainError(f"Cannot append memory at {path}: a line exceeds {LINE_LIMIT} bytes.")
    payload = line + b"\n"
    flags = os.O_CREAT | os.O_RDWR | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        fd = os.open(path, flags, 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise CaptainError(f"Cannot append memory at {path}: not a regular file.")
            os.fchmod(fd, 0o600)
            if info.st_size and os.pread(fd, 1, info.st_size - 1) != b"\n":
                _, newline = _previous_line(fd, info.st_size)
                os.ftruncate(fd, newline + 1)
            if payload and os.write(fd, payload) != len(payload):
                raise OSError("short write")
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError as exc:
        raise CaptainError(f"Cannot append memory at {path}: {exc}") from exc


def _previous_line(fd, end):
    parts = []
    length = 0
    too_long = False
    position = end
    while position:
        start = max(0, position - READ_BLOCK)
        chunk = os.pread(fd, position - start, start)
        index = chunk.rfind(b"\n")
        piece = chunk[index + 1 :] if index >= 0 else chunk
        length += len(piece)
        if length <= LINE_LIMIT and not too_long:
            parts.append(piece)
        else:
            parts.clear()
            too_long = True
        if index >= 0:
            return (None if too_long else b"".join(reversed(parts))), start + index
        position = start
    return (None if too_long else b"".join(reversed(parts))), -1


def _newest(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise CaptainError(f"Cannot read memory at {path}: {exc}") from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise CaptainError(f"Cannot read memory at {path}: not a regular file.")
        if not info.st_size:
            return
        if os.pread(fd, 1, info.st_size - 1) == b"\n":
            end = info.st_size - 1
        else:
            _, end = _previous_line(fd, info.st_size)
        while end >= 0:
            line, end = _previous_line(fd, end)
            if not line:
                continue
            try:
                record = json.loads(line)
            except (RecursionError, UnicodeDecodeError, ValueError):
                continue
            if isinstance(record, dict):
                yield record
    except OSError as exc:
        raise CaptainError(f"Cannot read memory at {path}: {exc}") from exc
    finally:
        os.close(fd)


def _oldest(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise CaptainError(f"Cannot read memory at {path}: {exc}") from exc
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise CaptainError(f"Cannot read memory at {path}: not a regular file.")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            while line := stream.readline(LINE_LIMIT + 1):
                if not line.endswith(b"\n"):
                    while line and not line.endswith(b"\n"):
                        line = stream.readline(LINE_LIMIT + 1)
                    continue
                try:
                    record = json.loads(line)
                except (RecursionError, UnicodeDecodeError, ValueError):
                    continue
                if isinstance(record, dict):
                    yield record
    except OSError as exc:
        raise CaptainError(f"Cannot read memory at {path}: {exc}") from exc
    finally:
        os.close(fd)


def _read_legacy_graph(path, what):
    if not path.exists() and not path.is_symlink() and path.parent.parent == state_root():
        path = read_namespace(temp_root(), path.parent.name) / "graph.json"
    if path.is_symlink():
        raise CaptainError(f"Memory graph must not be a symlink: {path}")
    graph = read_graph(path, what, max_bytes=LEGACY_LIMIT)
    graph["nodes"] = [
        node
        for node in graph["nodes"]
        if isinstance(node, dict)
        and all(isinstance(node.get(field), str) for field in ("id", "label"))
        and isinstance(node.get("file_type", "memory"), str)
    ]
    graph["links"] = [
        link
        for link in graph["links"]
        if isinstance(link, dict)
        and all(isinstance(link.get(field), str) for field in ("source", "target", "relation"))
        and isinstance(link.get("key", ""), str)
        and isinstance(link.get("confidence", 1.0), (int, float))
        and not isinstance(link.get("confidence"), bool)
    ]
    return graph


def rows(path):
    seen = set()
    for record in _newest(path.with_name("memory.jsonl")):
        if not _valid_fact(record):
            continue
        triple = (record["subject"], record["relation"], record["object"])
        if triple not in seen:
            seen.add(triple)
            yield {
                "source": record["subject"],
                "target": record["object"],
                "key": record["relation"],
                "relation": record["relation"],
                "confidence": 1.0,
            }
    graph = _read_legacy_graph(path, "Memory")
    labels = {node["id"]: node["label"] for node in graph["nodes"]}
    for link in reversed(graph["links"]):
        row = {
            **link,
            "source": labels.get(link["source"]),
            "target": labels.get(link["target"]),
        }
        triple = (row["source"], row["relation"], row["target"])
        if triple not in seen:
            seen.add(triple)
            yield row


def add_memory(path, subject, relation, target):
    for text in (subject, relation, target):
        check_text(text, "memory value")
    with lock(path.with_suffix(".lock")):
        subject = store_label(path, subject)
        target = store_label(path, target)
        relation = store_label(path, relation)
        _append(
            path.with_name("memory.jsonl"),
            {"subject": subject, "relation": relation, "object": target},
        )


def repo_graph(project, *, session_id=None):
    """The committed, team-shared graph inside the checkout, beside .captain/settings.toml."""
    directory = checkout_root(project, session_id) / ".captain"
    path = directory / "graph.json"
    if directory.is_symlink() or path.is_symlink():
        raise CaptainError(f"Repo memory must not be a symlink: {path}")
    return path


# The one place the repo vocabulary is defined: relation -> (what it records, single).
# A single-valued relation holds one object per subject, so changing it is a supersede;
# the rest are sets a subject accumulates, where only the same triple collides.
REPO_RELATIONS = {
    "convention": ("a rule the code follows", False),
    "decided": ("an architectural decision", True),
    "method": ("how the team does something", False),
}


def check_repo_fact(subject, relation, target, rationale):
    """Fix the shape of a repo fact; the model still chooses its content."""
    if relation not in REPO_RELATIONS:
        allowed = ", ".join(f"{name} ({why})" for name, (why, _) in REPO_RELATIONS.items())
        raise CaptainError(f"Repo memory relation must be one of: {allowed}.")
    if not rationale or not rationale.strip():
        raise CaptainError("Repo memory needs --because '<why this holds>'.")
    for text in (subject, relation, target, rationale):
        check_text(text, "memory value")
        if len(text) > LABEL_LIMIT:
            raise CaptainError(
                f"Repo memory values are capped at {LABEL_LIMIT} characters; "
                "record the decision, not the transcript."
            )


def live_nodes(links, labels):
    """The endpoints of `links`, sorted by id, so the file is a pure function of the
    facts rather than of the order they were written or superseded in."""
    known = {node_id(label): label for label in labels}
    live = {link["source"] for link in links} | {link["target"] for link in links}
    return sorted(
        ({"id": key, "label": known[key], "file_type": "memory"} for key in live if key in known),
        key=lambda node: node["id"],
    )


def repo_edge(subject, relation, target, rationale):
    return {
        "source": node_id(subject),
        "target": node_id(target),
        "key": relation,
        "relation": relation,
        "rationale": rationale,
        "confidence": 1.0,
    }


def repo_match(graph, edge):
    """The link a write of `edge` would replace, or None; equal to it when already recorded."""
    single = REPO_RELATIONS[edge["relation"]][1]
    return next(
        (
            link
            for link in graph["links"]
            if link["source"] == edge["source"]
            and link.get("key") == edge["key"]
            and (single or link["target"] == edge["target"])
        ),
        None,
    )


def add_repo_memory(
    project, subject, relation, target, rationale, supersede=False, *, session_id=None
):
    """Upsert one curated fact into the committed graph. Explicit `--scope repo` only.

    Nothing here infers, extracts or summarises: the caller states the fact. Ids hash
    the label alone and rows are sorted, so the same facts always serialise to the same
    bytes and re-adding one is a no-op rather than a duplicate row. A fact already on
    record is never overwritten by the newer write; changing it is an explicit
    --supersede. The lock stays in the state root, so none is ever committed.
    """
    check_repo_fact(subject, relation, target, rationale)
    path = repo_graph(project, session_id=session_id)
    edge = repo_edge(subject, relation, target, rationale)
    with lock(state_storage(project) / "repo-graph.lock"):
        graph = read_repo_graph(project, session_id=session_id)
        existing = repo_match(graph, edge)
        if existing == edge:
            return False
        if existing is not None:
            if not supersede:
                raise CaptainError(
                    f"Repo memory already records {subject!r} {relation!r}; "
                    "pass --supersede to replace it."
                )
            graph["links"].remove(existing)
        graph["links"].append(edge)
        graph["links"].sort(key=lambda link: (link["source"], link["key"], link["target"]))
        labels = {node["label"] for node in graph["nodes"]} | {subject, target}
        graph["nodes"] = live_nodes(graph["links"], labels)
        path.parent.mkdir(parents=True, exist_ok=True)
        write_json(path, graph)
    return True


# Seeding reads only these sections, so `memory init` never depends on a model deciding
# which prose is a rule. A nested section inherits its parent's scope.
RULEBOOK_FILES = ("AGENTS.md", "CLAUDE.md")


RULEBOOK_SECTIONS = ("rules", "key facts", "conventions")


ATX_HEADING = re.compile(r"^(#{1,6})\s+(\S.*?)\s*$")


LABEL_HEADING = re.compile(r"^(\S.*?):$")


BULLET = re.compile(r"^[-*]\s+(\S.*?)\s*$")


def rulebook_path(project, source=None):
    if source:
        path = Path(source).expanduser()
        path = path if path.is_absolute() else project / path
        if not path.is_file():
            raise CaptainError(f"No rulebook to read at {path}.")
        return path
    for name in RULEBOOK_FILES:
        path = project / name
        if path.is_file():
            return path
    raise CaptainError(f"No {' or '.join(RULEBOOK_FILES)} at the project root; pass --from PATH.")


def rulebook_bullets(text):
    """Top-level bullets under a rulebook section, in file order, as (heading, bullet).

    A fixed parse, never an interpretation: an ATX heading or a `Key facts:` style label
    opens a section, a section is in scope when its own title is a rulebook one or an
    enclosing section's was, fenced code is skipped, and a bullet's wrapped continuation
    lines are folded back in so no rule is cut in half.
    """
    bullets = []
    sections = []  # (level, title, in_scope)
    open_bullet = None
    fenced = False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            fenced, open_bullet = not fenced, None
            continue
        if fenced:
            continue
        heading = ATX_HEADING.match(line)
        label = None if heading or BULLET.match(line) else LABEL_HEADING.match(line)
        if heading or label:
            level = len(heading.group(1)) if heading else (sections[-1][0] if sections else 0) + 1
            title = (heading or label).group(2 if heading else 1)
            while sections and sections[-1][0] >= level:
                sections.pop()
            inherited = bool(sections and sections[-1][2])
            sections.append((level, title, inherited or title.casefold() in RULEBOOK_SECTIONS))
            open_bullet = None
            continue
        bullet = BULLET.match(line)
        if bullet:
            open_bullet = None
            if sections and sections[-1][2]:
                bullets.append([sections[-1][1], bullet.group(1)])
                open_bullet = bullets[-1]
            continue
        if not line.strip():
            continue
        if open_bullet is not None and line[:1] in " \t":
            open_bullet[1] += " " + line.strip()
            continue
        open_bullet = None
    return bullets


def rulebook_facts(project, source=None):
    """The repo facts a rulebook proposes, as (edge, subject, relation, target, skipped).

    `skipped` carries why a bullet was rejected; it is never truncated to fit.
    """
    path = rulebook_path(project, source)
    try:
        origin = path.resolve().relative_to(project.resolve()).as_posix()
    except ValueError:
        origin = path.name  # a --from outside the checkout must not leak a machine path
    proposed = []
    for heading, bullet in rulebook_bullets(path.read_text(encoding="utf-8")):
        rationale = f"{origin} > {heading}"
        try:
            check_repo_fact(heading, "convention", bullet, rationale)
        except CaptainError as exc:
            proposed.append((None, heading, bullet, str(exc)))
            continue
        proposed.append(
            (repo_edge(heading, "convention", bullet, rationale), heading, bullet, None)
        )
    return path, origin, proposed


def init_repo_memory(project, source=None, apply=False, *, session_id=None):
    """Preview, or with --apply write, the repo facts the project rulebook states.

    Seeding reuses add_repo_memory, so ids, sorting, the field cap and idempotency are
    the same ones every repo write gets. It only ever adds: a bullet that would change a
    recorded fact is reported and left alone, never silently superseded.
    """
    checkout = checkout_root(project, session_id)
    path, origin, proposed = rulebook_facts(checkout, source)
    graph = read_repo_graph(project, session_id=session_id)
    added = recorded = 0
    lines = []
    for edge, heading, bullet, skipped in proposed:
        if skipped:
            # The opening words locate the bullet in the rulebook; the value itself is
            # never stored truncated, it is not stored at all.
            lines.append(f"! {heading} / {bullet[:60]}...: {skipped}")
            continue
        existing = repo_match(graph, edge)
        row = json.dumps([heading, "convention", bullet], ensure_ascii=False)
        if existing == edge:
            recorded += 1
            lines.append(f"= {row}")
        elif existing is not None:
            lines.append(f"! {heading}: already recorded with another rationale; left alone.")
        else:
            added += 1
            lines.append(f"+ {row}")
            if apply:
                add_repo_memory(
                    project, heading, "convention", bullet, edge["rationale"], session_id=session_id
                )
    skipped = len(proposed) - added - recorded
    verb = "Wrote" if apply else "Would write"
    print(f"{origin}: {verb} {added} fact(s), {recorded} already recorded, {skipped} skipped.")
    for line in lines:
        print(line)
    if not apply and added:
        target = repo_graph(project, session_id=session_id).relative_to(checkout).as_posix()
        print(f"Preview only. Re-run with --apply to write {target}.")


def read_graph(path, what, max_bytes=None):
    """Read a graph as-is, returning an empty graph when it is missing."""
    try:
        path.stat()
    except FileNotFoundError:
        return empty_graph()
    graph = read_json(path, max_bytes=max_bytes)
    if not (
        isinstance(graph, dict)
        and isinstance(graph.get("nodes"), list)
        and isinstance(graph.get("links"), list)
    ):
        raise CaptainError(f"{what} at {path} is not a graph; fix or remove it.")
    return graph


def read_repo_graph(project, *, session_id=None):
    """Read the committed graph as-is; never migrate a file the whole team shares."""
    if project is None:
        return empty_graph()
    return read_graph(repo_graph(project, session_id=session_id), "Repo memory")


def user_graph():
    """The cross-project preference graph, located without creating anything."""
    path = read_namespace(state_root(), USER_NAMESPACE) / "graph.json"
    if path.is_symlink():
        raise CaptainError(f"Memory graph must not be a symlink: {path}")
    return path


def read_user_graph():
    return read_graph(user_graph(), "User memory")


def user_rows(graph):
    """Every preference as [subject, relation, object]: the shape each launch carries."""
    return [list(row[1:]) for row in _scoped_rows(graph, "user")]


def user_match(graph, subject, relation):
    source = node_id(subject)
    return next(
        (
            link
            for link in graph["links"]
            if link["source"] == source and link.get("key") == relation
        ),
        None,
    )


def add_user_memory(subject, relation, target, supersede=False):
    """Upsert one cross-project captain preference. Explicit `--scope user` only.

    One value per subject and relation: the same triple is a no-op and another value
    needs --supersede. Every preference rides whole in every captain launch, so the
    total is capped here rather than cut there.
    """
    for text in (subject, relation, target):
        check_text(text, "memory value")
        if len(text) > LABEL_LIMIT:
            raise CaptainError(
                f"User memory values are capped at {LABEL_LIMIT} characters; "
                "record the preference, not the conversation."
            )
    edge = {
        "source": node_id(subject),
        "target": node_id(target),
        "key": relation,
        "relation": relation,
        "confidence": 1.0,
    }
    path = user_storage() / "graph.json"
    with lock(path.with_suffix(".lock")):
        graph = read_user_graph()
        existing = user_match(graph, subject, relation)
        if existing == edge:
            return False
        if existing is not None:
            if not supersede:
                raise CaptainError(
                    f"User memory already records {subject!r} {relation!r}; "
                    "pass --supersede to replace it."
                )
            graph["links"].remove(existing)
        graph["links"].append(edge)
        labels = {node["label"] for node in graph["nodes"]} | {subject, target}
        graph["nodes"] = live_nodes(graph["links"], labels)
        # Measured as the launch serialises it, so the cap is the context it costs.
        size = len(json.dumps(user_rows(graph)))
        # Half of launch.RECOVERY_CHARS, so the launch digest's cut never reaches them.
        limit = config.number("memory", "user_limit", kind=int, below=16_000)
        if size > limit:
            raise CaptainError(
                f"User memory would take {size} characters, over its {limit} limit; "
                "forget or shorten a preference, or raise [memory] user_limit."
            )
        write_json(path, graph)
    return True


def forget_user_memory(subject, relation):
    """Drop the preference recorded for subject and relation; False when there is none."""
    path = user_storage() / "graph.json"
    with lock(path.with_suffix(".lock")):
        graph = read_user_graph()
        existing = user_match(graph, subject, relation)
        if existing is None:
            return False
        graph["links"].remove(existing)
        graph["nodes"] = live_nodes(graph["links"], {node["label"] for node in graph["nodes"]})
        write_json(path, graph)
    return True


SHOW_LIMIT = 25


PROJECT_RESERVE = 5


REPO_RESERVE = 5


def _scoped_rows(graph, scope):
    labels = {node["id"]: node["label"] for node in graph["nodes"]}
    return [
        (scope, labels[link["source"]], link["relation"], labels[link["target"]])
        for link in reversed(graph["links"])
        if link["source"] in labels and link["target"] in labels
    ]


def scope_path(directory, project, name):
    if name == "repo":
        identifier = (
            directory.name if directory and (directory / "session.json").is_file() else None
        )
        return repo_graph(project, session_id=identifier)
    if name == "session":
        return directory / "graph.json"
    if project is not None:
        path = read_storage(state_root(), project) / "graph.json"
    else:
        path = state_root() / directory.parent.parent.name / "graph.json"
    if path.is_symlink():
        raise CaptainError(f"Memory graph must not be a symlink: {path}")
    return path


def _combined_graph(path, what):
    graph = _read_legacy_graph(path, what)
    node_ids = {node["id"] for node in graph["nodes"]}
    for record in _oldest(path.with_name("memory.jsonl")):
        if not _valid_fact(record):
            continue
        for label in (record["subject"], record["object"]):
            identifier = node_id(label)
            if identifier not in node_ids:
                graph["nodes"].append({"id": identifier, "label": label, "file_type": "memory"})
                node_ids.add(identifier)
        graph["links"].append(
            {
                "source": node_id(record["subject"]),
                "target": node_id(record["object"]),
                "key": record["relation"],
                "relation": record["relation"],
                "confidence": 1.0,
            }
        )
    return graph


def read_scoped_graphs(directory, project=None, scope=None):
    """Read requested scopes while leaving every legacy graph unchanged."""
    graphs = {}
    for name in (scope,) if scope else ("project", "session", "repo", "user"):
        if name == "repo":
            graphs[name] = read_repo_graph(
                project,
                session_id=(
                    directory.name if directory and (directory / "session.json").is_file() else None
                ),
            )
        elif name == "user":
            graphs[name] = read_user_graph()
        else:
            path = scope_path(directory, project, name)
            graphs[name] = _combined_graph(path, f"{name.title()} memory")
    return graphs


def _scope_rows(directory, project, name):
    if name in ("session", "project"):
        source = rows(scope_path(directory, project, name))
        for link in source:
            if link["source"] is None or link["target"] is None:
                continue
            yield (name, link["source"], link["relation"], link["target"])
        return
    if name == "repo":
        identifier = (
            directory.name if directory and (directory / "session.json").is_file() else None
        )
        graph = read_repo_graph(project, session_id=identifier)
    else:
        graph = read_user_graph()
    yield from _scoped_rows(graph, name)


def _display_row(row):
    scope, subject, relation, target = row
    return scope, truncate_label(subject), truncate_label(relation), truncate_label(target)


def show_memory(directory, show_all, project=None, scope=None):
    if scope:
        source = _scope_rows(directory, project, scope)
        selected = source if show_all else list(islice(source, SHOW_LIMIT))
    elif show_all:
        selected = (
            row
            for name in ("session", "project", "repo", "user")
            for row in _scope_rows(directory, project, name)
        )
    else:
        project_rows = list(islice(_scope_rows(directory, project, "project"), PROJECT_RESERVE))
        repo_rows = list(islice(_scope_rows(directory, project, "repo"), REPO_RESERVE))
        available = SHOW_LIMIT - len(project_rows) - len(repo_rows)
        session_rows = list(islice(_scope_rows(directory, project, "session"), available))
        user_rows = list(_scope_rows(directory, project, "user"))
        selected = session_rows + project_rows + repo_rows + user_rows
    print("Memory (subject, relation, object):")
    for row in selected:
        row_scope, subject, relation, target = _display_row(row)
        print(f"[{row_scope}] " + json.dumps([subject, relation, target], ensure_ascii=False))


def memory(args, pane, project):
    if args.memory_command in ("show", "path"):
        scope = getattr(args, "scope", None)
        directory = None
        if scope in (None, "session"):
            directory = read_session(project, args.session, pane).directory
        if args.memory_command == "path":
            if scope == "project":
                directory = read_storage(state_root(), project)
            elif scope == "repo":
                directory = repo_graph(project).parent
            elif scope == "user":
                directory = user_graph().parent
            print(directory)
        elif args.json:
            graph, seen = empty_graph(), set()
            for source in read_scoped_graphs(directory, project, scope).values():
                for node in source["nodes"]:
                    if node["id"] not in seen:
                        graph["nodes"].append(node)
                        seen.add(node["id"])
                graph["links"].extend(source["links"])
            raw = json.dumps(graph, ensure_ascii=False, indent=2) + "\n"
            print(
                f"captain: dumping the whole graph: {len(graph['nodes'])} nodes, "
                f"{len(graph['links'])} links, {len(raw.encode('utf-8'))} bytes.",
                file=sys.stderr,
            )
            print(raw, end="")
        else:
            show_memory(directory, args.all, project, scope)
        return
    if args.memory_command == "init":
        init_repo_memory(project, args.source, args.apply, session_id=args.session)
        return
    if args.memory_command == "prune":
        removed = prune_sessions(project, args.older_than, args.session)
        if not removed:
            print(f"No session memory older than {args.older_than} days to prune.")
        else:
            noun = "directory" if len(removed) == 1 else "directories"
            print(f"Pruned {len(removed)} session {noun}:")
            for directory in removed:
                print(f"  {directory}")
        return
    current = (
        read_session(project, args.session, pane)
        if args.memory_command == "query"
        else session(project, pane, args.session)
    )
    directory = current.directory
    if args.memory_command == "forget":
        forgotten = forget_user_memory(args.subject, args.relation)
        print("Forgot user memory." if forgotten else "User memory has no such preference.")
        return
    if args.memory_command == "add":
        if args.scope == "repo":
            written = add_repo_memory(
                project,
                args.subject,
                args.relation,
                args.target,
                args.because,
                args.supersede,
                session_id=args.session,
            )
            print("Saved repo memory." if written else "Repo memory already records that.")
            return
        if args.because:
            raise CaptainError("--because applies only to --scope repo.")
        if args.scope == "user":
            written = add_user_memory(args.subject, args.relation, args.target, args.supersede)
            print("Saved user memory." if written else "User memory already records that.")
            return
        if args.supersede:
            raise CaptainError("--supersede applies only to --scope repo or user.")
        base = state_storage(project) if args.scope == "project" else directory
        add_memory(base / "graph.json", args.subject, args.relation, args.target)
        print(f"Saved {args.scope} memory.")
    else:
        print("Memory (subject, relation, object):")
        for name in ("project", "session", "repo", "user"):
            for scoped_row in _scope_rows(directory, project, name):
                _, subject, relation, target = scoped_row
                if any(
                    args.question.casefold() in value.casefold()
                    for value in (subject, relation, target)
                ):
                    print(
                        f"[{name}] " + json.dumps([subject, relation, target], ensure_ascii=False)
                    )
