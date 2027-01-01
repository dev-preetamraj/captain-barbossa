---
title: Overview
description: Run a native agent as captain and delegate work to crew in Herdr or the background.
section: Getting started
order: 1
---
Captain Barbossa launches a native agent CLI as your captain, which recruits crew for delegated work. Start here to understand the roles before launching a session.

## One captain, many crew

The captain is the agent you talk to. It recruits crew, assigns tasks and paths, answers questions, waits for reports, and retires completed crew. Crew cannot recruit other crew.

Captain and crew use Claude Code, Codex, pi, or Grok with their own authentication. Terminal sessions run in [Herdr](https://herdr.dev), preferably the desktop app, or in the Herdr TUI; a pi RPC launch plan also supports a pane-free captain host. Foreground crew have native terminal interfaces; supported read-only background crew have no pane. See [Start in the Herdr desktop app](captain.md#start-in-the-herdr-desktop-app) for the app's current limits.

The optional [side panel](captain.md#side-panel) lets you open crew terminals
and background reports, check session usage, and review changes without
leaving the captain's tab. It is off by default.

Crew share your checkout by default, including dirty, staged, and untracked files. Give simultaneous writers disjoint files. Optional isolated worktrees keep writable results separate until reviewed and applied.

## Spend models on judgment

Deterministic operations use `captain inspect` for bounded reads and `captain do` for Git writes and declared Makefile targets. Neither needs a model. Delegated research, review, and code questions default to tracked background crew; writable work normally uses foreground crew. One bounded edit can use `captain quiet --write`.

The configured crew model defaults to `cheap`. The captain can choose a stronger tier for harder work. An optional plain-text dashboard separates live context from cumulative token usage and cost.

```sh
captain --agent codex
```

Then ask the captain to recruit a reviewer or implement a focused change. Read-only background execution supports Codex and pi; the captain asks rather than silently switching an unsupported provider.

## Durable coordination

Assignments carry ownership, grants, questions, and reports. Native inactivity is not completion: a crew must explicitly finish its assignment. Notifications repeat until acknowledged, and stored session state supports recovery after a captain restart.

There is no persistent coordination daemon or tmux layer. Managed owners supervise protocol and background runs. Runtime state lives outside the repository, with curated repo memory in `.captain/graph.json` as the deliberate exception.

## See also

- [Install](install.md)
- [Quickstart](quickstart.md)
- [Crew](crew.md)
- [When to recruit](when-to-recruit.md)
- [CLI reference](cli.md)
