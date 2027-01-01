"""Token usage and cost for a crew member, read from the session file its native CLI writes."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import threading
import time
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import NotRequired, TypedDict

from ..foundation import config, read_cache, store
from ..foundation.runtime import CaptainError
from ..transport import protocol_state
from . import history_manifest, models

# Prices change without a new model shipping, so they are fetched rather than tabulated
# here. LiteLLM carries every id models.MODELS launches.
PRICES_URL = (
    "https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json"
)
PRICES_TTL = 24 * 3600
RATE_WINDOW = 600  # seconds of trailing turns behind the $/h reading
JOURNAL_BYTES = 1 << 20  # cap on captain-written incarnation evidence
# Codex rollout logs, one per thread, named rollout-<stamp>-<thread id>.jsonl.
CODEX_SESSIONS_ROOT = Path.home() / ".codex" / "sessions"
_THREAD_ID = re.compile(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")

# Bundled fallback for the Claude context windows, used only when the price cache is
# cold; LiteLLM's max_input_tokens wins whenever it is warm. A window is a stable fact
# that moves only when a model ships, so a fetch must never decide whether CTX renders.
# Source: LiteLLM's own model_prices_and_context_window.json (max_input_tokens), read
# 2026-10-10: haiku-5-5 from https://platform.claude.com/docs/en/models/haiku-5-5/overview
# (1M, up from haiku-4-5's 200K), sonnet-5-5/opus-5-5/fable-5-1 from
# https://platform.claude.com/docs/en/about-claude/pricing. Codex needs no entry; its
# rollout log states model_context_window.
CONTEXT_WINDOWS = {
    "claude-haiku-5-5": 1_000_000,
    "claude-sonnet-5-5": 1_000_000,
    "claude-opus-5-5": 1_000_000,
    "claude-fable-5-1": 1_000_000,
}

_FIELDS = {
    "input": "input_tokens",
    "output": "output_tokens",
    "cache_read": "cache_read_input_tokens",
    "cache_write": "cache_creation_input_tokens",
}
_PRICE_KEYS = (
    "input_cost_per_token",
    "output_cost_per_token",
    "cache_read_input_token_cost",
    "cache_creation_input_token_cost",
    "cache_creation_input_token_cost_above_1hr",
    "max_input_tokens",
)


Row = dict[str, object]


class UsageManifest(TypedDict):
    provider: str
    incarnation_id: str
    native_root: str
    transcripts: list[str]
    usage_transcripts: NotRequired[list[str]]


class UsageFrame(TypedDict):
    input: int | None
    output: int | None
    cache_read: int | None
    cache_write: int | None
    tokens: int | None
    context: int | None
    limit: int | None
    model: str | None
    cost: float | None
    rate: float | None


class Snapshot(TypedDict, total=False):
    modelUsage: dict[str, object]
    usage: Row
    total_cost_usd: object
    totals: Row
    context: Row
    cost: object
    total: Row
    last: Row
    modelContextWindow: object


@dataclass(frozen=True)
class Strategy:
    sources: Callable[[Path, UsageManifest], list[str]]
    live: Callable[[Path, Sequence[str | Path] | None, Path | None, bool], UsageFrame | None]
    snapshot: Callable[[Snapshot, str | None, bool], UsageFrame | None]


def usage_for_events(events_path: str | Path, *, cached_only: bool = True) -> UsageFrame | None:
    """Read frozen incarnation accounting first, otherwise the native session usage."""
    saved = Path(events_path).with_suffix(".usage.json")
    if os.path.lexists(saved):
        try:
            value = _saved(saved)
        except CaptainError:
            return None
        return value.get("usage") if isinstance(value.get("usage"), dict) else None
    base = _protocol_base(events_path)
    if base is not None:
        return _protocol_usage(base, cached_only=cached_only)
    directory = Path(events_path).parent.parent.resolve() / "native-history"
    manifest = directory / f"{Path(events_path).stem}.json"
    if not os.path.lexists(manifest):
        return _live_usage(events_path, cached_only=cached_only)
    try:
        owned: UsageManifest = history_manifest.read_manifest(manifest)
        strategy = REGISTRY.get(owned["provider"])
        if strategy is None:
            return None
        transcripts = strategy.sources(manifest, owned)
    except CaptainError:
        return None
    return _live_usage(
        events_path,
        cached_only=cached_only,
        provider=owned["provider"],
        transcripts=transcripts,
        native_root=owned["native_root"],
    )


def _claude_sources(manifest: Path, owned: UsageManifest) -> list[str]:
    return owned["transcripts"] + owned.get("usage_transcripts", [])


def _codex_sources(manifest: Path, owned: UsageManifest) -> list[str]:
    return owned["transcripts"]


def _pi_sources(manifest: Path, owned: UsageManifest) -> list[str]:
    identities = journal(manifest.with_suffix(".pi.jsonl"))
    root = Path(owned["native_root"])
    transcripts = dict.fromkeys(owned["transcripts"])
    for event in identities:
        value = event.get("transcript_path")
        if event.get("incarnation_id") != owned["incarnation_id"] or not isinstance(value, str):
            continue
        path = Path(value)
        if path.parent == root and path.suffix == ".jsonl" and not path.is_symlink():
            transcripts[str(path)] = None
    return list(transcripts)


def freeze(events_path, incarnation, *, provider=None, transcripts=None, native_root=None):
    """Persist only accounting fields before cleanup; unknown usage remains unknown."""
    events_path = Path(events_path)
    saved = events_path.with_suffix(".usage.json")
    if os.path.lexists(saved):
        data = _saved(saved)
        if data.get("incarnation_id") != incarnation:
            raise CaptainError("Saved usage belongs to another incarnation.")
        return data.get("usage")
    base = _protocol_base(events_path)
    value = (
        _protocol_usage(base)
        if base is not None
        else _live_usage(
            events_path, provider=provider, transcripts=transcripts, native_root=native_root
        )
    )
    if value is not None:
        value = {key: value.get(key) for key in (*_FIELDS, "tokens", "cost", "model")}
        value.update(context=None, limit=None, rate=None)
    store.private_dir(saved.parent)
    store.write_json(saved, {"incarnation_id": incarnation, "usage": value})
    return value


def _protocol_base(events_path):
    """A protocol crew's owner directory, whose snapshot replaces history scraping."""
    path = Path(events_path)
    base = path.parent.parent / "protocol" / path.stem
    return base if os.path.lexists(protocol_state.paths(base)["launch"]) else None


