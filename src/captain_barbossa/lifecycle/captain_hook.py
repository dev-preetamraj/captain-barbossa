"""Captain checkpoint hook replies, shared by the fast module entry point and CLI."""

import json
import os
from pathlib import Path

from ..coordination import events
from .handoff_provider import REGISTRY


def run(args: list[str]) -> None:
    event = events.append_event(args)
    try:
        if (
            event is None
            or os.environ.get("CAPTAIN_ROLE") == "crew"
            or os.environ.get("CAPTAIN_CREW")
        ):
            return
        directory = Path(args[0]).parent.parent
        strategy = REGISTRY.get(str(event.get("provider")))
        hook = strategy.hook(event) if strategy else None
        if hook is None:
            return
        generation = event.get("launch_generation") or os.environ.get("CAPTAIN_LAUNCH_GENERATION")
        if generation:
            from ..foundation.crew_server import launch_record

            if launch_record(directory).get("generation") != generation:
                return
        if hook.action == "stop":
            from . import checkpoint

            reason = checkpoint.stop(directory, event)
            if reason:
                print(json.dumps({"decision": "block", "reason": reason}), flush=True)
        elif hook.action == "save":
            from . import session_handoff

            session_handoff.update(directory, event, session_handoff.TURN_SECONDS)
        elif hook.action == "ack":
            from ..foundation.store import lock
            from . import checkpoint

            with lock(directory / "checkpoint.lock", timeout=0.5):
                print(json.dumps({"accepted": checkpoint.accept(directory, event)}), flush=True)
        elif hook.action == "brief":
            from ..foundation.sessions import read_session
            from ..foundation.store import lock, read_json
            from . import checkpoint, recovery

            metadata = read_json(directory / "session.json", max_bytes=1024 * 1024)
            project = Path(metadata["project"])
            current = read_session(project, directory.name)
            with lock(directory / "checkpoint.lock", timeout=0.5):
                previous_transcript = (
                    checkpoint.previous_transcript(directory) if hook.previous_transcript else None
                )
                body = recovery.brief(
                    current, project, 9000, previous_transcript=previous_transcript
                )
                saved = checkpoint.load(directory)
                if body:
                    if hook.wire_event:
                        _context(hook.wire_event, body)
                        native_id = event.get("session_id")
                        if isinstance(native_id, str) and native_id:
                            checkpoint.remember(
                                directory, checkpoint._generation(directory), native_id, saved
                            )
                    else:
                        receipt = checkpoint.offer(directory, event, body, saved, late=False)
                        print(
                            json.dumps({"body": body, "receipt": receipt}, ensure_ascii=False),
                            flush=True,
                        )
        elif hook.action in ("start", "late"):
            if not (directory / "checkpoint-reader.json").is_file():
                return
            from ..foundation.store import lock, write_json
            from . import checkpoint

            with lock(directory / "checkpoint.lock", timeout=0.5):
                if hook.action == "start":
                    bound = checkpoint.reader(directory)
                    native_id = event.get("session_id")
                    if (
                        bound is not None
                        and generation == bound["generation"]
                        and not bound["native_session_id"]
                        and isinstance(native_id, str)
                        and native_id
                    ):
                        bound["native_session_id"] = native_id
                        write_json(directory / "checkpoint-reader.json", bound)
                else:
                    body = checkpoint.late(directory, event)
                    if body:
                        if hook.wire_event:
                            _context(hook.wire_event, body)
                            (directory / "checkpoint-reader.json").unlink(missing_ok=True)
                        else:
                            receipt = checkpoint.offer(directory, event, body, None, late=True)
                            print(
                                json.dumps({"body": body, "receipt": receipt}, ensure_ascii=False),
                                flush=True,
                            )
    except Exception:
        return  # captain recovery hooks must never prevent a native turn from ending


def _context(event: str, body: str) -> None:
    print(
        json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": event,
                    "additionalContext": body,
                }
            }
        ),
        flush=True,
    )
