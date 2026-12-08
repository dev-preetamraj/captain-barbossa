"""Project-owned captain checkouts, separate from incarnation-owned crew worktrees."""

import fcntl
import os
import re
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from ..foundation import checkout_identity, store
from ..foundation.runtime import CaptainError
from .worktrees import durable, git, plain_path, validate_id, validate_repository

PHASES = {"reserved", "created", "launched", "failed", "removing", "removed"}


def directory(project):
    return plain_path(store.read_storage(store.state_root(), project) / "captain-checkouts")


def record_path(project, identifier):
    return directory(project) / f"{validate_id(identifier)}.json"


def read(project, identifier):
    record = store.read_json(record_path(project, identifier), max_bytes=65536)
    if (
        not isinstance(record, dict)
        or record.get("schema") != 1
        or record.get("id") != identifier
        or record.get("project") != str(Path(project).resolve())
        or record.get("phase") not in PHASES
    ):
        raise CaptainError("Invalid captain checkout registration.")
    validate_id(record.get("creator_session"))
    validate_id(record.get("generation"))
    return record


def inventory(project):
    """Read the registry without creating state or requiring a surviving checkout."""
    root = directory(project)
    return [read(project, path.stem) for path in sorted(root.glob("*.json"))]


def referenced(meta, records):
    identifier = meta.get("captain_checkout")
    if identifier and not any(record["id"] == identifier for record in records):
        return True  # A missing registration is not proof that its checkout was removed.
    binding = meta.get("checkout") or {}
    return any(
        (record["phase"] != "removed" or record.get("removal_request"))
        and (
            record["creator_session"] == meta.get("id")
            or record["id"] == meta.get("captain_checkout")
            or record["path"] == binding.get("path")
        )
        for record in records
    )


@contextmanager
def directory_lease(session_directory):
    """Lock even a reserved session, before its first metadata is published.

    A fork-inherited, exec-closed flock belongs to the launcher and exit watcher.
    """
    path = session_directory / "captain-launch.lock"
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise CaptainError("This captain session is still running or resuming.") from exc
        yield fd
    finally:
        os.close(fd)


def update(project, identifier, generation, *, preserve_launched=False, **changes):
    with store.lock(directory(project) / "registry.lock"):
        record = read(project, identifier)
        if record["generation"] != generation:
            raise CaptainError("Stale captain checkout launch generation.")
        if preserve_launched and record["phase"] == "launched":
            changes.pop("phase", None)
        record.update(changes)
        durable(record_path(project, identifier), record)
        return record


def validate(record, *, branch=True):
    root = plain_path(record["path"])
    if (
        checkout_identity.resolve({"project": record["project"], "checkout": record["binding"]})
        != root
    ):
        raise CaptainError("Captain checkout identity mismatch.")
    if branch:
        actual = git(root, "symbolic-ref", "--quiet", "HEAD").decode().strip()
        if actual != f"refs/heads/{record['branch']}":
            raise CaptainError("Captain checkout branch changed before launch.")
    return root


def _destination(project, name, identifier, location):
    label = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip(".-")[:48] or "checkout"
    path = (
        Path(location).expanduser().absolute()
        if location
        else (project.parent / f"{project.name}.worktrees" / f"{label}-{identifier}")
    )
    plain_path(path)
    if path.is_relative_to(project) or project.is_relative_to(path):
        raise CaptainError("Captain checkout location must be outside the project.")
    if path.exists():
        raise CaptainError(f"Captain checkout location is occupied: {path}")
    ancestor = path.parent
    while not ancestor.exists():
        ancestor = ancestor.parent
    if not ancestor.is_dir() or not os.access(ancestor, os.W_OK | os.X_OK):
        raise CaptainError("Checkout parent is not writable; choose --worktree-path PATH.")
    return path


def create(project, name, base=None, location=None):
    """Resolve all input before Git mutation; journal intent before the one add -b."""
    project = plain_path(project)
    validate_repository(project)
    if not isinstance(name, str) or not name or name.startswith("-") or len(name) > 200:
        raise CaptainError("Provide a valid new branch name for --worktree.")
    git(project, "check-ref-format", f"refs/heads/{name}")
    if base is not None and (not base or base.startswith("-") or "\x00" in base):
        raise CaptainError("Provide a valid --base REF.")
    base_ref = base or "refs/heads/main"
    try:
        oid = git(project, "rev-parse", "--verify", "--end-of-options", f"{base_ref}^{{commit}}")
    except CaptainError as exc:
        raise CaptainError(
            f"Cannot resolve base {base_ref}; choose an existing local --base REF."
        ) from exc
    oid = oid.decode().strip()
    identifier = uuid4().hex
    destination = _destination(project, name, identifier, location)
    store.state_storage(project)
    records = directory(project)
    store.private_dir(records)
    with (
        store.lock(records / "registry.lock"),
        store.lock(store.state_storage(project) / "git.lock"),
    ):
        for path in records.glob("*.json"):
            other = read(project, path.stem)
            if other["phase"] != "removed" and (
                other["branch"] == name or other["path"] == str(destination)
            ):
                raise CaptainError(
                    "Captain checkout is already reserved or retained; creation is not retried."
                )
        branches = (
            git(project, "for-each-ref", "--format=%(refname)", "refs/heads").decode().splitlines()
        )
        if f"refs/heads/{name}" in branches:
            raise CaptainError(f"Branch already exists: {name}")
        _destination(project, name, identifier, location)
        record = {
            "schema": 1,
            "id": identifier,
            "project": str(project),
            "path": str(destination),
            "branch": name,
            "base_ref": base_ref,
            "base_oid": oid,
            "creator_session": uuid4().hex,
            "generation": uuid4().hex,
            "workspace_id": None,
            "tab_id": None,
            "pane_id": None,
            "terminal_id": None,
            "endpoint": None,
            "binding": None,
            "phase": "reserved",
            "failure_reason": None,
        }
        durable(record_path(project, identifier), record)
        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            plain_path(destination)
            if destination.exists():
                raise CaptainError(f"Captain checkout location became occupied: {destination}")
            validate_repository(project)
            # Shared hardened policy: no hooks, inherited Git env, user config or drivers.
            git(project, "worktree", "add", "-b", name, destination, oid)
            record["binding"] = checkout_identity.bind(destination)
            validate(record)
            record["phase"] = "created"
        except BaseException as exc:
            record.update(phase="failed", failure_reason=str(exc) or type(exc).__name__)
            durable(record_path(project, identifier), record)
            raise
        durable(record_path(project, identifier), record)
        return record