def _protocol_usage(base: Path, *, cached_only: bool = True) -> UsageFrame | None:
    """The owner's latest cumulative snapshot as a frame; it is replaced, never summed."""
    try:
        launch = protocol_state.read_launch(base)
        data = store.read_json(protocol_state.paths(base)["usage"], max_bytes=JOURNAL_BYTES)
    except (CaptainError, OSError, ValueError):
        return None
    snapshot = data.get("snapshot") if isinstance(data, dict) else None
    if not isinstance(snapshot, dict):
        return None
    provider = launch.get("provider")
    strategy = REGISTRY.get(provider) if isinstance(provider, str) else None
    return strategy.snapshot(snapshot, launch.get("model"), cached_only) if strategy else None


def _claude_snapshot(snapshot: Snapshot, model: str | None, cached_only: bool) -> UsageFrame:
    table = snapshot.get("modelUsage") or {}
    rows = [entry for entry in table.values() if isinstance(entry, dict)]
    totals = {
        name: sum(_count(row.get(key)) for row in rows)
        for name, key in (
            ("input", "inputTokens"),
            ("output", "outputTokens"),
            ("cache_read", "cacheReadInputTokens"),
            ("cache_write", "cacheCreationInputTokens"),
        )
    }
    last = snapshot.get("usage") or {}
    context = sum(
        _count(last.get(_FIELDS[name])) for name in ("input", "cache_read", "cache_write")
    )
    model = model or next(reversed(table), None)
    cost = snapshot.get("total_cost_usd")
    cost = cost if isinstance(cost, (int, float)) and not isinstance(cost, bool) else None
    limit = context_limit(model, cached_only=cached_only)
    return _frame(totals, context, limit, model, cost, [])


