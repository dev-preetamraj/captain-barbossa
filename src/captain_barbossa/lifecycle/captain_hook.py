"""Claude captain hook replies, shared by the fast module entry point and CLI."""

import json
import os
from pathlib import Path

from ..coordination import events


def run(args: list[str]) -> None:
    event = events.append_event(args)
    try:
        if event is None or os.environ.get("CAPTAIN_ROLE") == "crew":
            return
        directory = Path(args[0]).parent.parent
        if event.get("provider") != "claude":
            return
        generation = os.environ.get("CAPTAIN_LAUNCH_GENERATION")
        if generation:
            from ..foundation.crew_server import launch_record

            if launch_record(directory).get("generation") != generation:
                return
        if event.get("hook_event_name") == "Stop":
            if event.get("stop_hook_active"):
                return
            from . import checkpoint

            reason = checkpoint.stop(directory, event)
            if reason:
                print(json.dumps({"decision": "block", "reason": reason}), flush=True)
        elif event.get("hook_event_name") == "SessionEnd" and event.get("reason") != "resume":
            from . import session_handoff

            session_handoff.update(directory, event, session_handoff.TURN_SECONDS)
        elif event.get("hook_event_name") == "SessionStart" and event.get("source") in (
            "clear",
            "compact",
            "resume",
        ):
            from ..foundation.sessions import read_session
            from ..foundation.store import lock, read_json
            from . import checkpoint, recovery

            metadata = read_json(directory / "session.json", max_bytes=1024 * 1024)
            project = Path(metadata["project"])
            current = read_session(project, directory.name)
            with lock(directory / "checkpoint.lock", timeout=0.5):
                previous_transcript = (
                    checkpoint.previous_transcript(directory)
                    if event.get("source") == "clear"
                    else None
                )
                body = recovery.brief(
                    current, project, 9000, previous_transcript=previous_transcript
                )
                saved = checkpoint.load(directory)
                if body:
                    _context("SessionStart", body)
                    native_id = event.get("session_id")
                    if isinstance(native_id, str) and native_id:
                        checkpoint.remember(
                            directory, checkpoint._generation(directory), native_id, saved
                        )
        elif event.get("hook_event_name") in ("SessionStart", "UserPromptSubmit"):
            if not (directory / "checkpoint-reader.json").is_file():
                return
            from ..foundation.store import lock, write_json
            from . import checkpoint

            with lock(directory / "checkpoint.lock", timeout=0.5):
                if event.get("hook_event_name") == "SessionStart":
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
                        _context("UserPromptSubmit", body)
                        (directory / "checkpoint-reader.json").unlink(missing_ok=True)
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
