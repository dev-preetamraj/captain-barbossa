"""Incarnation-scoped native history ownership and conservative, retryable cleanup."""

import copy
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import time
import uuid
from contextlib import ExitStack, contextmanager
from pathlib import Path

from .. import lifetime
from ..foundation import processes, store
from ..foundation.runtime import CaptainError
from . import codex_history, pi_history, usage
from .history_manifest import plain, read_manifest
from .instructions import hook_command

_KEY = re.compile(r"[A-Za-z0-9_-]+")


def _grok_context():
    """Detect changed native context without persisting credentials from GROK_* variables."""
    environment = {
        key: value
        for key, value in os.environ.items()
        if key.startswith("GROK_") or key in {"HOME", "XDG_CONFIG_HOME"}
    }
    return hashlib.sha256(json.dumps(environment, sort_keys=True).encode()).hexdigest()


def _key(value):
    if not isinstance(value, str) or not _KEY.fullmatch(value):
        raise CaptainError("Invalid native-history identity.")
    return value


def _path(crew, incarnation=None):
    incarnation = incarnation or crew.record.get("incarnation_id")
    return (
        crew.session.directory.resolve()
        / "native-history"
        / (f"{_key(crew.crew_id)}-{_key(incarnation)}.json")
    )


def _anchor(path):
    path = plain(path)
    while not path.exists():
        path = path.parent
    info = path.stat()
    return {"path": str(path), "device": info.st_dev, "inode": info.st_ino}


def _validate(record):
    if Path(record["native_alias"]).resolve() != Path(record["native_root"]):
        raise CaptainError("Native history root alias was replaced.")
    for anchor in record["anchors"]:
        path = plain(anchor["path"])
        # A removed project directory is absence, not a replaced native root.
        if not path.exists() and path.is_relative_to(Path(record["native_root"]) / "projects"):
            continue
        # macOS can assign a new device number when the same volume remounts.
        if path.stat().st_ino != anchor["inode"]:
            raise CaptainError("Native history root was replaced.")
    plain(record["native_root"])


def prepare(crew, *, incarnation, project, background=False):
    """Persist ownership before launch; return only additive native flags and env."""
    if crew.crew_id.lower() == "captain":
        raise CaptainError("Native history policy is crew-only.")
    if crew.record.get("incarnation_id") != incarnation:
        raise CaptainError("Native history incarnation differs from the roster.")
    path = _path(crew, incarnation)
    plain(path)
    store.private_dir(path.parent)
    with store.lock(path.parent / "history.lock"):
        if path.exists():
            raise CaptainError("Native history incarnation already prepared.")
        provider = crew.record["provider"]
        launch = Path(crew.record.get("execution_root") or project).resolve()
        session_id = str(uuid.uuid4())
        root = {
            "claude": Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude")),
            "codex": Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")),
            "grok": Path(os.environ.get("GROK_HOME", Path.home() / ".grok")),
            "pi": path.parent / f"pi-{incarnation}",
        }.get(provider)
        if root is None:
            raise CaptainError(f"Unsupported native history provider: {provider}")
        alias = root.expanduser()
        # Claude and grok receive the caller's string, so a relative one is where they launch.
        alias = launch / alias if provider in {"claude", "grok"} else alias.absolute()
        root = plain(alias if provider == "pi" else alias.resolve())
        argv, env = [], {}
        if provider in {"claude", "grok"}:
            argv = ["--session-id", session_id]
            if provider == "claude":
                # Bookkeeping uses the resolved root; the native CLI sees only the caller's string.
                if "CLAUDE_CONFIG_DIR" in os.environ:
                    env["CLAUDE_CONFIG_DIR"] = os.environ["CLAUDE_CONFIG_DIR"]
            else:
                env.update(
                    {
                        key: os.environ[key]
                        for key in ("GROK_HOME", "HOME", "XDG_CONFIG_HOME")
                        if key in os.environ
                    }
                )
        elif provider == "codex":
            argv = ["-c", 'history.persistence="none"']
            env["CODEX_HOME"] = str(root)
        elif not background:
            store.private_dir(root)
            extension = path.with_suffix(".ts")
            store.write_text(
                extension,
                pi_history.extension(
                    root,
                    path.with_suffix(".pi.jsonl"),
                    incarnation,
                    (crew.record.get("plugins") or {}).get("denials", ()),
                    hook_command(
                        path.parent.parent / "events" / f"{crew.crew_id}-{incarnation}.jsonl"
                    ),
                ),
            )
            argv = [
                "--session-dir",
                str(root),
                "--session-id",
                session_id,
                "--extension",
                str(extension),
            ]
        record = {
            "crew_id": crew.crew_id,
            "incarnation_id": incarnation,
            "provider": provider,
            "project": str(Path(project).resolve()),
            "execution_root": str(crew.record.get("execution_root") or Path(project).resolve()),
            "worktree_id": crew.record.get("worktree_id"),
            "background": background,
            "history_policy": (
                "ephemeral"
                if background and provider == "codex"
                else "no-session"
                if background and provider == "pi"
                else "persisted"
            ),
            "native_root": str(root),
            "native_alias": str(alias),
            "anchors": [_anchor(root), _anchor(path.parent)],
            "session_ids": [] if provider == "codex" else [session_id],
            "transcripts": [],
            "deleted_ids": [],
            "state": "pending",
            "reason": "writer-running",
            "ambiguous": False,
            "observed": False,
            "events": str(path.parent.parent / "events" / f"{crew.crew_id}-{incarnation}.jsonl"),
            "binary": shutil.which(provider),
        }
        if provider == "codex" and not background:
            record["launch_marker"] = codex_history.marker(incarnation)
        if provider == "grok":
            record["grok_context"] = _grok_context()
            record["grok_environment"] = env
        store.write_json(path, record)
    return {"argv": argv, "env": env}