def _pi_snapshot(snapshot: Snapshot, model: str | None, cached_only: bool) -> UsageFrame | None:
    counts = snapshot.get("totals")
    if not isinstance(counts, dict):
        return None
    totals = {
        name: _count(counts.get(key))
        for name, key in (
            ("input", "input"),
            ("output", "output"),
            ("cache_read", "cacheRead"),
            ("cache_write", "cacheWrite"),
        )
    }
    current = snapshot.get("context")
    current = current if isinstance(current, dict) else {}
    tokens = current.get("tokens")
    context = tokens if type(tokens) is int else None
    limit = _configured_limit() or _count(current.get("contextWindow")) or None
    cost = snapshot.get("cost")
    cost = cost if type(cost) in (int, float) else None
    return _frame(totals, context, limit, model, cost, [])


def _codex_snapshot(snapshot: Snapshot, model: str | None, cached_only: bool) -> UsageFrame:
    def camel(counts: Row) -> Row:
        return {
            "input_tokens": counts.get("inputTokens"),
            "cached_input_tokens": counts.get("cachedInputTokens"),
            "output_tokens": counts.get("outputTokens"),
            "cache_write_input_tokens": counts.get("cacheWriteInputTokens"),
        }

    totals = _codex_counts(camel(snapshot.get("total") or {}))
    context = _context(_codex_counts(camel(snapshot.get("last") or {})))
    limit = _configured_limit() or _count(snapshot.get("modelContextWindow")) or None
    price = _for_model(_prices(cached_only=cached_only), model)
    # ponytail: totals priced at the current model; a mid-session switch skews it.
    cost = _turn_cost(price, totals, 0) if price else None
    return _frame(totals, context, limit, model, cost, [])


def _saved(path):
    data = store.read_json(path, max_bytes=JOURNAL_BYTES)
    if not isinstance(data, dict) or not isinstance(data.get("usage", {}), (dict, type(None))):
        raise CaptainError(f"Saved usage is malformed: {path}")
    return data


def _live_usage(
    events_path: str | Path,
    *,
    cached_only: bool = True,
    provider: str | None = None,
    transcripts: Sequence[str | Path] | None = None,
    native_root: str | Path | None = None,
) -> UsageFrame | None:
    if provider is None:
        # Legacy events can name a Claude transcript or a Codex thread without a provider.
        return _claude_usage(events_path, cached_only=cached_only, transcripts=transcripts)
    strategy = REGISTRY.get(provider)
    if strategy is None:
        return None
    return strategy.live(
        Path(events_path), transcripts, Path(native_root) if native_root else None, cached_only
    )


def _claude_live(
    events_path: Path,
    transcripts: Sequence[str | Path] | None,
    native_root: Path | None,
    cached_only: bool,
) -> UsageFrame | None:
    return _claude_usage(events_path, cached_only=cached_only, transcripts=transcripts)


def _codex_live(
    events_path: Path,
    transcripts: Sequence[str | Path] | None,
    native_root: Path | None,
    cached_only: bool,
) -> UsageFrame | None:
    frames = [
        _codex_usage(events_path, cached_only=cached_only, rollout=path)
        for path in transcripts or []
    ]
    if frames:
        return _combine(frames)
    root = native_root / "sessions" if native_root else None
    return _codex_usage(events_path, cached_only=cached_only, sessions_root=root)


def _pi_live(
    events_path: Path,
    transcripts: Sequence[str | Path] | None,
    native_root: Path | None,
    cached_only: bool,
) -> UsageFrame | None:
    return _pi_usage(transcripts or [])


REGISTRY: dict[str, Strategy] = {
    "claude": Strategy(_claude_sources, _claude_live, _claude_snapshot),
    "codex": Strategy(_codex_sources, _codex_live, _codex_snapshot),
    "pi": Strategy(_pi_sources, _pi_live, _pi_snapshot),
}


def _combine(frames):
    known = [frame for frame in frames if frame is not None]
    if not known:
        return None
    result = dict(known[-1])
    for key in (*_FIELDS, "tokens", "cost", "rate"):
        values = [frame.get(key) if frame else None for frame in frames]
        result[key] = sum(values) if all(value is not None for value in values) else None
    return result


