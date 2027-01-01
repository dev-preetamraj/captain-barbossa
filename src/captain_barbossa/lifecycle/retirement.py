"""Retire crew incarnations: stop their managed writers, then clean or keep their worktrees and results."""

import hashlib
import json
import time
from pathlib import Path

from .. import lifetime
from ..checkout import results, worktrees
from ..coordination import background, background_state, protocol, protocol_owner
from ..coordination.crew import Crew
from ..foundation import config, crew_server, hosts, store
from ..foundation.runtime import HERDR_ERRORS, CaptainError
from ..native import native_history
from ..native.history_manifest import plain, read_manifest


def owner_stop_timeout():
    """Seconds a protocol owner gets to stop its group (TERM, then KILL) and drain it."""
    return (
        config.number("lifetime", "terminate_timeout")
        + 2 * config.number("lifetime", "shutdown_timeout")
        + 5
    )


def _retry_fingerprint(record, launch):
    return hashlib.sha256(json.dumps([record, launch], sort_keys=True).encode()).hexdigest()


def _retry_deferred(path, record, launch):
    try:
        receipt = store.read_json(plain(path.with_suffix(".retry")), max_bytes=4096)
        elapsed = time.time() - receipt["attempted"]
        return receipt["fingerprint"] == _retry_fingerprint(record, launch) and 0 <= elapsed < 86400
    except (CaptainError, OSError, KeyError, TypeError, ValueError):
        return False


def retry_history(session, crew_id=None, *, automatic=False):
    """Retry stopped incarnations without touching terminals or revoking live launches."""
    outcomes = []
    directory = plain(session.directory / "native-history")
    for path in sorted(directory.glob("*.json")):
        try:
            record = read_manifest(path)
            name, incarnation = record["crew_id"], record["incarnation_id"]
            if name.lower() == "captain" or (crew_id is not None and name != crew_id):
                continue
            current = session.meta.get("crew", {}).get(name, {})
            current_active = (
                current.get("incarnation_id") == incarnation
                and current.get("status") != "dismissed"
            )
            crew = Crew(name, {"incarnation_id": incarnation}, session)
            if native_history._path(crew) != path:
                raise CaptainError("Native history manifest filename differs from its identity.")
            launch = lifetime.read(session, incarnation)
            if (
                launch["crew_id"],
                launch["incarnation_id"],
                launch["root"],
                launch["worktree_id"],
            ) != (name, incarnation, record["execution_root"], record["worktree_id"]):
                raise CaptainError("Native history lifetime identity differs from its manifest.")
            if automatic and _retry_deferred(path, record, launch):
                continue
            if current_active and (
                launch["state"] == "prepared"
                or not lifetime.check(
                    session,
                    incarnation,
                    crew_id=name,
                    incarnation_id=incarnation,
                    root=record["execution_root"],
                    worktree=record["worktree_id"] or None,
                    closure=False,
                    scope="native",
                    require_revoked=False,
                ).ok
            ):
                continue
            if not launch["revoked"]:
                lifetime.revoke(session, incarnation)
            outcome = native_history.cleanup(crew)
            outcomes.append(outcome)
            if automatic and (
                outcome["state"] != "complete"
                or outcome.get("guardian_coverage", {}).get("state") == "incomplete"
            ):
                store.write_json(
                    plain(path.with_suffix(".retry")),
                    {
                        "attempted": time.time(),
                        "fingerprint": _retry_fingerprint(
                            read_manifest(path), lifetime.read(session, incarnation)
                        ),
                    },
                )
        except (CaptainError, OSError) as exc:
            outcomes.append({"state": "partial", "reason": str(exc)})
    return outcomes


def artifact_command(args, session):
    """Captain-only artifact operations; no CLI claim substitutes for stopped writers."""
    if args.command == "worktree":
        if args.worktree_command == "list":
            return worktrees.inventory(session)
        record = worktrees.read(session, args.worktree_id, validate=False)
        ref = record["incarnation_id"]
        verdict = stop(session, ref)
        crew = Crew(
            record["crew_id"],
            {"id": record["crew_id"], "incarnation_id": record["incarnation_id"]},
            session,
        )
        history = native_history.cleanup(crew)
        if not verdict.ok:
            raise CaptainError(
                f"[cleanup-pending] {verdict.reason}; native history: {history['state']}"
            )
        _no_cwd_holders(session, args.worktree_id)
        return dispose(session, args.worktree_id)
    if args.result_command == "collect":
        record = worktrees.read(session, args.worktree_id)
        assignment = protocol.find(session.directory, record["assignment_id"])
        if assignment is None:
            raise CaptainError(f"Assignment not found: {record['assignment_id']}")
        if assignment["incarnation_id"] != record["incarnation_id"]:
            raise CaptainError("[worktree-identity] Result assignment incarnation mismatch.")
        return results.collect(
            session,
            record["id"],
            assignment["paths"],
            assignment.get("report") or "",
        )
    if args.result_command == "show":
        return results.preview(session, args.result_id)
    if args.result_command == "apply":
        return results.apply(session, args.result_id)
    return results.discard(session, args.result_id, args.reason)


