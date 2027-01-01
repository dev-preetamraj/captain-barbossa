---
title: Quiet turns
description: Run one bounded headless model turn without a pane, assignment, or wait delivery.
section: Concepts
order: 10
---

`captain quiet` runs one synchronous model turn and prints its report without creating a crew or pane. Use it when you can give the whole instruction now and one answer ends the task.

## Run a bounded turn

```sh
captain quiet --task "Does anything else call parse_header?"
captain quiet --task "Draft a commit message" --diff staged
captain quiet --task "Review this diff against AGENTS.md" --diff worktree
captain quiet --task "Explain this traceback: ..." --model mid
captain quiet --task "Fix the typo in the heading" --write docs/quickstart.md
captain quiet --profile writing --task "Draft release notes" --diff staged
```

`--profile NAME` puts a [skill profile](profiles.md) between the quiet instructions and your task.

A captain must already exist in the session: quiet borrows its provider and resolves the requested model for that provider. It uses `[crew] model`, shipped as `cheap`, when `--model` is omitted.

The captain's instructions default delegated read-only research and review to background crew, even for a bounded task. Quiet is an explicit synchronous opt-in; `quiet --write` supports a bounded edit. Use foreground crew when the work needs steering or native startup prompts.

## Supply the input

Name the files and symbols the turn should inspect instead of pasting their contents. `--diff worktree` or `--diff staged` appends a diff, capped at 6,000 characters with a truncation notice. Codex has a shell in its headless path; the other providers do not receive a shell through Captain's built-in tool selection, so `--diff` works consistently across them.

Read-only turns receive the session directory as an additional read location where the provider needs one. `--read DIR` adds other read locations; it cannot be combined with `--write`.

## Understand the boundaries

Without `--write`, Captain selects the provider's read-only sandbox or tools. With it, the prompt names the allowed paths and instructs the model to leave edits unstaged. These named paths are not a per-file sandbox: the provider's write access can cover the checkout or added directories.

Outside-checkout directories can be write targets. An outside file is refused because granting its parent would expose unowned sibling files. An editing turn is not explicitly handed the session directory. These are guardrails, not a general filesystem security boundary.

For pi, ordinary quiet turns restrict built-in tools but do not disable all extensions or MCP tools. When plugin denials are active, pi uses the isolated path, disabling those additional resources. Claude and Grok quiet turns also keep your native configuration: a headless Claude turn still runs your hooks and settings allow rules, and Grok has no flag to drop its MCP servers and plugins. Review your native configuration before relying on tool restrictions.

Quiet gets no plugin context. Active plugin denials refuse Codex quiet turns with `[plugin-ungated]`; other supported paths enforce restrictions through their tool selection or permission mode.

## Read the result

The report is printed directly, with no assignment, crew identity, or `wait` delivery. Captain parses the native result rather than inventing a successful answer for an incomplete turn.

The session's `events/captain.jsonl` records the command, exit code, and the last 4,000 characters of output. A recording failure is surfaced as an error; recording happens after execution, not as a guarantee that an unlogged action could never have run.

Background crew also need no pane, but retain a named crew, an assignment, a report, and acknowledged deliveries. Use them when the captain should continue working while the result is pending.

## Reference

| Flag | Meaning | Default |
| --- | --- | --- |
| `--task TEXT` | Complete instruction | Required |
| `--diff worktree\|staged` | Append the selected diff | None |
| `--write PATH` | Named edit target; repeatable | Read-only |
| `--read DIR` | Additional read location; repeatable, incompatible with `--write` | None |
| `--model MODEL` | Tier or model for the captain's provider | `[crew] model`, shipped as `cheap` |
| `--timeout SECONDS` | Positive execution timeout | `900` |

## See also

- [When to recruit](when-to-recruit.md)
- [Crew](crew.md)
- [Models and tiers](models.md)
- [Plugins](plugins.md)
