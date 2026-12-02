"""Per-agent model tables and text matching for crew launches."""

import json
import re
from collections import Counter
from difflib import get_close_matches
from functools import lru_cache

from ..foundation import config, runtime
from ..foundation.runtime import CaptainError

# Cheapest to strongest per agent CLI; aliases are the short names people say.
MODELS = {
    "claude": (
        ("claude-haiku-5-5", ("haiku",)),
        ("claude-sonnet-5-5", ("sonnet",)),
        ("claude-opus-5-5", ("opus",)),
        ("claude-fable-5-1", ("fable-5.1",)),
        ("claude-fable-5-2", ("fable", "fable-5.2")),
    ),
    # Keep explicit IDs for older builds; bare aliases follow the newest picker entries.
    "codex": (
        ("gpt-5.6-luna", ()),
        ("gpt-5.6-terra", ()),
        ("gpt-5.6-sol", ()),
        ("gpt-6-luna", ("luna",)),
        ("gpt-6-sol", ()),
        ("gpt-6.1-terra", ("terra",)),
        ("gpt-6.1-sol", ()),
        ("gpt-6-astra", ()),
        ("gpt-6.2-sol", ("sol",)),
        ("gpt-6.2-astra", ("astra",)),
    ),
    # Aliases are the labels Grok shows and echoes when it confirms a switch ("Grok 4.6").
    "grok": (
        ("grok-4.5", ("grok 4.5",)),
        ("grok-4.7-build-fast", ("grok 4.7 build fast",)),
        ("grok-4.6", ("grok 4.6",)),
        ("grok-4.7", ("grok 4.7",)),
    ),
}

# pi is absent above on purpose: it is provider-agnostic, so its catalog is whatever
# the user has authenticated locally and is discovered by pi_models() instead.
PROVIDERS = ("claude", "codex", "pi", "grok")
# pi connects the user's MCP servers by default; their tools are outside any gate.
PI_NO_MCP = ("--no-mcp", "--exclude-tools", "mcp__*")
# The stop reasons pi reports for a turn the model actually finished.
PI_SETTLED = ("stop", "end_turn")
# No hook or notify mechanism, so crew state comes from Herdr's own agent status and the
# pane, and a switch or a mail doorbell has to read the composer to know it is safe.
HOOKLESS = ("pi", "grok")
# Providers whose own hook can hand mail to their own model, so the body never crosses a
# terminal. Codex's notify marks a turn boundary but cannot return context, so it stays out.
HOOK_DELIVERED = ("claude",)
# Provider-neutral tiers: the captain picks one from the task, each CLI resolves its own.
# defaults.toml is the one source for these, so settings can layer over the same values.
TIERS = {provider: dict(tiers) for provider, tiers in config.defaults()["models"].items()}
TIER_NAMES = ("cheap", "mid", "strong")
# pi's catalog carries no price or capability signal (a local 3B model advertises the same
# columns as a frontier one), so its tiers come from families ranked here: the first of these
# whose whole shipped tier set pi serves, else Gemini, else [models.pi] must name them.
PI_FAMILIES = ("claude", "codex", "grok")
# The one family pi serves that MODELS does not rank: lite is cheap, flash mid, pro strong,
# newest version, stable over preview. Variants (image, live, customtools) never match.
GEMINI_TIERS = {"flash-lite": "cheap", "flash": "mid", "pro": "strong"}
GEMINI_ID = re.compile(r"gemini-(\d+(?:\.\d+)*)-(.+)")


CODEX_VERSION = r"codex-cli (\d+)\.(\d+)\.(\d+)\s*"
CLAUDE_VERSION = r"(\d+)\.(\d+)\.(\d+) \(Claude Code\)\s*"


