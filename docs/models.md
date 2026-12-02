---
title: Models and tiers
description: Choose a provider-neutral tier or resolve a model name for captain and crew.
section: Concepts
order: 8
---

Use tiers to choose a model for the complexity of an assignment, or select a model ID directly. This page covers defaults, overrides, and name matching for all four providers.

## Choose a tier

Crew default to `[crew] model = "cheap"` unless a flag or selected profile overrides it. Use `cheap` for focused work following an existing pattern, `mid` for a normal feature, and `strong` for design, difficult debugging, or long-context work.

Retier when the work changes, rather than using importance alone to choose the most expensive tier:

```sh
captain crew --task "Debug the failure" --model strong
captain model Jack strong
captain model Will cheap
```

A model in Captain's catalog is not a guarantee of native availability. A pane-driven switch must be confirmed by the native CLI; an unavailable picker entry fails rather than recording a switch that did not happen.

## How resolution works

A `--model`/`[models.*]` value is a tier (`cheap`, `mid`, `strong`), a model ID, or
an alias. Resolution tries, in order: an exact tier name, an exact ID or alias, a
real prefix match, a real substring match, then a close-spelling guess. A real
prefix or substring match naming more than one model is ambiguous and asks which
one you meant. A close-spelling guess that is ambiguous is not treated as a match
at all; it falls through to "no model matches", listing the valid IDs, since a
guess that is merely similar to several models was never really one of them.

A tier value that matches no known model (literal ID typo, or a model this release
does not yet know about) is kept as-is and passed to the CLI literally, so a model
newer than this release still works; see
[settings](settings.md). In contrast, `[captain] model` resolves before launch and rejects unknown names.

```toml
[models.claude]
cheap = "fable"

[captain]
model = "strong"
```

## Reference

`captain models [--agent claude|codex|pi|grok]` prints Captain's catalog first, then each tier's model or an explanation if that tier is unresolved.
For pi it discovers the authenticated models on this machine.

### Claude Code

Captain's known IDs and aliases:

| Tier (shipped default) | ID | Alias |
| --- | --- | --- |
| `cheap` | `claude-haiku-5-5` | `haiku` |
| `mid` | `claude-sonnet-5-5` | `sonnet` |
| `strong` | `claude-opus-5-5` | `opus` |
| (none) | `claude-fable-5-1` | `fable 5.1` |
| (none) | `claude-fable-5-2` | `fable`, `fable 5.2` |

### Codex

Bare aliases follow the newest entries in Captain's catalog; older models remain reachable by full ID. The shipped tiers need not track the newest alias.

| Tier (shipped default) | ID | Alias |
| --- | --- | --- |
| `cheap` | `gpt-5.6-luna` | none |
| none | `gpt-5.6-terra` | none |
| `mid` | `gpt-5.6-sol` | none |
| none | `gpt-6-luna` | `luna` |
| none | `gpt-6-sol` | none |
| none | `gpt-6.1-terra` | `terra` |
| none | `gpt-6.1-sol` | none |
| `strong` | `gpt-6-astra` | none |
| none | `gpt-6.2-sol` | `sol` |
| none | `gpt-6.2-astra` | `astra` |

### Grok

Captain's known IDs and aliases:

| Tier (shipped default) | ID | Alias |
| --- | --- | --- |
| `cheap` | `grok-4.7-build-fast` | `grok 4.7 build fast` |
| `mid` | `grok-4.6` | `grok 4.6` |
| `strong` | `grok-4.7` | `grok 4.7` |
| (none) | `grok-4.5` | `grok 4.5` |

Aliases are the labels Grok's own CLI shows and echoes back on a switch.

### pi

Not shipped: pi is provider-agnostic, so its catalog is whatever this install has
authenticated, read from `pi --list-models`. That table gives no price, and its
capability columns cannot tell a local 3B model from a frontier one, so tiers are
not ranked from it. Instead, in order:

1. The first of `claude`, `codex`, `grok` whose whole shipped tier set pi serves
   (under any pi provider) gives the tiers, e.g. `openai-codex/gpt-5.6-luna`,
   `openai-codex/gpt-5.6-sol`, `openai-codex/gpt-6-astra`.
2. Otherwise Gemini: the newest `flash-lite` is `cheap`, the newest `flash` is
   `mid`, the newest `pro` is `strong`, preferring a stable release over a preview
   of the same version. Variants such as `-image`, `-live` and `-latest` never match.
   When newer Gemini models have names Captain cannot rank, such as Gemini 4's `argon` and `neon`, Gemini tier inference stops.
   Pin the tiers you use under `[models.pi]`.
3. Otherwise asking for a tier fails and names the `[models.pi]` keys to set. A
   full `provider/model` ID still works with `--model`.

A local model (`ollama/...`) therefore never becomes a tier unless you pin it. Run
`captain models --agent pi` for the live list. A `[models.pi]` table in settings
overrides any tier, using pi's `provider/model` IDs or an unambiguous short name.
Each pinned tier can resolve independently, even when pi's catalog gives Captain too little information to infer the other tiers.

## See also

- [Settings](settings.md)
- [Crew](crew.md)
- [Context and cost](context-cost.md)
