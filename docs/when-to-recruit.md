---
title: When to recruit
description: Choose deterministic commands, background crew, quiet turns, or foreground crew according to the work.
section: Concepts
order: 9
---
Use a model for judgment, not for operations whose inputs already determine the result. This guide helps captains choose the smallest execution path that fits the user's request.

## Choose by the work

| Work | Path |
| --- | --- |
| Deterministic local read | `captain inspect` |
| Authorized Git write or declared Makefile target | `captain do` |
| Delegated research, review, exploration, or code question | `captain crew --background` |
| Explicitly requested synchronous read-only model answer | `captain quiet` |
| One bounded edit with a complete prompt | `captain quiet --write PATH` |
| Other writable work or work needing ongoing steering | Foreground `captain crew` |

The distinction is judgment, not whether files change. Running a known test target needs no model; researching code does. The background default is in captain instructions, not a runtime conversion of explicit CLI commands.

Background crew support Codex and pi only. If the user requests an unsupported provider, explain and ask rather than silently changing it. Visible read-only crew and synchronous quiet reads are used when explicitly requested.

## Deterministic work

```sh
captain do commit --message "fix: handle an empty header" src/parser.py
captain do push
captain do branch docs-update
captain do switch main
captain do fetch
captain do pull
captain do run test
```

These operations use no model and no crew. A concrete request authorizes only its stated scope. Outward-facing, destructive, and history-rewriting effects need explicit user authorization; a declared Makefile target is not itself permission to run it.

`do commit` stages named paths and verifies the index. It refuses staged entries outside those paths and files mixing staged and unstaged changes. With no paths it commits the existing index. `do pull` is fast-forward-only; a failed fast-forward does not become an automatic merge or rebase.

Do not recruit a crew merely to run one deterministic command. An existing crew may commit its own work only when the user asks for that commit.

## Bounded inspection

```sh
captain inspect files src
captain inspect read README.md
captain inspect search "literal text" src
captain inspect state repo graph.json
captain inspect git diff --staged
captain inspect git grep --text "literal text"
```

Inspection emits bounded JSON and does not need Herdr. It accepts literal paths and literal, case-sensitive search text rather than shell expressions. File operations can accept absolute external paths; crew still cannot read captain state. Stored-state inspection is restricted to repo scope for crew.

Reads require regular UTF-8 files; `files` and `search` skip symlinks and common dependency, build and cache folders such as `.git`, `node_modules` and `target` (the [full list](cli.md#deterministic-work) is in the CLI reference), so an empty result can come from a skipped folder. Direct symlink reads fail. Hardened Git rejects unsupported repository configurations and uses a trusted system Git installation. These read-only queries intentionally do not use the full environment needed by Git writes.

## One quiet model turn

```sh
captain quiet --task "Draft a commit message" --diff staged
captain quiet --task "Fix the typo in the heading" --write docs/example.md
```

Quiet runs one headless turn, with no pane, assignment, or wait delivery. It prints the result and records the command, exit code, and report in the session event log. Missing output stays missing rather than being invented.

Without `--write`, the turn is read-only. Repeat `--write` for its allowed edit files; edits remain unstaged. Read-only quiet turns can receive extra read directories and the session directory, while writable turns cannot receive session-state access. A synchronous read-only turn blocks the captain, so use it only on explicit request.

## Tracked or steerable work

Background crew provide a named assignment, wait deliveries, report, and cancellation for a single read-only turn. Foreground crew keep a native conversation you can steer through follow-ups, questions, and handoffs.

```sh
captain interrupt Jack --reason "wrong file, reassigning"
```

Foreground interruption stops a turn while keeping its conversation and assignment; a follow-up queues behind ongoing work, while dismissal retires it. Background interruption cancels its single run.

## Reference

| Command or option | Meaning |
| --- | --- |
| `do commit --message TEXT [PATH ...]` | Commit a verified index or explicit paths |
| `do push` | Push current branch, setting upstream when needed |
| `do branch NAME` | Create and switch to a branch |
| `do switch NAME` | Switch to an existing branch |
| `do fetch` | Fetch remote refs |
| `do pull` | Fast-forward only |
| `do run TARGET` | Run a literal root Makefile target |
| `inspect files [PATH]` | Enumerate files |
| `inspect read PATH` | Read regular text |
| `inspect search TEXT [PATH]` | Literal case-sensitive search |
| `inspect state session\|project\|repo [PATH]` | Read stored scope state |
| `inspect git status\|log\|current-branch\|root\|diff\|branches\|ls-files\|grep` | Fixed Git queries; `--staged` selects index diff and `--text` supplies grep text |
| `quiet --task TEXT` | Required complete instruction |
| `quiet --diff worktree\|staged` | Append a bounded diff |
| `quiet --write PATH` | Repeatable allowed edit file |
| `quiet --read DIR` | Repeatable external read directory, incompatible with writes |
| `quiet --model MODEL` | Tier or model, otherwise crew model default |
| `quiet --timeout SECONDS` | Default `900` seconds |

Inspection limits include 64 KiB output, 200 results, 10,000 enumerated entries,
8 MiB searched, and a five-second cooperative deadline. Limits produce truncation
markers or explicit errors, not an implied complete answer.

## See also

- [Crew](crew.md)
- [Quiet turns](quiet.md)
- [Ownership and guardrails](ownership.md)
- [CLI reference](cli.md)
