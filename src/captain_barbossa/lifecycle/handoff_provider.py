"""Native transcript, summary and event formats for automatic captain checkpoints."""

import os
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Literal, TypedDict

from ..foundation.runtime import executable
from ..native.models import resolve_model

Row = dict[str, object]


class TranscriptTurn(TypedDict):
    role: Literal["user", "assistant"]
    text: str
    timestamp: str


@dataclass(frozen=True)
class Hook:
    action: Literal["stop", "save", "brief", "start", "late", "ack"]
    wire_event: str = ""
    previous_transcript: bool = False


@dataclass(frozen=True)
class SummaryCommand:
    argv: list[str]
    env: dict[str, str]
    model: str


@dataclass(frozen=True)
class Strategy:
    turns: Callable[[list[Row], Row], Iterable[TranscriptTurn]]
    context: Callable[[list[Row], Row], int | None]
    summary: Callable[[], SummaryCommand]
    hook: Callable[[Row], Hook | None]


def _content(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            block["text"]
            for block in content
            if isinstance(block, dict)
            and block.get("type") == "text"
            and isinstance(block.get("text"), str)
        )
    return ""


def _claude_turns(records: list[Row], event: Row) -> Iterable[TranscriptTurn]:
    for row in records:
        role, message, stamp = row.get("type"), row.get("message"), row.get("timestamp")
        if (
            role not in ("user", "assistant")
            or row.get("sessionId") != event.get("session_id")
            or any(
                row.get(key)
                for key in ("isSidechain", "isMeta", "isCompactSummary", "parent_tool_use_id")
            )
            or not isinstance(message, dict)
            or message.get("role") != role
            or not isinstance(stamp, str)
        ):
            continue
        yield TranscriptTurn(
            role="user" if role == "user" else "assistant",
            text=_content(message.get("content")),
            timestamp=stamp,
        )


def _counts(usage: object, keys: tuple[str, ...]) -> int | None:
    if not isinstance(usage, dict) or keys[0] not in usage:
        return None
    counts = [usage.get(key, 0) for key in keys]
    if all(type(value) is int and value >= 0 for value in counts):
        return sum(counts)
    return None


def _claude_context(records: list[Row], event: Row) -> int | None:
    for row in reversed(records):
        if (
            row.get("type") != "assistant"
            or row.get("isSidechain")
            or row.get("sessionId", event.get("session_id")) != event.get("session_id")
        ):
            continue
        message = row.get("message")
        count = _counts(
            message.get("usage") if isinstance(message, dict) else None,
            ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"),
        )
        if count is not None:
            return count
    return None


def _pi_branch(records: list[Row], event: Row) -> list[Row]:
    # The tail may contain abandoned branches. Only walk the native active leaf's parents.
    by_id = {row["id"]: row for row in records if isinstance(row.get("id"), str)}
    leaf = event.get("leaf_id")
    branch: list[Row] = []
    seen: set[str] = set()
    while isinstance(leaf, str) and leaf in by_id and leaf not in seen:
        seen.add(leaf)
        row = by_id[leaf]
        branch.append(row)
        leaf = row.get("parentId")
    return list(reversed(branch))


def _pi_turns(records: list[Row], event: Row) -> Iterable[TranscriptTurn]:
    # Context edits do not erase real chat text from the secret check or handoff.
    for row in _pi_branch(records, event):
        message, stamp = row.get("message"), row.get("timestamp")
        if (
            row.get("type") != "message"
            or not isinstance(message, dict)
            or not isinstance(stamp, str)
        ):
            continue
        role = message.get("role")
        if role not in ("user", "assistant"):
            continue
        yield TranscriptTurn(
            role="user" if role == "user" else "assistant",
            text=_content(message.get("content")),
            timestamp=stamp,
        )


def _pi_context(records: list[Row], event: Row) -> int | None:
    if event.get("checkpoint_save") and records:
        # A manual save runs inside a newer tool turn than the last lifecycle hook.
        event = {**event, "leaf_id": records[-1].get("id")}
    for row in reversed(_pi_branch(records, event)):
        if row.get("type") == "compaction":
            return None  # No measured input in the compacted context yet.
        message = row.get("message")
        if (
            row.get("type") != "message"
            or not isinstance(message, dict)
            or message.get("role") != "assistant"
            or message.get("stopReason") in ("error", "aborted")
        ):
            continue
        count = _counts(message.get("usage"), ("input", "cacheRead", "cacheWrite"))
        if count is not None and count > 0:
            return count
    return None


def _claude_summary() -> SummaryCommand:
    model = resolve_model("claude", "cheap")
    return SummaryCommand(
        [
            executable("claude"),
            "-p",
            "--output-format",
            "json",
            "--model",
            model,
            "--tools",
            "",
            "--permission-mode",
            "dontAsk",
            "--max-turns",
            "1",
            "--no-session-persistence",
            "--setting-sources",
            "",
            "--settings",
            '{"disableAllHooks":true}',
            "--strict-mcp-config",
            "--mcp-config",
            '{"mcpServers":{}}',
            "--disable-slash-commands",
            "--no-chrome",
        ],
        {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("CAPTAIN_", "CLAUDE_CODE_DEBUG"))
            and key not in ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "DEBUG", "ANTHROPIC_LOG")
        },
        model,
    )


def _pi_summary() -> SummaryCommand:
    model = resolve_model("pi", "cheap")
    return SummaryCommand(
        [
            executable("pi"),
            "-p",
            "--mode",
            "json",
            "--model",
            model,
            "--thinking",
            "off",
            "--no-session",
            "--no-context-files",
            "--no-extensions",
            "--no-mcp",
            "--no-skills",
            "--no-prompt-templates",
            "--no-approve",
            "--tools",
            "",
        ],
        {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("CAPTAIN_", "PI_SESSION_"))
            and key not in ("PI_PROVIDER", "PI_MODEL", "PI_REASONING_LEVEL", "PI_DEBUG", "DEBUG")
        },
        model,
    )


def _claude_hook(event: Row) -> Hook | None:
    kind = event.get("hook_event_name")
    if kind == "Stop" and not event.get("stop_hook_active"):
        return Hook("stop")
    if kind == "SessionEnd" and event.get("reason") != "resume":
        return Hook("save")
    if kind == "SessionStart":
        source = event.get("source")
        return (
            Hook("brief", "SessionStart", source == "clear")
            if source in ("clear", "compact", "resume")
            else Hook("start")
        )
    if kind == "UserPromptSubmit":
        return Hook("late", "UserPromptSubmit")
    return None


def _pi_hook(event: Row) -> Hook | None:
    kind, reason = event.get("type"), event.get("reason")
    if kind == "agent_before_settle" and not event.get("stop_hook_active"):
        return Hook("stop")
    if kind == "session_shutdown" and reason in ("new", "quit"):
        return Hook("save")
    if kind == "session_compact" or (kind == "session_start" and reason == "new"):
        return Hook("brief", previous_transcript=reason == "new")
    if kind == "session_start" and reason == "startup":
        return Hook("start")
    if kind == "before_agent_start":
        return Hook("late")
    if kind == "checkpoint_ack":
        return Hook("ack")
    return None


REGISTRY: dict[str, Strategy] = {
    "claude": Strategy(_claude_turns, _claude_context, _claude_summary, _claude_hook),
    "pi": Strategy(_pi_turns, _pi_context, _pi_summary, _pi_hook),
}
