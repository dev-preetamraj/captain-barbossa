"""Versioned panel data for desktop renderers."""

import json
import subprocess
import time
from dataclasses import asdict
from pathlib import PurePosixPath

from ..foundation import checkout_identity, hosts
from ..foundation.runtime import CaptainError
from ..foundation.sessions import Session, read_session
from ..foundation.store import read_json
from . import panel_changes, panel_diff, panel_notes, panel_state, viewer

SCHEMA_VERSION = 1


class RequestError(CaptainError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _selected(session, name, incarnation):
    meta = read_json(session.meta_path)
    roster = meta.get("crew", {}) if isinstance(meta, dict) else {}
    if not isinstance(roster, dict):
        raise RequestError("identity_mismatch", "The crew roster is unavailable.")
    matches = [
        (key, record)
        for key, record in roster.items()
        if isinstance(record, dict) and name in (key, record.get("name"))
    ]
    if len(matches) != 1:
        raise RequestError("identity_mismatch", "The selected crew no longer resolves uniquely.")
    key, record = matches[0]
    if not incarnation or record.get("incarnation_id") != incarnation:
        raise RequestError("identity_mismatch", "The selected crew incarnation changed.")
    if record.get("status") == "dismissed":
        raise RequestError("identity_mismatch", "The selected crew was dismissed.")
    return Session(session.directory, meta), key, record


def _unchanged(session, name, incarnation, record):
    _, _, current = _selected(session, name, incarnation)
    if any(current.get(key) != record.get(key) for key in ("host", "execution")):
        raise RequestError("identity_mismatch", "The selected crew binding changed.")


def report(session, name, incarnation):
    selected, key, record = _selected(session, name, incarnation)
    if record.get("execution") != "background":
        raise RequestError("invalid_request", "Reports require a background crew.")
    text = viewer.report(selected, key)
    _unchanged(session, name, incarnation, record)
    return {"name": name, "incarnation_id": incarnation, "text": text}


def terminal(session, name, incarnation):
    _, _, record = _selected(session, name, incarnation)
    try:
        host, saved = hosts.restore(record)
        if host.name != "herdr-app" or record.get("execution") == "background":
            raise CaptainError("The selected crew has no app terminal.")
        actual, _ = host.checked(saved, live=True)
    except (CaptainError, OSError, ValueError, TypeError) as exc:
        raise RequestError("identity_mismatch", str(exc)) from exc
    _unchanged(session, name, incarnation, record)
    return {
        "name": name,
        "incarnation_id": incarnation,
        "terminal": {
            **hosts.binding(host, actual),
            "placement": "paneless" if actual.pane is None else "pane",
        },
    }


def captain(session):
    """Verify the saved captain binding afresh, including concurrent resume."""
    try:
        meta = read_json(session.meta_path)
        launch = read_json(session.directory / "captain.json")
        if not isinstance(meta, dict) or not isinstance(launch, dict):
            raise CaptainError("The captain binding is unavailable.")
        if not launch.get("generation") or launch.get("host") != meta.get("host"):
            raise CaptainError("The captain launch binding changed.")
        host, saved = hosts.restore(launch)
        if host.name != "herdr-app":
            raise CaptainError("The captain has no app terminal.")
        actual, _ = host.checked(saved, live=True)
        current = read_json(session.directory / "captain.json")
        current_meta = read_json(session.meta_path)
        if (
            not isinstance(current, dict)
            or not isinstance(current_meta, dict)
            or current.get("generation") != launch.get("generation")
            or current.get("host") != launch.get("host")
            or current_meta.get("host") != meta.get("host")
        ):
            raise CaptainError("The captain launch binding changed.")
    except (CaptainError, OSError, ValueError, TypeError) as exc:
        raise RequestError("identity_mismatch", str(exc)) from exc
    return {"terminal": hosts.binding(host, actual)}


def changes(project):
    data = panel_state.project_changes(project)
    return {**data, "changes": [asdict(change) for change in data["changes"]]}


def diff(session, path, width, *, project=None):
    if not 20 <= width <= 500:
        raise RequestError("invalid_request", "Diff width must be between 20 and 500 cells.")
    if not path or PurePosixPath(path).is_absolute() or ".." in path.split("/"):
        raise RequestError("invalid_request", "Select a relative changed-file path.")
    if session is not None:
        snapshot = panel_state.snapshot(session)
        error, files = snapshot.git_error, snapshot.changes
    else:
        data = panel_state.project_changes(project)
        error, files = data["git_error"], data["changes"]
    if error:
        raise CaptainError(error)
    change = next((change for change in files if change.path == path), None)
    if change is None:
        raise RequestError("invalid_request", "The selected path is not in the changed-file list.")
    reader = panel_state.diff if session is not None else panel_state.project_diff
    text, truncated = reader(
        session if session is not None else project,
        path,
        untracked=change.status == panel_changes.UNTRACKED,
    )
    rows = panel_diff.rows(panel_diff.parse(text, truncated), path, width)
    return {
        "path": path,
        "width": width,
        "truncated": truncated,
        "rows": [asdict(row) for row in rows],
    }


def run(args, project=None, *, resolve_project=None):
    envelope = {
        "schema_version": SCHEMA_VERSION,
        "kind": args.panel_data_command,
        "generated_at": time.time(),
        "session_id": args.session,
        "project_path": None,
        "checkout_path": None,
        "ok": False,
        "data": None,
        "error": None,
    }
    try:
        if resolve_project is not None:
            project = resolve_project()
        session = None
        if args.session:
            session = read_session(project, args.session)
            project = checkout_identity.resolve(session.meta)
            envelope["project_path"] = str(checkout_identity.canonical(session.meta["project"]))
        elif args.panel_data_command not in ("changes", "diff"):
            raise RequestError("invalid_request", "Select a session with --session ID.")
        else:
            envelope["project_path"] = str(project)
        envelope["checkout_path"] = str(project)
        if args.panel_data_command == "snapshot":
            data = asdict(panel_state.snapshot(session))
        elif args.panel_data_command == "report":
            data = report(session, args.crew, args.incarnation)
        elif args.panel_data_command == "terminal":
            data = terminal(session, args.crew, args.incarnation)
        elif args.panel_data_command == "captain":
            data = captain(session)
        elif args.panel_data_command == "changes":
            data = changes(project)
        elif args.panel_data_command == "note":
            data = panel_notes.take(session)
        else:
            data = diff(session, args.path, args.width, project=project)
        envelope.update(ok=True, data=data)
    except (CaptainError, OSError, ValueError, TypeError, subprocess.SubprocessError) as exc:
        envelope["error"] = {
            "code": exc.code if isinstance(exc, RequestError) else "unavailable",
            "message": str(exc),
        }
    print(json.dumps(envelope, ensure_ascii=True, allow_nan=False))
    return 0 if envelope["ok"] else 1