def _observe(record, event):
    if event.get("incarnation_id") != record["incarnation_id"]:
        return
    provider = record["provider"]
    if event.get("provider", provider) != provider:
        return
    kind = event.get("hook_event_name", event.get("type"))
    if kind not in {"SessionStart", "session_start"}:
        return
    session_id = event.get("session_id") or event.get("thread_id")
    try:
        session_id = str(uuid.UUID(session_id))
    except (ValueError, TypeError, AttributeError):
        record["ambiguous"] = True
        return
    if session_id not in record["session_ids"]:
        # /clear creates a fresh session; resume does not establish ownership.
        fresh_clear = provider == "claude" and event.get("source") == "clear"
        if not fresh_clear and provider != "pi" and (provider != "codex" or record["session_ids"]):
            record["ambiguous"] = True
            return
        if event.get("source") == "resume" or event.get("reason") == "resume":
            record["ambiguous"] = True
            return
        record["session_ids"].append(session_id)
    transcript = event.get("transcript_path")
    if transcript:
        transcript = _transcript(record, transcript, session_id)
        if transcript is None:
            record["ambiguous"] = True
            return
        root = Path(record["native_root"])
        if str(transcript) not in record["transcripts"]:
            record["transcripts"].append(str(transcript))
        anchored = {(anchor["path"], anchor["inode"]) for anchor in record["anchors"]}
        for directory in (root, transcript.parent):
            anchor = _anchor(directory)
            identity = (anchor["path"], anchor["inode"])
            if identity not in anchored:
                record["anchors"].append(anchor)
                anchored.add(identity)
    record["observed"] = True


def _transcript(record, transcript, session_id):
    """The pinned transcript path for session_id, or None when it is not plainly that."""
    if not isinstance(transcript, str) or not Path(transcript).is_absolute():
        return None
    provider = record["provider"]
    root = Path(record["native_root"])
    transcript = Path(transcript)
    alias = Path(record["native_alias"])
    if transcript.is_relative_to(alias):
        transcript = root / transcript.relative_to(alias)
    transcript = plain(transcript)
    valid = transcript.is_relative_to(root) and transcript.suffix == ".jsonl"
    if provider == "claude":
        valid = (
            valid
            and transcript.name == f"{session_id}.jsonl"
            and transcript.is_relative_to(root / "projects")
        )
    elif provider == "pi":
        valid = valid and transcript.parent == root and transcript.stem.endswith(session_id)
    elif provider == "codex":
        valid = (
            valid
            and transcript.is_relative_to(root / "sessions")
            and transcript.stem.endswith(session_id)
        )
    else:
        valid = False
    return transcript if valid else None


