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

To open a side panel when launching the terminal captain, add this to your
[settings](settings.md):

```toml
[panel]
enabled = true
```

The native captain keeps 70% of the split by default, and the panel refreshes every second.
Use `[panel] ratio` to change the split and `[panel] interval` to change the refresh and viewer restoration cadence.

The native captain stays on the left and keeps keyboard focus. The panel header
shows tracked changes against `HEAD` as `+N −N · K files` when Git stats are available.
On a detached `HEAD` it shows the short commit in place of a branch name.
It shows `N waiting on you` only when crew have pending questions or grant requests.
Each crew entry shows the name and color-coded status above the assignment label
(or clipped task text if no label was set). The age shows time in the current
status and is blank if its start time was not recorded. Pending questions and
grants appear as `? asked` and `! grant`; `failed`, `cancelled`, and `lost` only
appear when recorded.

The divider, selected crew details, Session totals, and list key hints stay
at the bottom of the pane as the list scrolls above them. In very short panes,
Session totals take priority. The selected crew member's name and known cost
appear on one line, with the model (without a provider prefix) and known context
usage on the next. Context is shown as used/limit and percent (for example,
`171k/200k 86%`), in amber from 80% and red from 95%. The panel takes the place
of the automatic token-usage dashboard, if enabled.

The `▸ +N −N · K files` row is closed by default. Press ↑ from the first crew
member to reach it, then Enter (or click) to open the changed-file list: status
letter, path (leading directories shorten to `…/`), and `+N −N` per file (`bin`
for binary files). The list is the same tracked diff as the counts; untracked
files are not shown. A long list scrolls in a window with an `a–b of N files`
row so the crew stays in view. Use the mouse wheel or ↑/↓ to move the selection.
Enter on the row, or Esc in the list, closes it.

Enter or a click on a file opens its unified diff in the panel: line numbers and
`+`/`−` in a gutter, tinted added and removed rows, changed words emphasized,
`⋯` rows for hunks, and long lines wrapped with a blank gutter. Python files get
syntax colors; other files are plain text. The mouse wheel, ↑/↓, or `j`/`k`
scrolls; PgUp/PgDn or `b`/Space pages, `g`/`G` jumps to the ends, and Esc (or a
click on the back row) returns to the same file. The view is read-only and uses 256 colors when the
terminal has them, otherwise plain rows with green and red text. Diffs are read
with the panel's hardened Git, never external diff or textconv drivers, and stop
at 512 KB with a `diff truncated` row. Large diffs can omit the changed-word
emphasis.

Foreground crew are parked outside the captain tab. Use ↑/↓, `j`/`k`, or a click
to select a crew member. Enter or double-click opens the crew inside the panel,
without creating a tab. Native attach occupies the entire panel pane: no header,
return row, or terminal emulator is layered over the CLI. Returning redraws the
list with the same selection and leaves the crew running. Background crew open a
wrapped, scrollable read-only report. The mouse wheel, ↑/↓, or `j`/`k` scrolls;
Esc returns.

On first panel launch, Captain shows one `[[keys.command]]` entry for your Herdr
config and asks before appending it. Confirm with `y`; Enter or Esc declines.
Existing content, symlinks, and the sidebar toggle are preserved. An already
installed entry is skipped. Older Captain return commands are offered an update,
also requiring confirmation; unrelated bindings are never replaced. After
confirmation Captain reloads Herdr config. The command uses the stable root entry
point, `<python> -I -m captain_barbossa panel return "$HERDR_ACTIVE_PANE_ID"`, rather
than an internal module path; `-I` keeps the project directory from shadowing the
installed package. A binding installed before `-I` was added counts as an older
command, so confirm its update once. Until installed, opening a native crew shows
the exact entry to add manually.

Return with your **Herdr prefix, then Backspace** (`prefix+backspace`). For
example, if your Herdr prefix is `ctrl+a`, press Ctrl+A, then Backspace. Never
use prefix+q for this: it detaches the outer Herdr session.
The binding acts only on an active, identity-checked panel view. Other native
keys, including Esc and x, remain with the attached CLI. Attach uses the panel's
actual terminal size; widen the panel if the native app needs more columns.

If the panel or its crew server cannot start, or Herdr gives the panel pane no
terminal identity, the launch stops and closes what it opened; set
`[panel] enabled = false` to launch without the panel. The panel runs under
`python -I`, so the project directory cannot shadow the installed package.
Changing the setting takes effect at the next launch; until then, crew routing
follows what the running launch started.

The panel is off by default and does not apply to pane-free launch plans. To run
it manually from another pane in the same workspace and project, use
`captain --session <session-id> panel`.
A manually run panel shows existing crew; it starts no crew server and is not the destination for `captain focus`.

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