def _pi_usage(transcripts):
    frames = []
    for path in transcripts:
        totals = dict.fromkeys(_FIELDS, 0)
        cost, model, found = 0.0, None, False
        for record in records(path):
            message = record.get("message", {})
            data = (
                message
                if isinstance(message, dict) and message.get("role") == "assistant"
                else record
            )
            counts = data.get("usage")
            if not isinstance(counts, dict):
                continue
            found = True
            model = data.get("model", model)
            for key, field in (
                ("input", "input"),
                ("output", "output"),
                ("cache_read", "cacheRead"),
                ("cache_write", "cacheWrite"),
            ):
                totals[key] += _count(counts.get(field))
            prices = counts.get("cost")
            turn_cost = prices.get("total") if isinstance(prices, dict) else None
            cost = (
                cost + turn_cost if cost is not None and type(turn_cost) in (int, float) else None
            )
        frames.append(_frame(totals, None, None, model, cost, []) if found else None)
    return _combine(frames)


def _claude_usage(events_path, *, cached_only=True, transcripts=None):
    """Token totals, context, estimated cost and burn rate for one crew's native session.

    Cumulative over every transcript the events file has ever named, so a crew that runs
    /clear (new session id, new transcript) keeps the spend from the earlier one. Claude
    hooks name a transcript outright; Codex notifications name a thread whose rollout log
    we resolve. Returns None when neither yields a usable turn. Never raises, and never
    blocks on the network. Pass cached_only=False to opt into price-cache refresh writes.
    """
    if transcripts == []:
        return None
    transcripts = _transcript_paths(events_path) if transcripts is None else transcripts
    if not transcripts:
        return _codex_usage(events_path, cached_only=cached_only)

    prices = _prices(cached_only=cached_only)
    try:
        return _cached_claude_usage(transcripts, prices, cached_only)
    except read_cache.ERRORS:
        pass
    state, seen = _claude_state(), set()

    def first(call):
        if call in seen:
            return False
        seen.add(call)
        return True

    for transcript in transcripts:
        _claude_accumulate(records(transcript, required_key="usage"), prices, state, first)
    return _claude_frame(state, cached_only)


def _claude_state():
    return {"totals": dict.fromkeys(_FIELDS, 0), "cost": 0.0, "spend": [], "last": None}


def _claude_accumulate(rows, prices, state, first):
    for record in rows:
        if record.get("type") != "assistant":
            continue
        message = record.get("message")
        if not isinstance(message, dict):
            continue
        usage = message.get("usage")
        if not isinstance(usage, dict):
            continue
        # Each content block repeats the response's usage, even across append boundaries.
        call = message.get("id")
        if isinstance(call, str) and not first(call):
            continue
        counts = {name: _count(usage.get(field)) for name, field in _FIELDS.items()}
        for name, value in counts.items():
            state["totals"][name] += value
        if not any(counts.values()):
            continue
        model = message.get("model")
        state["last"] = counts, model
        price = _for_model(prices, model)
        if price is None:
            state["cost"] = None
        elif state["cost"] is not None:
            turn = _turn_cost(price, counts, _write_1h(usage))
            state["cost"] += turn
            stamp = _epoch(record.get("timestamp"))
            if stamp is not None:
                state["spend"].append((stamp, turn))


def _claude_frame(state, cached_only):
    if state["last"] is None:
        return None
    counts, model = state["last"]
    frame = _frame(
        state["totals"],
        _context(counts),
        context_limit(model, cached_only=cached_only),
        model,
        state["cost"],
        state["spend"],
    )
    if not state["spend"] and state.get("timed") and state["cost"] is not None:
        frame["rate"] = 0.0
    return frame


def _transcript_edges(handle, size):
    handle.seek(0)
    head = handle.read(min(size, 256))
    handle.seek(max(0, size - 256))
    return hashlib.sha256(head + handle.read(min(size, 256))).hexdigest()


def _complete_records(handle):
    for line in handle:
        if not line.endswith(b"\n"):
            # A partial final record is retried, never committed into the cursor.
            raise ValueError("Transcript has an incomplete final line")
        text = line.decode("utf-8", errors="replace")
        if '"usage"' not in text and "\\u" not in text:
            continue
        try:
            record = json.loads(text)
        except ValueError:
            continue
        if isinstance(record, dict):
            yield record


