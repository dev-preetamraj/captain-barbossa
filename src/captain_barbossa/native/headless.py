"""Per-provider headless turn commands and successful result decoding."""

import json
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from typing import NoReturn

from ..foundation.runtime import CaptainError
from .models import native_model_args

# The stop reasons pi reports for a turn the model actually finished.
PI_SETTLED = ("stop", "end_turn")


@dataclass(frozen=True)
class Strategy:
    argv: Callable[[str, str, bool, Sequence[str], str | None, bool], list[str]]
    report: Callable[[str, str | None], tuple[str, str]]


def _claude_argv(
    binary: str,
    task: str,
    writable: bool,
    add_dirs: Sequence[str],
    model: str | None,
    isolated: bool,
) -> list[str]:
    argv = [binary, "-p", task, "--output-format", "json", "--permission-mode", "dontAsk"]
    argv += ["--allowedTools", "Read", "Grep", "Glob"]
    if writable:
        argv += ["Edit", "Write"]
    else:
        argv += ["--disallowedTools", "Bash", "Write", "Edit"]
    # Claude path-checks reads and writes against its working directories; the others
    # read the filesystem already, so this is the one provider told about reads.
    for directory in add_dirs:
        argv += ["--add-dir", directory]
    return argv + native_model_args("claude", model)


def _codex_argv(
    binary: str,
    task: str,
    writable: bool,
    add_dirs: Sequence[str],
    model: str | None,
    isolated: bool,
) -> list[str]:
    # --ignore-user-config because a trusted project or approvals_reviewer in the user's
    # own config.toml silently defeats --sandbox; auth still comes from CODEX_HOME. For
    # Codex --add-dir grants writes, so only a writable turn gets it; its sandbox
    # already reads freely.
    extra = [arg for directory in add_dirs for arg in ("--add-dir", directory)]
    return [
        binary,
        "exec",
        "--json",
        "--ignore-user-config",
        "--skip-git-repo-check",
        "--ephemeral",
        "--sandbox",
        "workspace-write" if writable else "read-only",
        *(extra if writable else []),
        *native_model_args("codex", model),
        task,
    ]


def _pi_argv(
    binary: str,
    task: str,
    writable: bool,
    add_dirs: Sequence[str],
    model: str | None,
    isolated: bool,
) -> list[str]:
    # pi silently drops a tool name it does not know, so only names pi documents are used.
    tools = "read,write,edit" if writable else "read"
    # pi 1.1 docs/cli.md: --tools keeps MCP tools, and extensions bring their own tools.
    isolation = [
        "--no-extensions",
        "--no-mcp",
        "--exclude-tools",
        "mcp__*",
        "--no-skills",
        "--no-prompt-templates",
        "--no-approve",
    ]
    return [
        binary,
        "-p",
        "--mode",
        "json",
        "--no-session",
        "--no-context-files",
        *(isolation if isolated else []),
        "--tools",
        tools,
        *native_model_args("pi", model),
        task,
    ]


def _grok_argv(
    binary: str,
    task: str,
    writable: bool,
    add_dirs: Sequence[str],
    model: str | None,
    isolated: bool,
) -> list[str]:
    argv = [binary, "--trust", "-p", task, "--output-format", "json"]
    argv += ["--permission-mode", "dontAsk", "--deny", "Bash"]
    if not writable:
        argv += ["--deny", "Write", "--deny", "Edit"]
    return argv + native_model_args("grok", model)


def _object(value: object) -> dict[str, object]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("malformed result: expected an object")
    return value


def _array(value: object) -> list[object]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("malformed result: expected an array")
    return value


def _text(value: object) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("malformed result: expected text")
    return value


def _lines(stdout: str) -> Iterator[dict[str, object]]:
    for line in stdout.splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                value = json.loads(line)
            except ValueError:
                continue
            yield _object(value)


def _incomplete(provider: str, model: str | None, detail: object) -> NoReturn:
    turn = f"The {provider} turn on {model or 'its default model'}"
    raise CaptainError(f"{turn} did not complete: {detail or 'no result document'}")


def _payload(provider: str, stdout: str, model: str | None) -> dict[str, object]:
    try:
        payload = json.loads(stdout)
    except ValueError:
        payload = None
    if not isinstance(payload, dict):
        _incomplete(provider, model, stdout[-400:])
    return payload


def _claude_report(stdout: str, model: str | None) -> tuple[str, str]:
    payload = _payload("claude", stdout, model)
    text = payload.get("result")
    if not (
        payload.get("type") == "result"
        and payload.get("subtype") == "success"
        and payload.get("is_error") is False
        and isinstance(text, str)
        and text.strip()
    ):
        _incomplete("claude", model, str(payload.get("message") or payload.get("subtype") or text))
    return text, _note(payload.get("num_turns"), payload.get("total_cost_usd"))