def gone(crew):
    """Observe managed shutdown without revoking a live crew's launch."""
    record = crew.record
    if not record.get("lifetime_id"):
        return False
    return lifetime.check(
        crew.session,
        record["lifetime_id"],
        crew_id=crew.crew_id,
        incarnation_id=record.get("incarnation_id"),
        root=record.get("execution_root") or crew.session.meta["project"],
        worktree=record.get("worktree_id"),
        closure=False,
        scope="group",
        require_revoked=False,
    ).ok


def close_viewer(crew):
    """Close only the saved app viewer identity after its managed writer stopped."""
    if not crew.is_protocol or not gone(crew):
        return lifetime.Verdict(False, "writer-shutdown-unconfirmed")
    try:
        host, terminal = hosts.restore(crew.record)
        if host.name != "herdr-app":
            return lifetime.Verdict(False, "not-app-viewer")
        try:
            host.close(terminal)
        except CaptainError:
            if not host.terminal_absent(terminal):
                raise
        return lifetime.Verdict(True, "viewer-closed")
    except (*HERDR_ERRORS, KeyError, TypeError, ValueError, AttributeError):
        return lifetime.Verdict(False, "viewer-close-unconfirmed")


def retire(crew):
    """Stop the registered incarnation; keep unresolved artifacts independently."""

    if crew.is_background and background_state.alive(crew):
        background.cancel(crew, "Crew dismissed.")
    if crew.is_protocol:
        # The owner stops the whole group and drains it before the receipt is read.
        protocol_owner.stop(crew.session, crew.protocol_base, owner_stop_timeout())
    ref = crew.record["lifetime_id"]
    verdict = stop(crew.session, ref, scope="group")
    state = {"lifetime": {"ok": verdict.ok, "reason": verdict.reason}}
    state["history"] = native_history.cleanup(crew)
    if verdict.ok and crew.is_protocol and crew.record.get("host"):
        viewer = close_viewer(crew)
        state["viewer"] = {"ok": viewer.ok, "reason": viewer.reason}
    if crew.record.get("worktree_id"):
        assignment = protocol.active_assignment(crew)
        if assignment is None:
            state["worktree"] = "retained: no assignment"
        else:
            try:
                manifest = _final_result(crew.session, crew.record["worktree_id"])
                if manifest is None:
                    manifest = results.collect(
                        crew.session,
                        crew.record["worktree_id"],
                        assignment["paths"],
                        assignment.get("report") or "",
                    )
                state["result_id"] = manifest["id"]
                if verdict.ok:
                    _no_cwd_holders(crew.session, crew.record["worktree_id"])
                    state["worktree"] = dispose(crew.session, crew.record["worktree_id"])[
                        "cleanup_state"
                    ]
                else:
                    state["worktree"] = f"retained: {verdict.reason}"
            except CaptainError as exc:
                state["worktree"] = f"retained: {exc}"
    if verdict.ok and crew.record.get("herdr"):
        try:
            crew_server.finish(crew.session, retired=crew.crew_id)
        except HERDR_ERRORS as exc:
            state["server"] = {"ok": False, "reason": str(exc)}
    return state


def _no_cwd_holders(session, worktree_id):
    """A process still working inside the worktree may be an escaped writer: retain."""
    root = Path(worktrees.read(session, worktree_id, validate=False)["execution_root"])
    if not root.exists():
        return
    holders = lifetime.cwd_holders(root)
    if holders:
        raise CaptainError(
            f"[cleanup-pending] processes {', '.join(map(str, holders))} run inside the worktree."
        )


def _final_result(session, worktree_id):
    """Keep an already-final result, so its apply/discard settlement stays authoritative."""
    record = worktrees.read(session, worktree_id, validate=False)
    if not record.get("result_id"):
        return None
    manifest = results.read(session, record["result_id"])
    # Disposal re-verifies that the worktree still matches this final snapshot.
    return None if manifest["provisional"] else manifest


def stop(session, ref, *, scope=None):
    """Revoke a launch and consult authoritative exit evidence after any terminal close."""
    record = lifetime.read(session, ref)
    if record["pane"]:
        lifetime.close(session, ref)
    else:
        lifetime.revoke(session, ref)
    return lifetime.check(
        session,
        ref,
        crew_id=record["crew_id"],
        incarnation_id=record["incarnation_id"],
        root=record["root"],
        worktree=record["worktree_id"],
        scope=scope or ("worktree" if record["worktree_id"] else "group"),
    )


def dispose(session, worktree_id):
    with store.lock(session.directory / "worktrees.lock"):
        record = worktrees.read(session, worktree_id, validate=False)
        if record["phase"] == "removed":
            return record
        if not worktrees.stopped(session, record):
            raise CaptainError("Cleanup requires verified managed-writer termination.")
        root = Path(record["execution_root"])
        admin = Path(record["worktree_git_dir"] or record["common_git_dir"])
        if record["phase"] == "removing" and not root.exists() and not admin.exists():
            record.update(phase="removed", cleanup_state="removed")
            store.durable(worktrees.record_path(session, worktree_id), record)
            return record
        worktrees.validate_registration(record)
        results.cleanup_ready(session, record)
        record.update(phase="removing", cleanup_state="removing")
        store.durable(worktrees.record_path(session, worktree_id), record)
        worktrees.git(record["project"], "worktree", "remove", "--force", root)
        if root.exists() or admin.exists():
            raise CaptainError("Worktree removal incomplete; journal retained.")
        record.update(phase="removed", cleanup_state="removed")
        store.durable(worktrees.record_path(session, worktree_id), record)
        return record