def _cached_claude_usage(transcripts, prices, cached_only):
    paths = [Path(path) for path in transcripts]
    stamps = [read_cache.signature(path.stat()) for path in paths]
    namespace = "claude:" + read_cache.key([list(map(str, paths)), prices])
    with read_cache.transaction(namespace) as cache:
        state = cache.get("state")
        previous = state.get("stamps", []) if isinstance(state, dict) else []
        reusable = len(previous) == len(stamps) and all(
            old == new or (index == len(stamps) - 1 and old[:2] == new[:2] and old[2] < new[2])
            for index, (old, new) in enumerate(zip(previous, stamps))
        )
        cutoff = time.time() - RATE_WINDOW
        if reusable and state.get("cutoff", cutoff) > cutoff:
            reusable = False  # A backward clock jump can bring pruned spend back into view.
        if reusable and previous[-1] != stamps[-1]:
            with paths[-1].open("rb") as handle:
                reusable = _transcript_edges(handle, previous[-1][2]) == state["edges"][-1]
        if not reusable:
            cache.clear()
            state = _claude_state()
            state.update(stamps=[], edges=[])
        for index, (path, stamp) in enumerate(zip(paths, stamps)):
            if reusable and previous[index] == stamp:
                continue
            offset = previous[index][2] if reusable else 0
            with path.open("rb") as handle:
                info = os.fstat(handle.fileno())
                if not stat.S_ISREG(info.st_mode) or read_cache.signature(info) != stamp:
                    raise ValueError("Transcript changed while opening")
                if offset and _transcript_edges(handle, offset) != state["edges"][index]:
                    # Replacement or rewrite, not the native writer's append-only tail.
                    cache.clear()
                    raise ValueError("Transcript prefix changed")
                handle.seek(offset)
                _claude_accumulate(
                    _complete_records(handle),
                    prices,
                    state,
                    lambda call: cache.first("call:" + read_cache.key(call)),
                )
                if read_cache.signature(os.fstat(handle.fileno())) != stamp:
                    raise ValueError("Transcript changed while reading")
                edge = _transcript_edges(handle, stamp[2])
            if reusable:
                state["edges"][index] = edge
            else:
                state["edges"].append(edge)
        state["stamps"] = stamps
        state["timed"] = state.get("timed", False) or bool(state["spend"])
        state["cutoff"] = cutoff
        state["spend"] = [entry for entry in state["spend"] if entry[0] >= cutoff]
        cache.put("state", state)
        return _claude_frame(state, cached_only)


def _codex_usage(events_path, *, cached_only=True, rollout=None, sessions_root=None):
    """Token totals for the Codex rollout log the newest notification points at."""
    rollout = (
        _rollout_path(events_path, sessions_root=sessions_root) if rollout is None else rollout
    )
    if rollout is None:
        return None

    prices = _prices(cached_only=cached_only)
    totals = last = model = limit = None
    cost, spend = 0.0, []
    for record in records(rollout):
        payload = record.get("payload")
        if not isinstance(payload, dict):
            continue
        # A model switched inside the TUI opens the next turn with the new id.
        if record.get("type") == "turn_context" and isinstance(payload.get("model"), str):
            model = payload["model"]
        if payload.get("type") != "token_count":
            continue
        info = payload.get("info")
        if not isinstance(info, dict):
            continue
        if isinstance(info.get("total_token_usage"), dict):
            totals = info["total_token_usage"]
            last = info.get("last_token_usage")
            # Per-turn usage sums exactly to the totals, so pricing turn by turn keeps a
            # mid-session model switch honest and feeds $/h from the same numbers.
            price = _for_model(prices, model)
            if price is None:
                cost = None
            elif cost is not None:
                turn = _turn_cost(price, _codex_counts(last), 0)
                cost += turn
                stamp = _epoch(record.get("timestamp"))
                if stamp is not None:
                    spend.append((stamp, turn))
        limit = _count(info.get("model_context_window")) or limit

    if totals is None:
        return None
    # Codex undercounts turns over 272k tokens, which bill at double rate; rare, skipped.
    return _frame(
        _codex_counts(totals),
        _context(_codex_counts(last)),
        _configured_limit() or limit,
        model,
        cost,
        spend,
    )


def _frame(totals, context, limit, model, cost, spend):
    return {
        **totals,
        "tokens": sum(totals.values()),
        "context": context,
        "limit": limit,
        "model": model,
        "cost": cost,
        "rate": _rate(spend) if cost is not None else None,
    }