def _codex_report(stdout: str, model: str | None) -> tuple[str, str]:
    messages: list[str] = []
    settled: dict[str, object] | None = None
    failure: object = None
    for event in _lines(stdout):
        kind = event.get("type")
        if kind == "item.completed":
            item = _object(event.get("item"))
            if item.get("type") == "agent_message":
                messages.append(_text(item.get("text")))
        elif kind == "turn.completed":
            settled = _object(event.get("usage"))
        elif kind in ("turn.failed", "error"):
            # Codex marks bare errors fatal; only a later completion proves recovery.
            settled = None
            failure = _object(event.get("error")).get("message") or event.get("message")
    if settled is None or not messages or not messages[-1].strip():
        _incomplete("codex", model, failure)
    # Codex narrates before it answers, so the last message is the answer.
    return messages[-1], _note(None, None, settled.get("output_tokens"))


def _pi_report(stdout: str, model: str | None) -> tuple[str, str]:
    final: dict[str, object] | None = None
    for event in _lines(stdout):
        if event.get("type") == "turn_end":
            final = _object(event.get("message"))
    if final is None:
        _incomplete("pi", model, None)
    # pi relays its provider's own word: a live xai turn finished with "stop", and the
    # values that must never read as an answer are "error", "toolUse" and a truncation.
    if final.get("stopReason") not in PI_SETTLED:
        diagnostics = _array(final.get("diagnostics")) or [{}]
        _incomplete(
            "pi",
            model,
            final.get("errorMessage")
            or _object(_object(diagnostics[-1]).get("error")).get("message")
            or final.get("stopReason"),
        )
    text = "".join(
        _text(block.get("text"))
        for block in _array(final.get("content"))
        if isinstance(block, dict)
    )
    if not text.strip():
        _incomplete("pi", model, "the turn ended with no text")
    usage = _object(final.get("usage"))
    return text, _note(None, _object(usage.get("cost")).get("total"), usage.get("output"))


def _grok_report(stdout: str, model: str | None) -> tuple[str, str]:
    payload = _payload("grok", stdout, model)
    text = payload.get("text")
    if payload.get("stopReason") != "end_turn" or not isinstance(text, str) or not text.strip():
        _incomplete("grok", model, str(payload.get("message") or payload.get("subtype") or text))
    return text, _note(payload.get("num_turns"), payload.get("total_cost_usd"))


def _note(turns: object, cost: object, tokens: object = None) -> str:
    """The one line of spend a paneless turn owes the captain, from whatever it reported."""
    parts = [f"{turns} turns" if turns else None]
    parts += [f"${cost:.4f}" if isinstance(cost, (int, float)) and cost else None]
    parts += [f"{tokens} output tokens" if tokens else None]
    return "(" + ", ".join(part for part in parts if part) + ")" if any(parts) else ""


REGISTRY: dict[str, Strategy] = {
    "claude": Strategy(_claude_argv, _claude_report),
    "codex": Strategy(_codex_argv, _codex_report),
    "pi": Strategy(_pi_argv, _pi_report),
    "grok": Strategy(_grok_argv, _grok_report),
}


def headless_argv(
    provider: str,
    binary: str,
    task: str,
    *,
    writable: bool = False,
    add_dirs: Sequence[str] = (),
    model: str | None = None,
    isolated: bool = False,
) -> list[str]:
    """The whole literal argv for one paneless turn, built per provider, never composed.

    Each CLI gets the strongest gate it actually has rather than one forced shape, and
    every element here is written by this function: nothing a caller passes becomes a flag.
    `isolated` (background crew, pi only) also drops pi's extensions, MCP and other
    executable resources; quiet leaves it off and is unchanged. `add_dirs` are extra read
    directories for a read-only turn and, for a writable one, the writable directories
    outside the checkout.
    """
    return REGISTRY[provider].argv(binary, task, writable, add_dirs, model, isolated)


def headless_report(provider: str, stdout: str, model: str | None = None) -> tuple[str, str]:
    """One turn's own text and a cost note, accepted only from a complete success.

    Every provider exits 0 on some failed turn - pi does it for every provider error - so
    the result document decides and the exit status never does. A shape this does not
    recognise is a failure, so a half-finished turn can never read as an answer.
    """
    try:
        return REGISTRY[provider].report(stdout, model)
    except ValueError as exc:
        _incomplete(provider, model, str(exc))
