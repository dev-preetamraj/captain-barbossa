---
title: The captain
description: Launch, name, recover, and resume captain sessions in the Herdr app, Herdr TUI or a pi RPC host.
section: Concepts
order: 4
---
The captain is the native agent you talk to and the only role allowed to recruit crew. This page covers terminal launches, durable session state, and pane-free integration.

## Start in the Herdr desktop app

The Herdr desktop app is the recommended host. Get it from
[herdr.dev](https://herdr.dev/download/); Herdr for Mac needs Apple silicon.
Run `captain --agent pi`, or any launch command from
[Start a terminal captain](#start-a-terminal-captain), inside an existing local
app terminal. Captain detects the host from the terminal's own identity, not
keyboard focus. App crew open in new tabs in the same space without selecting
them. With the [desktop side panel](#desktop-side-panel) on, they open as
pane-less terminals that the panel shows inline.

To resume a session from a local app terminal, run `captain --resume` to open
the picker, pass a name or ID to `--resume`, or run `captain --session ID`.
A session saved in Herdr TUI or another app space can move if no crew are live.
On a move, Captain rebinds the session to the current terminal without reusing
the old TUI crew server or panel. If live crew block the move, Captain names them.

When you resume in the saved app space, Captain uses saved records to reattach
crew without opening replacement tabs. Moving a crew tab does not prevent
reattachment if Captain can still verify its terminal. If reattachment fails,
[`status`](crew.md#checking-crew-status) reports why.

Enable the [desktop side panel](#desktop-side-panel) to monitor crew and review
changes in Herdr. The app does not support managed captain checkouts, remote
spaces, splits, relayout, the manual `captain panel` command, the TUI panel's
embedded viewer or recruitment from legacy sessions stored in the temp root.

Run `captain dashboard` in an app terminal, or enable `[dashboard]` to open an
unfocused Dashboard tab at launch when no panel opens. See [Dashboard](dashboard.md).

On exit, Captain checks for unlanded crew work as in Herdr TUI. Captain preserves
crew with unlanded work and retires other foreground crew when it can confirm
managed-writer shutdown. The shared Core server stays running. For a crew that
cannot reattach, [`dismiss`](crew.md#dismissing) completes cleanup only when the
reachable Core reports that the terminal is gone. App sessions follow the same
[age and unresolved-work rules](memory.md#prune-old-sessions) as TUI sessions.

## Start a terminal captain

```sh
captain --agent claude
captain --agent codex
captain --agent pi
captain --agent grok
captain --prompt "Inspect this project"
```

Launch from an interactive terminal in your project: a Herdr app terminal, or the alternative, a terminal in a Herdr TUI workspace. The tab becomes **Captain Barbossa** and the chosen native CLI receives captain instructions. If you omit `--agent`, `[captain] agent` applies; its shipped empty value prompts for a choice. `[captain] model` can select a model, while its empty default leaves the native CLI's model unchanged.

Outside Herdr, the interactive bootstrap can offer to create a Herdr TUI workspace. It never runs in an app terminal. Captain keeps the provider's native input, authentication, history, and permissions.

A new session started in an existing linked Git worktree binds that checkout while
sharing main's project identity. The panel, shared crew, approvals, verification,
dismissal checks, exit cleanup, `inspect`, `do`, `quiet`, and pi RPC launch-plan cwd
all follow the binding. Coordination stays in the canonical project namespace.
Settings and repo memory also follow the checkout; see [Settings](settings.md).

## Start a captain in a new worktree

```sh
captain --worktree feature/search --agent codex
captain --worktree fix/parser --base release --agent pi --no-dashboard
captain --worktree experiment --worktree-path /path/outside/repo/experiment
```

This works in Herdr TUI only; an app terminal refuses it. Run this from an
interactive shell, inside or outside Herdr, not from a running
captain. Each invocation creates a new branch and a new checkout, then opens and
focuses its own Herdr workspace. The captain occupies the first root pane with
that checkout as its cwd, so the workspace sidebar reflects its branch. Normal
agent, prompt, plugin and dashboard options are forwarded to the inner launch.
This option cannot be combined with subcommands, `--session`, `--resume` or rename.

The base defaults to local `main`. If it is missing, specify `--base REF`; captain
never fetches or falls back to HEAD. The base commit is pinned before creation.
A dirty source is allowed, but tracked edits, staged changes, untracked and ignored
files are not copied. Existing branches and occupied or symlinked paths are refused.
Ordinary repositories and their validated linked worktrees can create captain
checkouts; bare, submodule and separate-git-dir layouts cannot.

The default folder is beside the main checkout:
`<repo>.worktrees/<readable-name>-<opaque-id>/`. Slashes in a branch name do not
create nested folders. Use `--worktree-path PATH` for an explicit new folder outside
the repository, including when the default parent is unwritable.

Creation uses local Git with hooks disabled, inherited Git environment and
system/user Git configuration excluded, and external filter/driver configurations
refused. LFS filters are disabled; no network or setup commands run.

A separate project-level captain-checkout registry records the base, branch,
checkout identity, creator session, launch generation and verified workspace/root
terminal. If creation or launch fails or is interrupted, Captain keeps the
reservation and any branch or checkout already created. Repeating `--worktree NAME`
refuses the retained reservation instead of repeating `git worktree add -b`.
Pending removal also blocks creation of the same branch or at the same path.
Creation does not claim hand-made worktrees.

`captain worktree list` is read-only and returns separate `captain` and `crew` JSON
arrays. Captain registrations are project-wide and include failed and removed
entries. The `crew` array is empty unless you select a session, for example with
`captain --session ID worktree list`. `captain worktree cleanup ID` still applies
only to isolated crew checkouts.

Launch artifacts use isolated Python (`-I`), so branch modules and `sitecustomize.py`
cannot run ahead of checkout validation.

## Remove a captain checkout

For an inactive checkout, run `captain worktree remove NAME` from outside it, such
as from the main checkout. Use its branch name or registry ID. This removes only a
registered, identity-verified checkout, never main or a hand-made worktree, and
always keeps the branch. Git-locked checkouts, lease-owned launches, staged or
unstaged changes, non-ignored untracked files, live captains, retained crew servers,
unproven crew shutdown and other processes working in the checkout block removal.
Unknown liveness blocks it too. Any assume-unchanged or skip-worktree index entry
must be cleared first: Git status can hide edits behind these flags.

If no local branch or tag contains the checkout's `HEAD`, removal reports:
`Checkout HEAD has unprotected commits; create a branch before removal.`
Like creation, removal also refuses unsafe Git configuration, including custom
filters or drivers in the common config or an enabled worktree-specific config.

A registered worktree whose launch stopped before entering its session can still
be removed from outside the checkout if it passes the same safety checks. An
incomplete checkout creation is not removable through this command.

When ignored files block removal, Captain shows the entry count and the first 25 entries, with a count of those omitted.
A wholly ignored directory such as `.venv/` counts as one entry.
Each displayed path is limited to 200 characters.
Review the ignored content before retrying with `--confirm-ignored` to authorize deleting it.
That flag does not bypass any other check.
Git removal is targeted, without force or global pruning.

To remove the active checkout, ask the running captain to use
`captain worktree remove NAME`, not `git worktree remove`. When issued from the active session in its bound
checkout, the command checks the checkout contents before confirming that removal
is queued for the current launch. Exit the captain to let its exit watcher attempt
removal from outside the checkout, rechecking all safety conditions. Ordinary exit
never removes a checkout. Resuming invalidates an older queued request. The watcher
holds the launch lease; provider tools and other descendants never inherit it.

`recover` and `worktree list` show queued requests, blockers and removal outcomes.
Resolve a blocker and retry `worktree remove NAME` from outside the checkout.
Before removal, an unchanged owned workspace containing only its verified idle root
shell is closed, releasing that shell's checkout cwd. Foreground jobs, shell children,
other panes, unknown terminal state or unrelated cwd holders keep both workspace and
checkout. The watcher rechecks cwd holders and Git safety after closing the workspace;
late blockers keep the checkout and are recorded for retry.

## Side panel

The side panel is an optional view for monitoring crew, opening their terminals
or reports, and reviewing changes. It is off by default and does not
apply to pane-free launch plans. To enable it, add this to `.captain/settings.toml`
in your project (or `~/.captain/settings.toml` for all projects), then start or
resume a terminal captain:

```toml
[panel]
enabled = true
```

A successful panel launch replaces the automatic usage dashboard on either host.

### Desktop side panel

The Agents sidebar's Huddle cards discover captains from terminal session labels,
including captains with no crew or an absent or ended space-registry entry.
Each card shows the space, status and time in that status, then the provider
icon and session title. A lighter border marks the focused terminal's session,
including when a crew terminal opens inline in the right panel.
Hover for the captain model and Git branch, when known.
Click the card or title to focus its captain. Navigation rechecks terminal
identity before focusing.

An amber **!** line names the first crew that [needs attention](crew.md#recruiting-crew)
and why: asked a question, needs a grant, failed, or was lost. Hover over it
for the crew's assignment. If you see **+N**, the tooltip also lists up to
five more names, why each needs you, and how many more remain.

When no crew needs attention, a third line appears only if crew are working
or done. Click the counts to focus the captain and show the
**Captain** tab. If the space isn't bound to that session, the click only
focuses the captain.

Captain installs and selects a personal `captain` layout without editing Herdr's
shipped layout or mods. Huddle cards replace the Agents block on the left;
Spaces and unrelated agents remain available. If the Captain layout is already
active, installation switches to the main layout and back to reload the mods,
then restores the previously focused pane.

The Captain tab on the right shows the active space's captain and crew, with
status and task rows. Click a row or the card's **!** line to open a background
report or a verified live terminal. A terminal with an existing pane opens there;
a pane-less terminal opens inline in the panel. Click the same **!** line again
to restore the previous panel view without stopping the crew. This works only
while that line still names the crew. There is no separate crew details screen
or return binding.

The overview includes expandable installed-version release notes. With no crew,
it shows a bundled engineering concept or Captain tip. Only clicking **Next tip**
requests a generated note; polling and reopening consume none. Generated refills
spend model tokens and can be disabled with `[panel] generated_notes = false`.
See the [Captain panel guide](dashboard.md#herdr-app-captain-panel) for details.

The right-hand Files tab stays unchanged. Changes reads the checkout containing
the focused pane's working directory, or the space's folder when no pane working
directory is available. Select a file to see a wrapped diff with line numbers,
changed-word emphasis and Python syntax colors. The diff preview is read-only.
The separate **Commit** button stages all changes in the displayed checkout,
not just the selected file, and commits them with the entered message.

See [desktop troubleshooting](troubleshooting.md#desktop-side-panel) to resolve
an installation warning or switch back to your previous layout. The mods read
session and checkout data through [`captain panel-data`](cli.md#side-panel-and-dashboard).

### TUI side panel

In Herdr TUI, the panel opens on the right and the native captain keeps keyboard
focus. Click the panel or use Herdr's pane navigation before using the
[panel controls](#side-panel-controls). See [panel settings](settings.md#side-panel-settings)
to change the split or refresh cadence, and [placement](placement.md#side-panel-crew-server)
for where foreground crew run. The remaining panel instructions apply to Herdr TUI.

### Read the session at a glance

The header shows the project, branch (or short commit for a detached `HEAD`),
session age, and change totals when Git stats are available. Outside Git, it
shows the project and `No Git repository`, without a branch placeholder.
It shows `N waiting on you` only when crew have pending questions or grant requests.
Each crew entry shows the name and color-coded status above the
[assignment label](crew.md#reference) (or clipped task text if no label was set).
The age shows time in the current status and is blank if its start time was not recorded. Pending questions and
grants appear as `? asked` and `! grant`; `failed`, `cancelled`, and `lost` only
appear when recorded. Missing or unreachable native/owner evidence shows `unknown`,
not `idle`; `seen Ns` gives the age of the last successful observation when one exists.
Snapshot reads run off the input thread, so slow Git or Herdr reads do not block navigation.
Unknown contributions to Session totals are marked `+?`.

Press `/` to filter crew by name or task and files by path (case-insensitive),
then Enter to apply. Esc clears the filter. `!` toggles needs-attention crew
(questions, grants, failed, lost, or unknown); `a` toggles working/running crew.
These quick filters do not hide changed files. `?` shows help for the current view.

The divider, selected crew details, Session cost and token totals, and key hints stay
at the bottom of the pane as the list scrolls above them. In very short panes,
Session totals take priority. The selected crew member's name and known cost
appear on one line, with the model (without a provider prefix) and known context
usage on the next. Context is shown as used/limit and percent (for example,
`171k/200k 86%`), in amber from 80% and red from 95%.

### Review changed files

The `▸ +N −N · K files` row starts collapsed. Press ↑ from the first crew
member to reach it, then Enter (or click) to open the changed-file list: status
letter (`?` for untracked), path (leading directories shorten to `…/`), and `+N −N` per file (`bin`
for binary files).
The counts and list compare the project's working tree with `HEAD`, including staged, unstaged and untracked changes.
Ignored files stay hidden, as in `git status`.
An untracked file counts its lines as added and opens as an all-added diff; an untracked symlink is listed but never followed.
The header labels this scope; failed Git reads show their reason instead of change counts.
Submodule changes and separate crew worktrees are not shown.
A long list scrolls in a window with an `a–b of N files` row.
If the list exceeds its read limit, the totals still show but the list says `Too many files to list.`
An untracked file larger than 512 KiB counts only the lines in its first 512 KiB.
More than 1 MiB of untracked file names shows `Too many untracked files` instead of change counts.

Enter or a click on a file opens its unified diff in the panel: line numbers and
`+`/`−` in a gutter, tinted added and removed rows, changed words emphasized,
`⋯` rows with hunk coordinates, and long lines wrapped with a blank gutter.
Git's `No newline at end of file` marker is preserved; lines cut at 2,000
characters carry a note. Python files get
syntax colors when supported; other files have no language-specific coloring.
The view is read-only and never runs external diff or textconv drivers. It stops
at 512 KiB with a `diff truncated` row. Large diffs can omit changed-word
emphasis. Use the [diff controls](#side-panel-controls) to scroll or return to
the selected file. The diff header shows its read time; `r` rereads the file while
preserving the scroll position where possible. It does not refresh automatically.

### Open a crew terminal or report

Select a crew member with ↑/↓, `j`/`k`, or a click, then press Enter. A
double-click opens the crew directly. A foreground crew opens inside the panel,
without creating a viewer tab, after its terminal identity is checked. The
native CLI occupies the whole pane, with no panel header or return row. Returning
redraws the list with the same selection and leaves the crew running. A
background crew opens a wrapped, read-only view that refreshes as the job runs.
It shows the full retained report up to 512 KiB, falling back to the assignment
summary or outcome while the retained report is absent. The view includes an
`a–b/total` position indicator. Page with PgUp/PgDn or `b`/Space, jump with
Home/End or `g`/`G`, and search with `/`, then `n`/`N` for next/previous matches.
Press Esc or `x` to return; no return binding is needed for a report.

### Set up the return binding

On panel startup, Captain offers to add a `[[keys.command]]` entry to your Herdr
config if the return binding is missing, or update a recognized older entry.
Confirm with `y`; Enter or Esc declines. Existing config, symlinks, and unrelated
bindings such as the sidebar toggle are preserved. After writing the entry,
Captain reloads Herdr config. The command uses the stable root entry
point, `<python> -I -m captain_barbossa panel return "$HERDR_ACTIVE_PANE_ID"`, rather
than an internal module path; `-I` keeps the project directory from shadowing the
installed package. A binding installed before `-I` was added counts as an older
command, so confirm its update once. An existing command also matches when it uses
an absolute path to the same interpreter file, such as a `python` or `python3`
symlink, with the rest of the command unchanged, including the quotes around
`"$HERDR_ACTIVE_PANE_ID"`. A recognized command pointing to a different interpreter
still needs confirmation. Until installed, opening a native crew shows the exact
entry to add manually.

Return with your **Herdr prefix, then Backspace** (`prefix+backspace`). For
example, if your Herdr prefix is `ctrl+a`, press Ctrl+A, then Backspace. Never
use `prefix+q` for this: it detaches the outer Herdr session. The binding acts
only on an active, identity-checked panel view. Esc and `x` remain with the
attached CLI, not the panel. See [side panel troubleshooting](troubleshooting.md#side-panel)
if the binding or launch fails.

### Open a panel manually

From another pane in the same project and workspace, run
`captain --session ID panel`. This shows existing crew without starting a crew
server or registering this pane as a destination for `captain focus`.

## What a session holds

A session binds the project, workspace, crew roster, assignments, mail, and memory. Print its ID before restarting:

```sh
captain session
captain --session <session-id>
```

Terminal restart restores coordination state into a fresh native conversation, not the provider transcript. Launch and recovery include a bounded digest of preferences, session title, the checkpoint, completed reports, memory, assignments, questions, deliveries, and queued mail. Active plugin context follows the digest.

```sh
captain recover
captain wait --all --json --timeout 0
```

`recover` reads stored state without polling or acknowledging crew. Its `checkout`
summary includes the recorded path and availability and, for managed checkouts, the
registration state, generation, and any launch failure or removal evidence. From the
main checkout, run `captain --session ID recover` to read the saved state even after a
managed checkout disappears. Recovery reports the missing checkout instead of
reading repo memory from main. If the launch failed before writing session metadata,
use `worktree list` to inspect the registration. The nonblocking fleet wait checks
fresh notifications. Commands that act on live crew must match the session's
project and Herdr workspace. Dismissal has a separate recovery path when the
workspace is gone.

### Working-state checkpoints

Use `captain checkpoint` to replace the private note for the current session:

```sh
captain checkpoint --state "Implementation tested" --next "Review the diff" \
  --open "Confirm compatibility" --keep "Leave changes uncommitted"
```

`--state` and `--next` must not be blank. `--open` and `--keep` are optional.
The note can hold 1,000 characters including labels. The command rejects control
characters and recognizable secrets. Crew cannot save checkpoints.

Restarting with `captain --resume` or `captain --session ID` reloads the saved
checkpoint. New sessions start without one, even in the same checkout. A missing
or broken checkpoint does not block launch. Run `captain recover` to see the saved
note and its age. The note is separate from graph memory and grants no permissions.

Claude and pi also handle checkpoints during a chat:

- On Claude `/clear`, pi `/new`, exit, and just before manual or automatic
  compaction, Captain quietly saves a fallback note if there is meaningful new
  conversation. A detached worker uses that provider's cheap tier to summarize it.
  Saving does not ask the captain for a turn or wait for Git or the summary.
  Compaction continues without extra summary instructions or cancellation.
  If the summary fails, the fallback or previous note stays in place.
- The summary reaches the chat once: in the reloaded brief if ready, otherwise
  with a later prompt. It never replaces a newer checkpoint. Hook failures do not
  block the captain. `captain checkpoint` remains available for manual saves.
- Captain scans up to 4 MiB of transcript. With no earlier checkpoint, only chat
  after this captain launch is saved. If the scan finds a recognizable secret
  anywhere in the new chat text, Captain skips the save and summary. For a summary,
  Captain sends the previous note, up to 12,000 characters of chat text, the branch
  name and the changed-file count to the summary model, without tool output or
  reasoning. Captain does not keep a separate copy of the transcript. A fallback
  note quotes your last message and the last reply.
- Claude reloads a recovery brief on clear, compaction and resume: the checkpoint,
  user preferences, open questions, deliveries, assignments, mail, owned paths,
  memory and reports. Pi reloads the brief on `/new` and after any compaction,
  including automatic compaction before a prompt or between tool calls. Captain
  startup supplies recovery in the system prompt, without a duplicate brief.
  Reloading a brief never starts an extra pi model turn.
  The recovery brief holds up to 9,000 characters and lists omissions.
  Only after Claude `/clear` or pi `/new`, the brief includes the previous chat's
  transcript path if the file still exists, even when no new checkpoint was saved.

Pi's native `/resume` restores the chosen chat, `/fork` keeps the selected branch,
and `/reload` keeps the conversation. These do not save or reload a Captain
checkpoint. Codex, grok and crew have no automatic checkpoint flow.

## Naming and resuming sessions

```sh
captain --rename "auth refactor"
captain --resume
captain --resume "auth refactor"
```

`--resume` opens a searchable picker in a terminal or prints a list otherwise. A name
shared by multiple sessions is ambiguous; use the ID. Resume validates and starts in
the saved checkout, including its settings, and refuses a missing or replaced one.
Legacy sessions without a binding still use their recorded project root. Rename and
resume do not combine with a subcommand. A session with no live crew can move
from Herdr TUI or another app space to a [local app terminal](#start-in-the-herdr-desktop-app).

Start from the main checkout and pending-session resume lookup skip unreadable checkout records with a warning naming each path.
Launch from a linked checkout refuses when an unreadable record could hide a reservation.
The selected checkout's own record must be readable.
Creating a worktree at the default location also skips unreadable records; an explicit `--worktree-path` refuses them.
Removal by exact checkout ID can proceed beside unreadable records, but removal by branch refuses them.

For registered captain worktrees, resume reuses and focuses the saved workspace only
when its root terminal identity still matches and no captain is running. A confirmed
dead workspace is recreated on its saved Herdr endpoint and rebound at validated
entry. Unreachable servers, unknown liveness, recycled terminals, lease-owned launches
and removal already in progress are refused, not guessed around. With no lease owner,
resume atomically replaces an interrupted pending generation, fencing any delayed
re-entry; removal can likewise invalidate that abandoned reservation. Resume invalidates
a queued removal that has not started. The exit watcher's launch lock blocks
concurrent native captains; generation changes under the crew lock invalidate older
exit watchers before the new launch is released. A new session cannot bypass a
registered checkout's reserved session; use `--resume` for that checkout.

A failed launch with a validated checkout can also resume by the `creator_session`
ID from `captain worktree list`, even if it failed before writing session metadata.
An interrupted creation without a validated binding remains retained and refuses
resume. No resume repeats branch creation. Sessions referenced by retained captain
checkouts or pending removal are protected from pruning.

The captain's instructions ask it to title an unnamed session from the first task using `--rename TITLE --if-unnamed`. That conditional flag preserves a title you already chose.

## Pane-free launch plans

```sh
captain launch-plan --agent pi --model MODEL
captain launch-plan --agent pi --session <session-id>
```

This prints a versioned JSON plan for a desktop host to start `pi --mode rpc` over pipes. It starts no process and needs neither a TTY nor a Herdr pane. Only pi is supported; failures are structured JSON with a nonzero exit.

A managed captain checkout cannot use `launch-plan`, including when selected by
`--session ID` from another checkout. The error is:
`launch-plan is unsupported in a managed captain checkout; use captain --resume.`

A new plan needs a model choice, either explicit or configured. Resuming an existing plan can omit the model to retain pi's saved choice. Unlike a terminal restart, `launch-plan --session ID` requires the exact recorded native pi session file and resumes that conversation or fails.

The `env` object contains overrides only, not inherited credentials; `null` means unset. Foreground crew still need Herdr; supported background crew do not need a pane.

## Commands from another shell

```sh
captain --session <session-id> memory show
captain --session <session-id> status
```

Use the project and workspace belonging to that session for ordinary terminal operations. The captain alone recruits, reassigns, grants flagged commands, answers questions, and dismisses crew. Crew forward delegation requests to it rather than spawning agents.

## Reference

### Side panel controls

| View | Action | Keys or mouse |
| --- | --- | --- |
| Crew or file list | Move selection | ↑/↓, `k`/`j`, or mouse wheel |
| Changes row | Expand or collapse files | Enter or click; Esc collapses while the changes row or a file is selected |
| File row | Open diff | Enter or click |
| Crew row | Select or open | Click to select; Enter or double-click to open |
| Diff or background report | Scroll a line | ↑/↓, `k`/`j`, or mouse wheel |
| Crew/file list, diff, or background report | Page up or down | PgUp/PgDn or `b`/Space |
| Crew/file list, diff, or background report | Jump to start or end | Home/End or `g`/`G` |
| Crew/file list | Filter name/task/path | `/`, type text, Enter; Esc clears |
| Crew/file list | Toggle needs-attention / active crew | `!` / `a` |
| Crew/file list or diff | Show view-specific help | `?` |
| Diff | Reread file | `r` |
| Diff | Return to the file list | Esc, `q`, or click the back row |
| Background report | Search; next/previous match | `/`; `n`/`N` |
| Background report | Return to the crew list | Esc, `x`, or `q` |
| Native crew terminal | Return to the crew list | Herdr prefix, then Backspace |

### Launch options

| Launch option | Effect |
| --- | --- |
| `--agent claude\|codex\|pi\|grok` | Override the configured captain CLI |
| `--prompt TEXT` | Supply the initial task |
| `--worktree NAME` | Create a new captain branch, checkout and Herdr workspace (Herdr TUI only) |
| `--base REF` | Local base for `--worktree`, defaulting to `main` |
| `--worktree-path PATH` | Explicit new checkout location outside the repository |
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