def _context(counts):
    """Context used by the last turn. Input-only, matching Claude Code's used_percentage."""
    return counts["input"] + counts["cache_read"] + counts["cache_write"]


def _codex_counts(usage):
    """Codex counts cached prompt tokens inside input_tokens; the columns must not double up."""
    usage = usage if isinstance(usage, dict) else {}
    cache_read = _count(usage.get("cached_input_tokens"))
    return {
        "input": max(_count(usage.get("input_tokens")) - cache_read, 0),
        "output": _count(usage.get("output_tokens")),
        "cache_read": cache_read,
        "cache_write": _count(usage.get("cache_write_input_tokens")),
    }


def _write_1h(usage):
    """The 1-hour slice of cache_creation_input_tokens.

    A 1-hour cache write bills at 2x the base input rate against a 5-minute write's 1.25x,
    so pricing the two as one number undercounts.
    """
    detail = usage.get("cache_creation")
    return _count(detail.get("ephemeral_1h_input_tokens")) if isinstance(detail, dict) else 0


def _turn_cost(price, counts, write_1h):
    """List-price USD for one API call, with write_1h of its cache writes at the 1-hour rate."""
    five_minute = price.get("cache_creation_input_token_cost", 0)
    return (
        counts["input"] * price.get("input_cost_per_token", 0)
        + counts["output"] * price.get("output_cost_per_token", 0)
        + counts["cache_read"] * price.get("cache_read_input_token_cost", 0)
        + max(counts["cache_write"] - write_1h, 0) * five_minute
        + write_1h * price.get("cache_creation_input_token_cost_above_1hr", five_minute)
    )


def _rate(spend):
    """USD/hour over the trailing RATE_WINDOW, or None when no turn carried a timestamp."""
    if not spend:
        return None
    cutoff = time.time() - RATE_WINDOW
    return sum(cost for stamp, cost in spend if stamp >= cutoff) * 3600 / RATE_WINDOW


def _epoch(value):
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value).timestamp()
    except ValueError:
        return None


def _rollout_path(events_path, *, sessions_root=None):
    """The rollout log for the newest notification naming a thread that has one.

    Codex notifies for its own title-generation turns too, but those run on a throwaway
    thread that is never written to disk, so resolving the id filters them out. An id
    matching more than one log is ambiguous and is skipped rather than guessed at.
    """
    for record in reversed(list(records(events_path))):
        thread = record.get("thread-id")
        if not isinstance(thread, str) or not _THREAD_ID.fullmatch(thread):
            continue
        try:
            root = CODEX_SESSIONS_ROOT if sessions_root is None else sessions_root
            matches = list(root.glob(f"*/*/*/rollout-*-{thread}.jsonl"))
        except OSError:
            return None
        if len(matches) == 1:
            return matches[0]
    return None


def model_for_events(events_path):
    """The newest "model" value recorded directly on a hook event. Never raises.

    Claude Code names transcript_path in SessionStart before the transcript file
    exists, so usage_for_events has nothing to read yet; the event itself already
    carries the model.
    """
    model = None
    for record in records(events_path):
        value = record.get("model")
        if isinstance(value, str) and value:
            model = value
    return model


def context_limit(model, *, cached_only=True):
    """The context window for a Claude `model`, or None when nothing covers it.

    An explicit [dashboard] context_limit wins, so an unlisted model is never stuck. Nothing
    Claude Code writes to disk states its window, so it comes from LiteLLM's
    max_input_tokens, falling back to CONTEXT_WINDOWS when the price cache is cold.
    Codex is excluded on purpose: LiteLLM reports the API window (922000 for
    gpt-5.6-terra) while the rollout log states the smaller window the CLI actually
    gives the crew (258400), and the native log is the authoritative one.
    """
    override = _configured_limit()
    if override is not None:
        return override
    if not model or not any(model.startswith(name) for name, _ in models.MODELS["claude"]):
        return None
    price = _for_model(_prices(cached_only=cached_only), model) or {}
    return _count(price.get("max_input_tokens")) or _for_model(CONTEXT_WINDOWS, model)


def _for_model(table, model):
    """The entry of `table` owning `model`.

    Dated ids (claude-haiku-4-5-20251001) extend their base id, so the longest matching
    prefix is the entry that owns them.
    """
    matches = [name for name in table if model and model.startswith(name)]
    return table[max(matches, key=len)] if matches else None


