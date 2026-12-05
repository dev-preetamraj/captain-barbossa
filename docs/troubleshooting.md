---
title: Troubleshooting
description: Diagnose installation, native startup, permission, model, plugin, session, and memory failures.
section: Reference
order: 18
---

Read the affected pane and `captain status` before retrying a blocked action. This page helps users distinguish startup attention, assignment gates, and retained cleanup state.

## Install and launch

| Symptom | Next step |
| --- | --- |
| `captain: command not found` | Run the [installer](install.md#install-the-tool) and open a new terminal if it configures your PATH. If needed, add the directory printed by the installer to your PATH. |
| An old Git installation does not update from PyPI | Follow the [manual migration instructions](install.md#install-manually-with-uv), then use `captain update`. |
| Launch requires an interactive terminal | Run `captain` directly in a terminal, not through a pipe or noninteractive script. Outside Herdr, interactive launch can bootstrap a workspace. |

## Side panel

| Symptom | Next step |
| --- | --- |
| The panel does not open | Check that `[panel]` contains the boolean `enabled = true` in the effective [settings](settings.md#side-panel-settings), then relaunch the terminal captain. |
| Captain refuses to launch with the panel enabled | Read the Herdr error. For a crew server readiness error, check the socket path length; for a missing terminal identity, check Herdr's pane setup. Set `enabled = false` under `[panel]` to launch without a new panel. See [server relaunch behavior](placement.md#resume-a-session-with-the-panel). |
| A native crew will not open, or the return binding is missing or outdated | Reopen the panel and confirm the [return binding](captain.md#set-up-the-return-binding), or apply the displayed stanza and reload Herdr's config. If `prefix+backspace` is already in use, move the conflicting binding before trying again; Captain does not replace it. |
| Keys still go to the captain, or the attached CLI is cramped | Click the panel or focus it with Herdr's pane navigation. Widen the panel if the native CLI needs more columns. |
| Git shows `-` or no expandable changes row | The panel only lists tracked changes against `HEAD` in the captain's project. No tracked changes means no expandable row; a Git timeout or a refused repository safety check makes stats unavailable. See [what the diff includes](captain.md#review-changed-files). |
| The panel remains open after captain exit | Check the exit message for retained crew before dismissing them. The panel may be how you reach them; see [exit cleanup](placement.md#what-the-captains-exit-frees). |

## Crew startup and completion
- **`needs_attention`, or a pane opens without starting work:** inspect the pane. A sign-in, update, or hook-trust screen needs the user's attention. The captain should not type approval into it. Resolve the screen and wait again; use durable mail rather than repeatedly pasting the task.
- **`[crew-gone]`:** the native agent disappeared after starting its mail, with work unfinished. Inspect its owned changes before dismissal or replacement. This is not a completion report.
- **A Claude Code crew will not end its turn:** its Stop hook can block on unread mail or unfinished work with no pending question. Consume the mail and then finish the assignment with `done`, or raise a real blocker with `ask`. Reading mail alone does not finish an assignment. Claude normally receives mail through its hooks.
- **A Codex crew will not end its turn, or never blocks at all** - Codex
  0.164.0+ blocks the same way once the user trusts the launch hooks in
  Codex's own review prompt (asked once; the hook command stays identical
  across crew, so later recruits need no new review). On an older CLI, or
  before that trust is given, Codex falls back to `notify` and cannot block;
  release or finish it the same way as above.
- **A zero-timeout wait shows no new prompt:** it is an immediate poll, not a guarantee that every pane fallback has run. Use a nonzero timeout and inspect the pane when necessary.

## Permission and policy gates

A hook denial is not a request for the crew to bypass the gate. The crew asks the captain; with user authorization, the captain can perform the concrete operation or issue an assignment-scoped, exact-command grant.

| Reason | Meaning and next step |
| --- | --- |
| `flagged-loss`, `flagged-history` | Potential loss of work or history rewrite; ask before proceeding. |
| `flagged-outward`, `flagged-boundary`, `flagged-crew` | External effect, boundary crossing, or another crew's file; ask. |
| `outside-grant` | Use an authorized edit tool to claim an unowned checkout file, or ask. |
| `action-not-granted` | The assignment lacks the action; a new assignment may be needed. |
| `gate-failed` | Identity or request evaluation could not be verified; ask. |
| `plugin-ungated` | Active plugin policy cannot be enforced on this launch path; choose a supported path or explicitly opt out for a new session. |

Older or untrusted pane-mode Codex hooks can fall back to native prompts. Trust hooks only through Codex's own review screen, or upgrade the CLI. Grok has no equivalent hook gate. See [ownership and guardrails](ownership.md).

## Model switching and recruitment

- **The CLI did not confirm a model switch:** inspect the pane before retrying `captain model`.
- **Codex's picker has rows off-screen:** scroll it in the pane, or close it and choose a listed model. Captain does not assume an invisible entry is available.
- **A switch needs an empty composer:** clear the human draft or resolve the prompt yourself; Captain refuses to type over it.
- **`[worktree-disabled]`:** isolation is disabled by default. Drop the worktree request, use `--checkout shared`, or explicitly enable isolation in settings.
- **Unknown or invalid recruitment profile:** fix the named key in the named settings file. Validation happens before allocation.
- **Ambiguous name or model:** use an exact entry from the error's available options.

## Plugin context

Use `captain plugin status [NAME]` to check negotiation, expiry, last sync failure, and context allowance, then `captain plugin sync [NAME]` to refresh. A required incompatible plugin blocks launch; an optional one is skipped, with retained denials still enforced.

Missing context may be expired, invalid, or omitted whole for exceeding the per-role allowance or the shared 32,768-byte budget. The default per-plugin, per-role allowance is 16,384 bytes, not a 16,384-byte shared total. See [plugins](plugins.md).

## Sessions and memory
- **Native history says `pending`, `partial`, or `unsupported`:** Captain freezes
  usage and deletes only locally recorded identities owned by that exact crew
  incarnation after the lifetime check. Missing manifests cause no deletion; missing
  hooks, unobserved or resumed identity, missing executables, unsupported providers,
  shared sidecars, and partial failures stay reported. Retained non-complete journals
  block pruning. Cleanup never broadens to captain or unrelated histories; retain the
  session and retry only after fixing the stated cause.
- **"This session belongs to another project or Herdr workspace.":** a
  session ID is tied to the captain checkout/project and workspace it was created in. Start a new captain
  or pass the matching `--session`. The one exception is `captain --session ID dismiss NAME` once
  Herdr's workspace list proves the old workspace gone: it releases that session's
  crew without a done report and closes no pane. Unlanded work still requires explicit `--confirm-unlanded`; this confirms leaving work behind, not successful completion. A
  managed writer stays `cleanup_pending` until its exit receipt confirms shutdown,
  or until its owner is confirmed dead with its process group gone (e.g. after a
  Herdr restart); retry `dismiss` then. An unverifiable listing keeps the refusal.
- **"durable memory root ... is inside the OS temp directory":** a captain
  started before the state/temp split is still exporting one root to its
  children; restart it so project-scope memory survives temp cleanup.
- **`memory query` finds no rows:** search uses literal, case-insensitive substrings,
  not semantic matching or regular expressions. Try a shorter stored phrase or
  inspect `memory show --all`; full spilled note text is not searched.
- **An unsafe memory directory is refused:** inspect the named path's owner, type, symlink status, and permissions. Captain does not repair untrusted state directories; correct the cause yourself rather than bypassing the check.

## Still stuck

Inspect the affected pane and `captain status` for the gate holding a delivery. Undeliverable mail can be marked `bounced` with a reason reported by `wait`. If the evidence does not explain the failure, report it on the [issue tracker](https://github.com/dev-preetamraj/captain-barbossa/issues).

## Reference

| Diagnostic command | Purpose |
| --- | --- |
| `captain status` | Show crew state and delivery gates |
| `captain wait NAME --timeout 0` | Poll already available notifications |
| `captain plugin status [NAME]` | Inspect plugin negotiation, budgets, and expiry |
| `captain memory show --all` | Read all stored graph relationships |
| `captain models --agent PROVIDER` | List recognized models and configured tiers |

## See also

- [Assignments and mail](assignments.md)
- [Ownership and guardrails](ownership.md)
- [Settings](settings.md)
- [Memory](memory.md)
- [Plugins](plugins.md)