def observe(crew, event):
    """Accept only explicit native SessionStart identity tied to this incarnation."""
    if not crew.record.get("incarnation_id"):
        return
    path = _path(crew)
    if not path.exists():
        return
    with store.lock(path.parent / "history.lock"):
        # Malformed evidence raises before anything rewrites it.
        record = read_manifest(path)
        before = copy.deepcopy(record)
        try:
            _validate(record)
            _observe(record, event)
        except (CaptainError, OSError) as exc:
            record.update(ambiguous=True, state="partial", reason=str(exc))
        if record != before:
            store.write_json(path, record)


def _unlink(path):
    """Open every directory without following links, then unlink only a regular file."""
    path = plain(path)
    fd = os.open(path.anchor, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in path.parts[1:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        try:
            info = os.stat(path.name, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            return
        if not stat.S_ISREG(info.st_mode):
            raise CaptainError("Native transcript is not a regular file.")
        os.unlink(path.name, dir_fd=fd)
    except FileNotFoundError:
        return
    finally:
        os.close(fd)


def _grok_delete_argv(record, launch):
    argv = launch["argv"]
    # The caller already proved shutdown, including a lost owner or a previous boot.
    if launch.get("state") not in {"claimed", "exited"}:
        return None
    if len(record["session_ids"]) != 1 or not argv or argv[0] != record["binary"]:
        return None
    if record.get("grok_context") != _grok_context() or argv.count("--session-id") != 1:
        return None
    index = argv.index("--session-id")
    if argv[index + 1 : index + 2] != record["session_ids"]:
        return None
    forbidden = {"--resume", "--continue", "--fork", "-r", "-c"}
    if any(
        arg.split("=", 1)[0] in forbidden or arg.startswith("--session-id=") for arg in argv[1:]
    ):
        return None
    sockets = []
    for index, arg in enumerate(argv[1:], 1):
        if arg == "--leader-socket":
            sockets.append(argv[index + 1] if index + 1 < len(argv) else "")
        elif arg.startswith("--leader-socket="):
            sockets.append(arg.split("=", 1)[1])
    if len(sockets) > 1 or any(not socket or socket.startswith("-") for socket in sockets):
        return None
    command = [record["binary"], "sessions", "delete"]
    if sockets:
        command += ["--leader-socket", sockets[0]]
    return command + record["session_ids"]


@contextmanager
def _outside_history(locks, path):
    locks.close()
    try:
        yield
    finally:
        locks.enter_context(store.lock(path.parent / "history.lock"))


def _reload_cleanup(path, previous):
    record = read_manifest(path)
    if any(
        record[key] != previous[key]
        for key in (
            "crew_id",
            "incarnation_id",
            "provider",
            "native_root",
            "native_alias",
            "execution_root",
            "worktree_id",
            "binary",
        )
    ):
        raise CaptainError("Native history binding changed during cleanup.")
    _validate(record)
    return record


def _save_cleanup(path, record):
    previous = read_manifest(path)
    if record["provider"] == "codex" and record["state"] != "complete":
        record["guardian_coverage"] = {"state": "incomplete", "reason": record["reason"]}
    if previous["state"] == "complete" and record["state"] != "complete":
        record["guardian_coverage"] = {"state": "incomplete", "reason": record["reason"]}
        record.update(state="complete", reason=previous["reason"])
    store.write_json(path, record)


def cleanup(crew):
    """Freeze accounting before deletion; retain incomplete manifests for retry/pruning."""

    if crew.crew_id.lower() == "captain":
        return {"state": "unsupported", "reason": "captain-history-protected"}
    if not crew.record.get("incarnation_id"):
        return {"state": "unsupported", "reason": "no-ownership-manifest"}
    path = _path(crew)
    if not path.exists():
        return {"state": "unsupported", "reason": "no-ownership-manifest"}
    # A background retry must not make dismissal wait while holding crew.lock.
    with ExitStack() as owner:
        try:
            owner.enter_context(store.lock(path.with_suffix(".cleanup.lock"), timeout=0))
            locks = owner.enter_context(ExitStack())
            locks.enter_context(store.lock(path.parent / "history.lock", timeout=5))
        except CaptainError as exc:
            if isinstance(exc.__cause__, BlockingIOError):
                return {"state": "pending", "reason": "cleanup already in progress"}
            raise
        return _cleanup(crew, path, locks)


def _cleanup(crew, path, locks):
    with locks:
        try:
            record = read_manifest(path)
        except CaptainError as exc:
            # Retain the unreadable manifest untouched; it keeps pruning conservative.
            return {"state": "partial", "reason": str(exc)}
        if (record["crew_id"], record["incarnation_id"]) != (
            crew.crew_id,
            crew.record["incarnation_id"],
        ):
            return {"state": "partial", "reason": "manifest-identity-mismatch"}
        if record["state"] == "complete" and (
            record["provider"] != "codex"
            or record.get("guardian_coverage", {}).get("state") == "done"
            or record.get("reason") in {"native-no-history", "native-never-launched"}
        ):
            return record
        # Only the native process writes history; an escaped descendant does not block it.
        with _outside_history(locks, path):
            verdict = lifetime.check(
                crew.session,
                record["incarnation_id"],
                crew_id=record["crew_id"],
                incarnation_id=record["incarnation_id"],
                root=record["execution_root"],
                worktree=record["worktree_id"] or None,
                closure=False,
                scope="native",
            )
        try:
            record = _reload_cleanup(path, record)
            if not verdict.ok:
                record.update(state="pending", reason=verdict.reason)
                _save_cleanup(path, record)
                return record
            if verdict.reason == "never-launched" and not record["observed"]:
                record.update(
                    state="complete", reason="native-never-launched", codex_cleanup_version=1
                )
                store.write_json(path, record)
                return record
            no_history = False
            coverage_error = None
            grok_command = None
            if record["provider"] == "grok":
                launch = lifetime.read(crew.session, record["incarnation_id"])
                grok_command = _grok_delete_argv(record, launch)
                if not grok_command:
                    record.update(
                        state="pending", reason="initial-native-session-provenance-unverified"
                    )
                    store.write_json(path, record)
                    return record
            policy = record.get(
                "history_policy", {"codex": "ephemeral", "pi": "no-session"}.get(record["provider"])
            )
            if record["background"] and policy in {"ephemeral", "no-session"}:
                launch = lifetime.read(crew.session, record["incarnation_id"])
                argv = launch["argv"]
                no_history = (
                    record["provider"] == "codex"
                    and policy == "ephemeral"
                    and argv[1:2] == ["exec"]
                    and "--ephemeral" in argv[2:-1]
                ) or (
                    record["provider"] == "pi"
                    and policy == "no-session"
                    and "--no-session" in argv[1:-1]
                )
                if not no_history:
                    record.update(state="pending", reason="no-history-launch-policy-unverified")
                    _save_cleanup(path, record)
                    return record
                record["history_policy"] = policy
            if record["provider"] in {"claude", "pi"} and not no_history:
                with _outside_history(locks, path):
                    journal = (
                        path.with_suffix(".pi.jsonl")
                        if record["provider"] == "pi"
                        else Path(record["events"])
                    )
                    events = list(usage.journal(journal))
                    transcripts = _owned_transcripts(record)
                record = _reload_cleanup(path, record)
                for event in events:
                    _observe(record, event)
                for identity, transcript in transcripts:
                    _observe(
                        record,
                        {
                            "incarnation_id": record["incarnation_id"],
                            "hook_event_name": "SessionStart",
                            "session_id": identity,
                            "transcript_path": str(transcript),
                        },
                    )
            if record["provider"] == "codex" and not no_history:
                started, events, launch, rollouts, skipped = None, [], {}, {}, 1
                evidence_error = None
                with _outside_history(locks, path):
                    try:
                        events = codex_history.crew_events(record)
                        started = codex_history.protocol_start(crew.session, record)
                        launch = lifetime.read(crew.session, record["incarnation_id"])
                    except (
                        CaptainError,
                        OSError,
                        ValueError,
                        TypeError,
                        AttributeError,
                        subprocess.SubprocessError,
                    ) as exc:
                        evidence_error = str(exc)
                    try:
                        rollouts, skipped = codex_history.inventory(record)
                        if skipped:
                            coverage_error = f"{skipped} unusable rollout(s) skipped"
                    except (
                        CaptainError,
                        OSError,
                        ValueError,
                        TypeError,
                        AttributeError,
                        subprocess.SubprocessError,
                    ) as exc:
                        coverage_error = str(exc)
                record = _reload_cleanup(path, record)
                for event in events:
                    _observe(record, event)
                if started is not None:
                    _observe(record, started)
                # Failed evidence or incomplete scans cannot establish a new root.
                codex_history.recover(
                    record,
                    launch if not evidence_error and (record["observed"] or not skipped) else {},
                    events,
                    rollouts,
                )
                guardians = []
                for identity in record.get("guardian_parents", {}):
                    if identity in rollouts:
                        guardians.append(identity)
                    elif not skipped and identity not in record["deleted_ids"]:
                        record["deleted_ids"].append(identity)
                coverage_error = coverage_error or evidence_error
                # Persist parent proof before releasing the lock for native deletion.
                _save_cleanup(path, record)
            if (
                not record["observed"]
                and not no_history
                and not grok_command
                and record["provider"] not in {"claude", "pi"}
            ):
                record.update(
                    state="pending",
                    reason=f"codex-history-evidence-pending: {coverage_error}"
                    if coverage_error
                    else "native-identity-unobserved",
                )
                _save_cleanup(path, record)
                return record
            counted = record["transcripts"] + record.get("usage_transcripts", [])
            for transcript in counted:
                plain(transcript)
            plain(Path(record["events"]).with_suffix(".usage.json"))
            _save_cleanup(path, record)
            with _outside_history(locks, path):
                saved_usage = usage.freeze(
                    record["events"],
                    record["incarnation_id"],
                    provider=record["provider"],
                    transcripts=counted,
                    native_root=record["native_root"],
                )
            record = _reload_cleanup(path, record)
            record["accounting"] = "saved" if saved_usage is not None else "unknown"
            _save_cleanup(path, record)
            if record["ambiguous"]:
                record.update(state="partial", reason="ambiguous-native-identity")
            elif no_history:
                record.update(
                    state="partial" if record["transcripts"] else "complete",
                    reason="no-history-transcript-observed"
                    if record["transcripts"]
                    else "native-no-history",
                )
            elif grok_command:
                session_id = record["session_ids"][0]
                if session_id not in record["deleted_ids"]:
                    with _outside_history(locks, path):
                        result = processes.capture(
                            record["execution_root"],
                            grok_command,
                            timeout=30,
                            env={**os.environ, **record["grok_environment"]},
                        )
                    record = _reload_cleanup(path, record)
                    if result.returncode:
                        record.update(state="pending", reason="native-delete-result-unconfirmed")
                        store.write_json(path, record)
                        return record
                    record["deleted_ids"].append(session_id)
                record.update(
                    state="complete",
                    reason="native-delete-succeeded",
                    conversation_cleanup="native-reported-success",
                    remaining_artifacts={},
                    cleanup_scope="recorded-local-session-ids",
                )
            elif record["provider"] == "codex":
                if not record["binary"]:
                    raise CaptainError("Native Codex executable unavailable.")
                _save_cleanup(path, record)
                deadline = time.monotonic() + 30
                for session_id in [*guardians, *record["session_ids"]]:
                    record = _reload_cleanup(path, record)
                    if record["ambiguous"]:
                        raise CaptainError("ambiguous-native-identity")
                    if session_id in record["deleted_ids"]:
                        continue
                    guardian = session_id in guardians
                    remaining = deadline - time.monotonic() if guardian else 30
                    if remaining <= 0:
                        coverage_error = coverage_error or "guardian-delete-budget-exhausted"
                        continue
                    _save_cleanup(path, record)
                    error = None
                    with _outside_history(locks, path):
                        try:
                            result = processes.capture(
                                None,
                                [record["binary"], "delete", session_id, "--force"],
                                timeout=remaining,
                                env={**os.environ, "CODEX_HOME": record["native_root"]},
                            )
                            if result.returncode:
                                error = CaptainError(
                                    "Native Codex deletion failed; retry required."
                                )
                        except (CaptainError, OSError, subprocess.SubprocessError) as exc:
                            error = exc
                    record = _reload_cleanup(path, record)
                    if error:
                        if not guardian:
                            raise error
                        coverage_error = coverage_error or str(error)
                    else:
                        record["deleted_ids"].append(session_id)
                    _save_cleanup(path, record)
                if record["ambiguous"]:
                    raise CaptainError("ambiguous-native-identity")
                record["guardian_coverage"] = {
                    "state": "incomplete" if coverage_error else "done",
                    "reason": coverage_error or "verified-guardians-removed",
                }
                record.update(
                    state="complete", reason="native-delete-succeeded", codex_cleanup_version=1
                )
            elif record["provider"] in {"claude", "pi"}:
                with _outside_history(locks, path):
                    outcome = _cleanup_files(record)
                record = _reload_cleanup(path, record)
                record.update(outcome)
            else:
                record.update(
                    state="unsupported", reason="native-root-and-fork-coverage-unverified"
                )
        except (CaptainError, OSError) as exc:
            if isinstance(exc.__cause__, subprocess.TimeoutExpired):
                record.update(state="pending", reason="native-delete-timeout-unconfirmed")
            else:
                record.update(state="partial", reason=str(exc))
        _save_cleanup(path, record)
        return record


def _owned_transcripts(record):
    """Recover paths only for UUIDs already reserved or observed for this incarnation."""
    root = plain(record["native_root"])
    matches = []
    for identity in record["session_ids"]:
        if str(uuid.UUID(identity)) != identity:
            raise CaptainError("Invalid native session UUID.")
        candidates = (
            root.glob(f"projects/*/{identity}.jsonl")
            if record["provider"] == "claude"
            else root.glob(f"*{identity}.jsonl")
        )
        for candidate in candidates:
            transcript = _transcript(record, str(candidate), identity)
            if transcript is not None:
                matches.append((identity, transcript))
    return matches


def _remove_tree(path):
    """Remove one UUID-owned directory through no-follow parent descriptors."""
    path = plain(path)
    if not shutil.rmtree.avoids_symlink_attacks:
        raise CaptainError("Safe native sidecar removal unavailable.")
    fd = os.open(path.anchor, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in path.parts[1:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        shutil.rmtree(path.name, dir_fd=fd)
    except FileNotFoundError:
        if path.exists():
            raise
    finally:
        os.close(fd)


def _cleanup_files(record):
    for transcript in record["transcripts"]:
        if not any(_transcript(record, transcript, identity) for identity in record["session_ids"]):
            raise CaptainError("Transcript is not bound to an owned native session.")
    for transcript in record["transcripts"]:
        _unlink(transcript)
    if record["provider"] == "pi":
        remaining = list(plain(record["native_root"]).iterdir())
        return {
            "state": "partial" if remaining else "complete",
            "reason": "unobserved-files" if remaining else "exclusive-sessions-removed",
        }
    root = Path(record["native_root"])
    for identity in record["session_ids"]:
        if str(uuid.UUID(identity)) != identity:
            raise CaptainError("Invalid native session UUID.")
        for directory in ("file-history", "session-env", "tasks"):
            _remove_tree(root / directory / identity)
        _unlink(root / "debug" / f"{identity}.txt")
        for todo in (root / "todos").glob(f"{identity}-agent-*.json"):
            _unlink(todo)
        # The transcript may already be gone from an earlier cleanup pass.
        for sidecar in (root / "projects").glob(f"*/{identity}"):
            _remove_tree(sidecar)
    # Even same-length pwrite races a native in-place rewrite. No public lock contract.
    recall = root / "history.jsonl"
    return {
        "state": "complete",
        "reason": "session-files-removed",
        "conversation_cleanup": "removed",
        "deleted_ids": list(record["session_ids"]),
        "remaining_artifacts": {
            "shared_prompt_recall": str(recall) if recall.exists() else None,
            "shared_prompt_recall_status": "retained-not-rewritten",
        },
    }


def pending(session_directory):
    """Include every retained incarnation, not only the current roster."""
    directory = Path(session_directory).resolve() / "native-history"
    try:
        plain(directory)
        return any(read_manifest(path)["state"] != "complete" for path in directory.glob("*.json"))
    except (CaptainError, OSError, TypeError):
        return True
