---
title: The captain
description: Launch, name, recover, and resume captain sessions in a terminal or a pi RPC host.
section: Concepts
order: 4
---
The captain is the native agent you talk to and the only role allowed to recruit crew. This page covers terminal launches, durable session state, and pane-free integration.

## Start a terminal captain

```sh
captain --agent claude
captain --agent codex
captain --agent pi
captain --agent grok
captain --prompt "Inspect this project"
```

Launch from an interactive Herdr terminal in your project. The tab becomes **Captain Barbossa** and the chosen native CLI receives captain instructions. If you omit `--agent`, `[captain] agent` applies; its shipped empty value prompts for a choice. `[captain] model` can select a model, while its empty default leaves the native CLI's model unchanged.

Outside Herdr, the interactive bootstrap can offer to create a workspace. Captain keeps the provider's native input, authentication, history, and permissions.

## What a session holds

A session binds the project, workspace, crew roster, assignments, mail, and memory. Print its ID before restarting:

```sh
captain session
captain --session <session-id>
```

Terminal restart restores coordination state into a fresh native conversation, not the provider transcript. Launch and recovery include a bounded digest of preferences, session title, completed reports, memory, assignments, questions, deliveries, and queued mail. Active plugin context follows the digest.

```sh
captain recover
captain wait --all --json --timeout 0
```

`recover` reads stored state without polling or acknowledging crew. The nonblocking fleet wait checks fresh notifications. Ordinary terminal session use must match its project and Herdr workspace; dead-workspace dismissal has a separate recovery path.

## Naming and resuming sessions

```sh
captain --rename "auth refactor"
captain --resume
captain --resume "auth refactor"
```

`--resume` opens a searchable picker in a terminal or prints a list otherwise. A name shared by multiple sessions is ambiguous; use the ID. Resuming starts from the recorded project root, subject to session validation. Rename and resume do not combine with a subcommand.

The captain's instructions ask it to title an unnamed session from the first task using `--rename TITLE --if-unnamed`. That conditional flag preserves a title you already chose.

## Pane-free launch plans

```sh
captain launch-plan --agent pi --model MODEL
captain launch-plan --agent pi --session <session-id>
```

This prints a versioned JSON plan for a desktop host to start `pi --mode rpc` over pipes. It starts no process and needs neither a TTY nor a Herdr pane. Only pi is supported; failures are structured JSON with a nonzero exit.

A new plan needs a model choice, either explicit or configured. Resuming an existing plan can omit the model to retain pi's saved choice. Unlike a terminal restart, `launch-plan --session ID` requires the exact recorded native pi session file and resumes that conversation or fails.

The `env` object contains overrides only, not inherited credentials; `null` means unset. Foreground crew still need Herdr; supported background crew do not need a pane.

## Commands from another shell

```sh
captain --session <session-id> memory show
captain --session <session-id> status
```

Use the project and workspace belonging to that session for ordinary terminal operations. The captain alone recruits, reassigns, grants flagged commands, answers questions, and dismisses crew. Crew forward delegation requests to it rather than spawning agents.

## Reference

| Launch option | Effect |
| --- | --- |
| `--agent claude\|codex\|pi\|grok` | Override the configured captain CLI |
| `--prompt TEXT` | Supply the initial task |
| `--session ID` | Select existing coordination state |
| `--resume [NAME_OR_ID]` | List, select, or resume a project session |
| `--rename NAME` | Name the selected session |
| `--if-unnamed` | Rename only if no title exists |
| `--no-plugins` | Disable plugin context and crew denials for this launch |
| `--no-dashboard` | Skip an enabled dashboard |
| `launch-plan --model MODEL` | Choose the pi RPC model |
| `launch-plan --effort LEVEL` | Set pi RPC reasoning effort |

## See also

- [Install](install.md)
- [Crew](crew.md)
- [Memory](memory.md)
- [Settings](settings.md)
- [Plugins](plugins.md)