def _cli_version(binary, pattern) -> tuple[int, ...]:
    """`binary --version` parsed by `pattern` (three groups); empty when unknown."""
    try:
        result = runtime.subprocess.run(
            [runtime.executable(binary), "--version"],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (CaptainError, *runtime.HERDR_ERRORS):
        return ()
    return _parse_version(pattern, result.stdout) if result.returncode == 0 else ()


def _parse_version(pattern, banner: str) -> tuple[int, ...]:
    match = re.fullmatch(pattern, banner)
    return tuple(map(int, match.groups())) if match else ()


@lru_cache(maxsize=1)
def _codex_version() -> tuple[int, ...]:
    return _cli_version("codex", CODEX_VERSION)


@lru_cache(maxsize=1)
def _claude_version() -> tuple[int, ...]:
    return _cli_version("claude", CLAUDE_VERSION)


def _codex_at_least(floor, version: str | None) -> bool:
    return (
        _codex_version() if version is None else _parse_version(CODEX_VERSION, version)
    ) >= floor


def codex_stop_hooks(version: str | None = None) -> bool:
    """Conservative floor verified against rust-v0.164.0 hooks/src/schema.rs."""
    return _codex_at_least((0, 164, 0), version)


def codex_post_tool_hooks(version: str | None = None) -> bool:
    """Conservative floor verified for apply_patch's PostToolUse payload."""
    return _codex_at_least((0, 172, 0), version)


def codex_blocks_on_hook_failure(version: str | None = None) -> bool:
    """Codex supports a hook's `onFailure` from rust-v0.173.0."""
    return _codex_at_least((0, 173, 0), version)


def claude_blocks_on_hook_failure() -> bool:
    """Claude Code supports a hook's `onFailure` from 2.1.295."""
    return _claude_version() >= (2, 1, 295)


@lru_cache(maxsize=1)
def pi_models():
    """This pi install's authenticated models, in pi's own order; pi_tiers() ranks them.

    `pi --list-models` prints a fixed-width table (provider, model, context, max-out,
    thinking, images). IDs are `provider/model`, the exact form pi's --model and /model
    accept without opening their picker.
    """
    try:
        result = runtime.subprocess.run(
            [runtime.executable("pi"), "--list-models"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        failure = result.stderr.strip() if result.returncode else ""
    except runtime.HERDR_ERRORS as exc:
        failure = str(exc) or exc.__class__.__name__
        result = None
    rows = []
    for line in result.stdout.splitlines() if result else ():
        fields = line.split()
        if len(fields) < 5 or fields[0] == "provider":
            continue
        rows.append((fields[0], fields[1]))
    if failure or not rows:
        detail = f": {failure.rstrip('.')}" if failure else ""
        raise CaptainError(
            f"Could not read pi's model list{detail}. "
            "Run `pi --list-models` yourself to check pi is installed and a provider "
            "is authenticated."
        )
    bare = Counter(model for _, model in rows)
    # The short name is an alias only when one provider offers it; otherwise it stays
    # ambiguous so resolve_model asks rather than guessing a provider.
    return tuple(
        (f"{provider}/{model}", (model,) if bare[model] == 1 else ()) for provider, model in rows
    )


def pi_tiers():
    """Infer pi tiers from supported families without falling back past newer Gemini models."""
    served = {}
    for model_id in model_ids("pi"):
        served.setdefault(model_id.partition("/")[2], model_id)
    for family in PI_FAMILIES:
        if all(model in served for model in TIERS[family].values()):
            return {tier: served[model] for tier, model in TIERS[family].items()}
    newest = {}
    newest_unranked = ()
    for model, model_id in served.items():
        match = GEMINI_ID.fullmatch(model)
        if not match:
            continue
        version = tuple(map(int, match[1].split(".")))
        variant = match[2]
        tier = GEMINI_TIERS.get(variant.removesuffix("-preview"))
        if tier is None:
            newest_unranked = max(newest_unranked, version)
            continue
        rank = (version, not variant.endswith("-preview"))
        newest[tier] = max(newest.get(tier, (rank, model_id)), (rank, model_id))
    if newest_unranked > max((rank[0] for rank, _ in newest.values()), default=()):
        version_label = ".".join(map(str, newest_unranked))
        raise CaptainError(
            f"Cannot infer pi tiers for Gemini {version_label}. "
            "Pin the tiers you use under [models.pi] in .captain/settings.toml "
            "or pass --model a full provider/model ID."
        )
    return {tier: newest[tier][1] for tier in TIER_NAMES} if len(newest) == 3 else {}


def models_for(provider):
    return pi_models() if provider == "pi" else MODELS[provider]


def tiers_for(provider: str, *, requested: tuple[str, ...] = TIER_NAMES) -> dict[str, str]:
    """Resolve configured tiers before inferring defaults for any remaining tiers."""
    choices = {tier: config.text("models", provider, tier) for tier in requested}
    overrides = {}
    if any(choices.values()):
        names = {
            name: model for model, aliases in models_for(provider) for name in (model, *aliases)
        }
        overrides = {
            tier: names.get(normalized(choice), choice)
            for tier, choice in choices.items()
            if choice
        }
    if len(overrides) == len(requested):
        return overrides
    defaults = pi_tiers() if provider == "pi" else TIERS[provider]
    tiers = defaults | overrides
    missing = [tier for tier in requested if tier not in tiers]
    if missing:
        raise CaptainError(
            f"Cannot rank pi's models into tiers: none of the {', '.join(PI_FAMILIES)} or "
            f"gemini families it knows is fully authenticated. Set {', '.join(missing)} "
            "under [models.pi] in .captain/settings.toml to IDs from `pi --list-models`, "
            "or pass --model a full provider/model ID."
        )
    return {tier: tiers[tier] for tier in requested}


def model_ids(provider):
    return [model for model, _ in models_for(provider)]


def model_names(provider, model):
    """A model's ID and aliases, for matching a native CLI's own confirmation text."""
    for name, aliases in models_for(provider):
        if name == model:
            return (name, *aliases)
    return (model,)


def claude_label(model):
    """How Claude Code's own picker lists a model ID: "claude-haiku-4-5" is "Haiku 4.5".

    Its rows carry display names, and several versions of one family at once, so picking
    a row needs the version too: an alias alone also matches "Opus 4.7" for opus.
    """
    family, _, version = model.removeprefix("claude-").partition("-")
    return f"{family} {version.replace('-', '.')}".strip()


def normalized(text):
    """Free text as a lookup key: casefolded, with spaces and underscores as dashes."""
    return "-".join(text.casefold().split()).replace("_", "-").strip("-")


def resolve_model(provider, text):
    """Map a tier or free text to a model ID for provider, or raise listing the options."""
    # A blank or unset setting is a user mistake to report, not a crash: None reaches
    # here whenever a settings key is left empty.
    wanted = normalized(text or "")
    if wanted in TIER_NAMES:
        return tiers_for(provider, requested=(wanted,))[wanted]
    names = {}
    for model, aliases in models_for(provider):
        for name in (model, *aliases):
            names[name] = model
    if not wanted:
        raise CaptainError(
            f"Provide a tier ({'|'.join(TIER_NAMES)}) or model name. "
            f"{provider} models: {', '.join(model_ids(provider))}."
        )
    if wanted in names:
        return names[wanted]
    for match, fuzzy in (
        ([name for name in names if name.startswith(wanted)], False),
        ([name for name in names if wanted in name], False),
        (get_close_matches(wanted, list(names), n=3, cutoff=0.6), True),
    ):
        found = list(dict.fromkeys(names[name] for name in match))
        if len(found) == 1:
            return found[0]
        # A real prefix/substring match naming several models is genuinely ambiguous;
        # several merely-similar spellings are not a match at all, just a bad guess.
        if len(found) > 1 and not fuzzy:
            raise CaptainError(
                f"Model '{text}' is ambiguous for {provider}: {', '.join(found)}. Ask the user which."
            )
    raise CaptainError(
        f"No {provider} model matches '{text}'. Tiers: {', '.join(TIER_NAMES)}. "
        f"Options: {', '.join(model_ids(provider))}."
    )


def chosen_model(provider, flag, *setting):
    """(model ID, where it came from): the flag, else the setting at names, one resolution."""
    if flag:
        return resolve_model(provider, flag), f"--model {flag}"
    wanted = config.text(*setting)
    where = config.source(*setting) or "defaults.toml"
    label = f"[{setting[0]}] {'.'.join(setting[1:])}"
    return resolve_model(provider, wanted), f"{label} = {wanted!r} from {where}"


def native_model_args(provider, model):
    if not model:
        return []
    return ["-m", model] if provider == "codex" else ["--model", model]


def headless_argv(
    provider, binary, task, *, writable=False, add_dirs=(), model=None, isolated=False
):
    """The whole literal argv for one paneless turn, built per provider, never composed.

    Each CLI gets the strongest gate it actually has rather than one forced shape, and
    every element here is written by this function: nothing a caller passes becomes a flag.
    `isolated` (background crew, pi only) also drops pi's extensions, MCP and other
    executable resources; quiet leaves it off and is unchanged. `add_dirs` are extra read
    directories for a read-only turn and, for a writable one, the writable directories
    outside the checkout.
    """
    if provider == "claude":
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
        return argv + native_model_args(provider, model)
    if provider == "codex":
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
            *native_model_args(provider, model),
            task,
        ]
    if provider == "grok":
        argv = [binary, "--trust", "-p", task, "--output-format", "json"]
        argv += ["--permission-mode", "dontAsk", "--deny", "Bash"]
        if not writable:
            argv += ["--deny", "Write", "--deny", "Edit"]
        return argv + native_model_args(provider, model)
    # pi silently drops a tool name it does not know, so only names pi documents are used.
    tools = "read,write,edit" if writable else "read"
    # pi 1.1 docs/cli.md: --tools keeps MCP tools, and extensions bring their own tools.
    isolation = [
        "--no-extensions",
        *PI_NO_MCP,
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
        *native_model_args(provider, model),
        task,
    ]


def _lines(stdout):
    for line in stdout.splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                yield json.loads(line)
            except ValueError:
                continue


def _incomplete(provider, model, detail):
    turn = f"The {provider} turn on {model or 'its default model'}"
    raise CaptainError(f"{turn} did not complete: {detail or 'no result document'}")


def headless_report(provider, stdout, model=None):
    """One turn's own text and a cost note, accepted only from a complete success.

    Every provider exits 0 on some failed turn - pi does it for every provider error - so
    the result document decides and the exit status never does. A shape this does not
    recognise is a failure, so a half-finished turn can never read as an answer.
    """
    if provider in ("claude", "grok"):
        try:
            payload = json.loads(stdout)
        except ValueError:
            payload = None
        if not isinstance(payload, dict):
            _incomplete(provider, model, stdout[-400:])
        if provider == "claude":
            done = (
                payload.get("type") == "result"
                and payload.get("subtype") == "success"
                and payload.get("is_error") is False
                and isinstance(payload.get("result"), str)
            )
            text = payload.get("result")
        else:
            done = payload.get("stopReason") == "end_turn" and isinstance(payload.get("text"), str)
            text = payload.get("text")
        if not done or not str(text).strip():
            _incomplete(
                provider, model, str(payload.get("message") or payload.get("subtype") or text)
            )
        return text, _note(payload.get("num_turns"), payload.get("total_cost_usd"))
    if provider == "codex":
        messages, settled, failure = [], None, None
        for event in _lines(stdout):
            kind, item = event.get("type"), event.get("item") or {}
            if kind == "item.completed" and item.get("type") == "agent_message":
                messages.append(item.get("text") or "")
            elif kind == "turn.completed":
                settled = event.get("usage") or {}
            elif kind in ("turn.failed", "error"):
                failure = (event.get("error") or {}).get("message") or event.get("message")
        if settled is None or not messages or not messages[-1].strip():
            _incomplete(provider, model, failure)
        # Codex narrates before it answers, so the last message is the answer.
        return messages[-1], _note(None, None, settled.get("output_tokens"))
    final = None
    for event in _lines(stdout):
        if event.get("type") == "turn_end":
            final = event.get("message") or {}
    if final is None:
        _incomplete(provider, model, None)
    # pi relays its provider's own word: a live xai turn finished with "stop", and the
    # values that must never read as an answer are "error", "toolUse" and a truncation.
    if final.get("stopReason") not in PI_SETTLED:
        diagnostics = final.get("diagnostics") or [{}]
        _incomplete(
            provider,
            model,
            final.get("errorMessage")
            or (diagnostics[-1].get("error") or {}).get("message")
            or final.get("stopReason"),
        )
    text = "".join(
        block.get("text") or "" for block in final.get("content") or [] if isinstance(block, dict)
    )
    if not text.strip():
        _incomplete(provider, model, "the turn ended with no text")
    usage = final.get("usage") or {}
    return text, _note(None, (usage.get("cost") or {}).get("total"), usage.get("totalTokens"))


def _note(turns, cost, tokens=None):
    """The one line of spend a paneless turn owes the captain, from whatever it reported."""
    parts = [f"{turns} turns" if turns else None]
    parts += [f"${cost:.4f}" if isinstance(cost, (int, float)) and cost else None]
    parts += [f"{tokens} output tokens" if tokens else None]
    return "(" + ", ".join(part for part in parts if part) + ")" if any(parts) else ""
