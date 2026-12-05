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

## Side panel

The side panel is an optional view for monitoring crew, opening their terminals
or reports, and reviewing tracked changes. It is off by default and does not
apply to pane-free launch plans. To enable it, add this to `.captain/settings.toml`
in your project (or `~/.captain/settings.toml` for all projects), then start or
resume a terminal captain:

```toml
[panel]
enabled = true
```

The panel opens on the right and the native captain keeps keyboard focus.
Click the panel or use Herdr's pane navigation before using the
[panel controls](#side-panel-controls). See [panel settings](settings.md#side-panel-settings)
to change the split or refresh cadence, and [placement](placement.md#side-panel-crew-server)
for where foreground crew run. The panel replaces the automatic usage dashboard.

### Read the session at a glance

The header shows the project, branch (or short commit for a detached `HEAD`),
session age, and tracked change totals when Git stats are available.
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
letter, path (leading directories shorten to `…/`), and `+N −N` per file (`bin`
for binary files). The counts and list compare the project's working tree
with `HEAD`, including staged and unstaged changes to tracked files. The header
labels this scope; failed Git reads show their reason instead of change counts. Untracked
files, submodule changes, and separate crew worktrees are not shown. A long list
scrolls in a window with an `a–b of N files` row. If the list exceeds its read
limit, the totals still show but the list says `Too many files to list.`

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
command, so confirm its update once. Until installed, opening a native crew shows
the exact entry to add manually.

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
