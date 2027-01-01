---
title: Troubleshooting
description: Diagnose installation, native startup, permission, model, plugin, session, and memory failures.
section: Reference
order: 19
---

Read the affected pane and `captain status` before retrying a blocked action. This page helps users distinguish startup attention, assignment gates, and retained cleanup state.

## Install and launch

| Symptom | Next step |
| --- | --- |
| `captain: command not found` | Run the [installer](install.md#install-the-tool) and open a new terminal if it configures your PATH. If needed, add the directory printed by the installer to your PATH. |
| An old Git installation does not update from PyPI | Follow the [manual migration instructions](install.md#install-manually-with-uv), then use `captain update`. |
| Launch requires an interactive terminal | Run `captain` directly in a terminal, not through a pipe or noninteractive script. Outside Herdr, interactive launch can offer to open a Herdr TUI workspace. It never opens the desktop app, so run `captain` from an app terminal there. |

## Herdr desktop app

| Symptom | Next step |
| --- | --- |
| Conflicting TUI and Core identities | Start in a fresh app terminal, without inherited `HERDR_*` workspace IDs. Do not substitute whichever pane is focused. |
| Core endpoint does not match app placement | Verify `HERDR_APP_HOME` selects the intended running app and the terminal has its original `HC_TERMINAL_SOCKET`. Missing `herdr.space` or `herdr.tab` labels are refused. |
| App socket refuses the connection | Open the app. A leftover socket file is not evidence of a running window; Captain does not auto-start either server. |
| The side panel is unavailable | Start or resume a captain in a local app terminal with `[panel] enabled = true`. The `captain panel` command opens the TUI panel only. See [desktop side panel troubleshooting](#desktop-side-panel). |
| An app crew cannot reattach | Run `captain status` to check for a finished terminal, a changed writer, invalid placement or an unreachable Core endpoint. Inspect the recorded assignment before retrying. `dismiss` completes cleanup only if the reachable Core reports the terminal gone. Restore the connection if Core is unreachable. |
| A session is missing from the app picker or fails to move into the app | From a local app terminal, run `captain --resume NAME_OR_ID` or `captain --session ID` to see why Captain refuses. A session from Herdr TUI or another app space can move only when no crew are live. Captain names the live crew in the error. |
| An app session fails to resume from Herdr TUI | Resume from a local app terminal instead. Herdr TUI cannot resume a session saved in the app. |
| Managed captain checkout launch fails | Use Herdr TUI for managed captain checkouts. The desktop app does not support them. |
| Recruitment fails with `legacy-session` | Start a new app session to recruit crew, or use Herdr TUI for the legacy session. |

### Recover an app crew startup

Use the Core read command printed in the error, or run `captain focus NAME` to
inspect the crew tab. On a native sign-in or trust screen, let the user answer.
Retry with the printed launcher only if the tab is at a shell prompt. Core must
report the requested provider; do not run TUI `herdr agent rename` or
`herdr agent get`. Check `captain status` and inspect the assignment before
using `tell` to deliver an unsent task. Captain does not retry the task for you.

Captain reads only the visible screen as plain text, not scrollback. If Claude's
composer shows text, Captain briefly checks its styling through a read-only Core
connection. A confirmed dim suggestion does not delay startup or mail. If you typed
the same words, or if Captain cannot verify the styling against the current screen,
mail waits until the composer is clear or Captain can confirm a suggestion.

## Side panel

### Desktop side panel

Captain checks the layout and mods in `HERDR_APP_HOME`, which defaults to
`~/.config/herdr-app`. The `captain-panel.json` manifest records the Herdr version
and the installed files' hashes.

| Symptom | Next step |
| --- | --- |
| `User-edited or unowned Captain asset preserved` | Back up and move the conflicting personal file out of the app home if you want Captain to regenerate it. Relaunch and check for any other paths named in the warning. Captain does not overwrite edited or unowned assets. |
| `Herdr main layout changed`, `Herdr main pane frame changed`, `Herdr Agents slot changed`, `Herdr panel stack changed`, `Herdr sheet-tabs changed` or `Herdr sheet-side changed` | Captain cannot match the shipped layout or mods. Update Captain to a version that supports your Herdr app, or leave the panel disabled. Do not edit the shipped assets to force a match. |
| `Herdr sheet-tabs now owns inline.js` or `Herdr sheet-side now owns NAME` (`huddle.js` or `inline.js`) | Your Herdr version ships a file that Captain installs under that name. Update Captain to a version that supports your Herdr app, or leave the panel disabled. |
| `Current layout unchanged` | The installer did not switch layouts. Read the preceding reason. If `[dashboard]` is enabled, Captain can still open the Dashboard tab. |
| Captain cannot start with the panel enabled | Check the endpoint and read the launch error. Set `enabled = false` under `[panel]` to launch without installing or selecting the desktop panel. |
| You want the old layout back | Run `herdr-app do layout.switch --name main` to select the shipped layout, or substitute the name of your previous layout. Set `[panel] enabled = false` to prevent the next Captain launch from selecting `captain` again. Disabling the setting does not switch layouts or remove the installed files. |

### TUI side panel

| Symptom | Next step |
| --- | --- |
| The panel does not open | Check that `[panel]` contains the boolean `enabled = true` in the effective [settings](settings.md#side-panel-settings), then relaunch the terminal captain. |
| Captain refuses to launch with the panel enabled | Read the Herdr error. For a crew server readiness error, check the socket path length; for a missing terminal identity, check Herdr's pane setup. Set `enabled = false` under `[panel]` to launch without a new panel. See [server relaunch behavior](placement.md#resume-a-session-with-the-panel). |
| A native crew will not open, or the return binding is missing or outdated | Reopen the panel and confirm the [return binding](captain.md#set-up-the-return-binding), or apply the displayed stanza and reload Herdr's config. If `prefix+backspace` is already in use, move the conflicting binding before trying again; Captain does not replace it. |
| Keys still go to the captain, or the attached CLI is cramped | Click the panel or focus it with Herdr's pane navigation. Widen the panel if the native CLI needs more columns. |
| Git shows an error or no expandable changes row | Read the displayed failure reason (for example, timeout or repository safety refusal). The panel lists changes against `HEAD` in the captain's project: staged, unstaged and untracked, with ignored files hidden, including patterns in `.git/info/exclude`. No changes means no expandable row. See [what the diff includes](captain.md#review-changed-files). |
| Crew status is `unknown` | Native/owner evidence is missing or unreachable, not proof of idleness. `seen Ns` shows how old the last good observation is; check the crew's native terminal or owner. |
| An open diff looks stale | Press `r` to reread it; the header shows the read time. |
| The panel remains open after captain exit | Check the exit message for retained crew before dismissing them. The panel may be how you reach them; see [exit cleanup](placement.md#what-the-captains-exit-frees). |

### Repository safety refusals

Panel and `inspect git` reads accept ordinary tool settings, including `[lfs]`,
GitHub CLI and VS Code metadata, submodules, pull preferences and Husky's
`core.hooksPath`. Hooks, filesystem monitors, pagers, editors, credential helpers
and external attributes/ignore files are disabled for these reads; transports and
lazy fetching are disabled too. Local settings up to 1 MiB are parsed without
expanding includes, accommodating repositories with many per-branch tool settings.
Local `filter.lfs` clean, smudge and process commands are disabled, with `required`
forced off, just as global LFS filters are absent from the hardened environment.
Diffs therefore compare working-tree bytes without LFS conversion. Each query uses
private Git metadata containing the validated config bytes and a copied `HEAD`;
changing the checkout's config after validation cannot introduce executable settings.
Private, highest-priority attributes prevent repository attributes (including nested
and indexed attributes) from selecting filter, diff or merge drivers. This also works
on older Git versions without `GIT_ATTR_SOURCE`; binary detection remains automatic.

Includes, other filter and custom diff/merge drivers, `diff.external`, arbitrary `core.worktree`,
bare repositories and extensions other than SHA-1/SHA-256 object format and
`extensions.worktreeConfig` are still
refused: they can execute commands, redirect reads or change storage semantics.
When only the diff is refused or fails, the panel retains the branch and displays
a short label such as `Git timed out`, `Git safety refusal` or `Git read failed`
instead of change counts, never raw exception text. A project outside Git shows
`No Git repository` in place of the branch and hides the changes section and totals.
An unreadable branch shows `Branch unavailable`. Reading the branch does not run
filter or diff drivers. With `extensions.worktreeConfig` enabled, the current checkout's
`config.worktree` is validated by the same rules and copied into the private Git view,
where its settings override the shared config. Other worktrees' config files are
neither read nor applied. An isolated crew checkout's own `config.worktree` is checked
the same way before result collection or cleanup runs Git there. Alternate object stores and symlinked or special files in
inspected Git metadata are still refused. Disabled hook, LFS cache,
submodule and rerere directories are not scanned.

Linked checkouts work when their `.git` pointer has reciprocal registration under
an ordinary repository's `.git/worktrees/`. Submodule checkouts also work when the
gitdir is inside the containing superproject's `.git/modules/` and its `core.worktree`
points back to that checkout; that submodule's metadata and config are checked.
Other external or nonreciprocal pointers remain refused.

A repository without its first commit shows its branch and changes against the empty tree for its object format, including staged, unstaged and untracked files.

The metadata safety scan has no entry-count or query-time budget,
so large object stores can take longer to check; Git queries remain bounded.
The panel caches this scan, but every query has its own object directory with an
empty `info/`: alternates added after the scan are never used. Object, pack and
loose-object fan-out directories are checked without following symlinks on every
query, without enumerating individual objects.

This is not a filesystem sandbox or a consistent repository snapshot. For panel
latency, index, refs, pack and fan-out entries still reference the real repository.
A writer winning a directory or object-file swap after the per-query checks can
make a read display Git objects from elsewhere on the machine to the user, or fail.
That remaining race is read-only: it cannot introduce commands through repository
config or attribute-selected drivers. Use OS isolation when object confidentiality
against concurrent local writers is required.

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
- **Unknown or invalid skill profile:** run `captain profile list` for the names. An invalid file error names the path and the reason, so fix that file in `~/.captain/profiles/`. A `[profiles.NAME]` settings table is also an error, because recruitment presets were removed; pass the flags directly. Validation happens before allocation. See [Skill profiles](profiles.md).
- **Ambiguous name or model:** use an exact entry from the error's available options.

## Plugin context

Use `captain plugin status [NAME]` to check negotiation, expiry, last sync failure, and context allowance, then `captain plugin sync [NAME]` to refresh. A required incompatible plugin blocks launch; an optional one is skipped, with retained denials still enforced.

Missing context may be expired, invalid, or omitted whole for exceeding the per-role allowance or the shared 32,768-byte budget. The default per-plugin, per-role allowance is 16,384 bytes, not a 16,384-byte shared total. See [plugins](plugins.md).

## Sessions and memory
- **Native history says `pending`, `partial`, or `unsupported`:** Captain freezes
  usage and deletes only locally recorded identities owned by that exact crew
  incarnation after the lifetime check. Missing manifests cause no deletion;
  unproved or resumed identity, missing executables and partial failures stay reported.
  Claude removes UUID-owned sidecars but retains shared `history.jsonl` lines, explicitly
  listed as residue on an otherwise complete cleanup. Do not blank or rewrite that
  shared file while Claude might be using it. Codex can recover some missing-hook
  identities from recorded launch evidence, but never from a notification ID alone.
  Retained non-complete journals block pruning. Cleanup never broadens to captain
  or unrelated histories. After fixing the stated cause, repeat `dismiss NAME` for
  a dismissed crew; manual pruning and each launch's detached cleanup pass also retry
  retained incarnations at every age, without delaying captain startup. Unchanged
  failures retry at most daily after the first attempt; `dismiss NAME` bypasses that
  delay. Cleanup bookkeeping does not restart the seven-day retention clock. A stale
  `writer-running`, `exit-unknown` or `native-exit-unreported` can recover after positive
  group/carrier absence or previous-boot evidence plus a successful no-carrier sweep.
  Live/unproven writers and replaced roots
  still block deletion; roster status alone is never proof of death. On macOS, zombie-only
  groups can return EPERM: shutdown keeps polling, then reports
  `managed-group-absence-unconfirmed` if absence is not established before its deadline.
  Concurrent pruning or cleanup of the same incarnation reports cleanup already in
  progress instead of waiting. Brief shared history-metadata writes get up to five
  seconds to finish before cleanup reports pending. Check `prune.json` beside the
  project's `sessions/` directory for the last 32 cleanup events. History retries
  use one per-session summary with counts by state and reason, including guardian
  coverage, leaving room for worker errors rather than logging every incarnation.
  Compressed Codex rollout evidence requires `zstd`. Unavailable or slow inventory
  leaves separate guardian coverage `incomplete`, but an already observed,
  unambiguous root is still deleted and its manifest is `complete`; a retry does not
  delete it twice. Event or protocol evidence failures also only limit recovery.
  Unreadable or malformed unrelated rollouts are skipped, never used as deletion
  evidence. Unobserved-root recovery still requires complete evidence. Incomplete
  guardian coverage blocks neither safe dismissal nor pruning, and failed rechecks
  never downgrade a completed manifest.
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
