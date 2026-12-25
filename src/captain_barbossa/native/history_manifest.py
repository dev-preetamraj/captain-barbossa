"""The native-history manifest: a bounded, validated record of one crew incarnation's native sessions."""

import uuid
from pathlib import Path

from ..foundation import store
from ..foundation.runtime import CaptainError

MANIFEST_BYTES = 1 << 20


def plain(path):
    path = Path(path).absolute()
    if ".." in path.parts:
        raise CaptainError("Native history path contains parent traversal.")
    for part in (*reversed(path.parents), path):
        if part.is_symlink():
            raise CaptainError(f"Native history path is a symlink: {part}")
    return path


def strings(value):
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def read_manifest(path):
    """Bounded regular-file read; any unexpected shape is unusable evidence."""
    record = store.read_json(plain(path), max_bytes=MANIFEST_BYTES)
    keys = ("crew_id", "incarnation_id", "provider", "project", "execution_root")
    keys += ("native_root", "native_alias", "events", "state", "reason")
    if not (
        isinstance(record, dict)
        and all(isinstance(record.get(key), str) for key in keys)
        and all(
            isinstance(record.get(key), bool) for key in ("background", "ambiguous", "observed")
        )
        and all(strings(record.get(key)) for key in ("session_ids", "transcripts", "deleted_ids"))
        and strings(record.get("usage_transcripts", []))
        and all(
            record.get(key) is None or isinstance(record[key], str)
            for key in ("worktree_id", "binary", "history_policy", "grok_context", "launch_marker")
        )
        and isinstance(record.get("grok_environment", {}), dict)
        and all(isinstance(value, str) for value in record.get("grok_environment", {}).values())
        and isinstance(record.get("anchors"), list)
        and all(
            isinstance(anchor, dict)
            and isinstance(anchor.get("path"), str)
            and type(anchor.get("device")) is int
            and type(anchor.get("inode")) is int
            for anchor in record["anchors"]
        )
    ):
        raise CaptainError(f"Native history manifest is malformed: {path}")
    coverage = record.get("guardian_coverage")
    if "guardian_coverage" in record and not (
        isinstance(coverage, dict)
        and coverage.get("state") in ("done", "incomplete")
        and isinstance(coverage.get("reason"), str)
    ):
        raise CaptainError(f"Native guardian coverage is malformed: {path}")
    parents = record.get("guardian_parents", {})
    if not isinstance(parents, dict) or any(
        not isinstance(child, str)
        or parent not in record["session_ids"]
        or child in record["session_ids"]
        for child, parent in parents.items()
    ):
        raise CaptainError(f"Native guardian ownership is malformed: {path}")
    try:
        identities = list(parents)
        if record["provider"] == "codex":
            identities += record["session_ids"] + record["deleted_ids"]
        for identity in identities:
            if str(uuid.UUID(identity)) != identity:
                raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise CaptainError(f"Native deletion identity is malformed: {path}") from None
    return record