def _prices(*, cached_only=True):
    """Per-token prices for the models we launch, keyed by model id.

    Empty until a cached extract or a [dashboard] prices_file exists, which is how an
    unknown cost stays unknown: the frame renders `$?` rather than a confident $0.
    """
    override = config.text("dashboard", "prices_file")
    if override:
        # Set in a file, not a shell, so nothing has expanded ~ on the way in.
        return _read_json(Path(override).expanduser())
    cache = store.state_root() / "prices.json" if cached_only else _prices_cache()
    if cache is None:
        return {}
    extract = _read_json(cache)
    if not cached_only and (not extract or _age(cache) > PRICES_TTL):
        _start_refresh(cache)
    return extract


def _prices_cache():
    try:
        return store.private_dir(store.state_root()) / "prices.json"
    except (CaptainError, OSError):
        return None


def _age(path):
    try:
        return time.time() - path.stat().st_mtime
    except OSError:
        return PRICES_TTL + 1


_refresh_lock = threading.Lock()
_refreshed = False


def _start_refresh(cache):
    """Refresh off the refresh loop, so no frame ever waits on the network."""
    global _refreshed
    with _refresh_lock:
        if _refreshed:
            return
        # ponytail: one attempt per process, so an offline dashboard does not retry every
        # frame; restart it to try again once the network is back.
        _refreshed = True
    threading.Thread(target=_refresh_prices, args=(cache,), daemon=True).start()


def _refresh_prices(cache):
    """Keep only the models models.MODELS launches; the published file is 2.8MB of 4300."""
    launchable = {model for entries in models.MODELS.values() for model, _ in entries}
    try:
        with urllib.request.urlopen(PRICES_URL, timeout=30) as response:  # noqa: S310
            table = json.loads(response.read().decode("utf-8"))
        extract = {
            name: {key: entry[key] for key in _PRICE_KEYS if key in entry}
            for name, entry in table.items()
            if name in launchable and isinstance(entry, dict)
        }
        if extract:
            store.write_json(cache, extract)
    except Exception:
        # A price refresh must never surface a traceback into the dashboard pane.
        return


def _read_json(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _configured_limit():
    """[dashboard] context_limit, or None when it is left at 0 to be derived."""
    return config.lookup("dashboard", "context_limit", kind=int) or None


def _transcript_paths(events_path):
    """Every transcript the events file has named, oldest first, deduplicated.

    A crew that runs /clear gets a new session id and a new transcript file; the spend
    before it only exists in the earlier one, and the total must never shrink.
    """
    paths = {}
    for record in records(events_path):
        if record.get("provider") not in {None, "claude"}:
            continue
        path = record.get("transcript_path")
        if isinstance(path, str) and path:
            paths[path] = None
    return list(paths)


def journal(path, max_bytes=JOURNAL_BYTES):
    """Captain-written JSONL evidence: regular file, bounded, every line an object."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise CaptainError(f"Cannot read journal {path}: {exc}") from exc
    try:
        with os.fdopen(fd, "rb") as file:
            if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                raise CaptainError(f"Journal is not a regular file: {path}")
            data = file.read(max_bytes + 1)
    except OSError as exc:
        raise CaptainError(f"Cannot read journal {path}: {exc}") from exc
    if len(data) > max_bytes:
        raise CaptainError(f"Journal exceeds {max_bytes} bytes: {path}")
    result = []
    for line in data.decode("utf-8", errors="replace").splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            record = None
        if not isinstance(record, dict):
            raise CaptainError(f"Journal line is malformed: {path}")
        result.append(record)
    return result


def records(path, *, required_key=None):
    """Yield JSONL objects, optionally skipping lines that cannot contain a required key."""
    marker = json.dumps(required_key) if required_key is not None else None
    try:
        with Path(path).open(encoding="utf-8", errors="replace") as handle:
            for line in handle:
                # Escaped keys still need decoding; tool results usually need none.
                if marker is not None and marker not in line and "\\u" not in line:
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if isinstance(record, dict):
                    yield record
    except OSError:
        return


def _count(value):
    return value if isinstance(value, int) and not isinstance(value, bool) else 0
