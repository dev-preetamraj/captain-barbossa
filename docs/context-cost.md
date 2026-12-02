---
title: Context and cost
description: Understand launch context, repeated token usage, and ways to reduce unnecessary model spend.
section: Guides
order: 16
---

A captain carries native CLI instructions, project context, and Captain's role instructions before it starts your task. This page helps you reduce unnecessary context and interpret the resulting usage.

## What fills the context

The native CLI supplies its system prompt and tool definitions, and may load project rulebooks, skills, extensions, or MCP tools according to its own configuration. Captain adds role instructions and a recovery digest; registered plugins can add separate context sections.

The captain's launch instructions give it one task-routing checklist and point it to `captain inspect --help` for bounded reads.
Crew instructions define the session command prefix once for use in standalone commands.

These costs depend on the provider, CLI version, installed tools, and project. There is no fixed token floor or guaranteed percentage saving across installations. Historical measurements from one Claude Code installation are not current product limits.

## Reduce unnecessary input

1. Keep project instructions concise and remove duplicated rules.
2. Disable unused native CLI plugins, skills, and connectors through that CLI's configuration. Tool restrictions do not necessarily remove tool descriptions from the prompt.
3. Keep plugin context focused on what each role needs. Launch with `captain --no-plugins` when you explicitly want a session without plugin context or plugin command denials.
4. Delegate a bounded task with the files and question it needs rather than copying the captain's entire conversation.

Native CLI tool-selection flags are provider-specific, not Captain flags. Check the installed CLI's documentation before changing them; removing tools can also remove capabilities the captain needs.

## Choose the right execution path

Use `captain do` for concrete Git operations and declared Makefile targets that need no model judgment. Delegated read-only research defaults to background crew; `quiet` is an explicit synchronous option for a bounded turn. Writable or interactive work may need foreground crew.

Crew default to the `cheap` tier. Choose a stronger tier when the task needs more reasoning, not simply because the task matters. Each recruited model has its own launch context, so more crew do not automatically mean lower cost.

## Read usage correctly

The dashboard's `CTX NOW` describes current context occupancy, while `CUM TOK` counts tokens across calls. Repeated calls can reuse the same context, including cached input, so cumulative tokens can greatly exceed the model's context window.

Dollar values are estimates or native usage reports, not your subscription bill. Unknown prices and missing usage remain visibly unknown. Compare both cumulative spend and the trailing rate when deciding whether another crew is worthwhile.

## Reference

| Input | Limit or default |
| --- | --- |
| Recovery digest | Launch budget of 32,000 characters; plugin sections are appended separately |
| Plugin context per plugin and role | 16,384 UTF-8 bytes by default, including section formatting |
| User-approved plugin allowance | 1 through 30,720 bytes in the home registration |
| All plugin sections in one launch | 32,768 bytes total; sections that do not fit are omitted whole |
| Crew model | `cheap`, unless settings, a selected profile, or flags override it |

Bytes, characters, and model tokens are different units. Plugin byte limits are not token estimates; on Linux, an oversized Codex startup argument can shorten the recovery digest further while preserving plugin sections.

## See also

- [Dashboard](dashboard.md)
- [Models and tiers](models.md)
- [Plugins](plugins.md)
- [When to recruit](when-to-recruit.md)
- [Quiet turns](quiet.md)
