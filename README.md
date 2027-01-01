# Captain Barbossa

[![CI](https://github.com/dev-preetamraj/captain-barbossa/actions/workflows/ci.yml/badge.svg)](https://github.com/dev-preetamraj/captain-barbossa/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/captain-barbossa)](https://pypi.org/project/captain-barbossa/)

Captain Barbossa launches a native agent CLI (Claude Code, Codex, pi, Grok) as a
**captain** inside [Herdr](https://herdr.dev), in the Herdr desktop app
(recommended) or the Herdr TUI. The captain recruits further native agents as
**crew** in new Herdr terminals, so a team of native agent sessions can work on
the same project at once. The optional [side panel](docs/captain.md#side-panel)
puts crew, background reports, and tracked diffs beside the captain without
replacing the native CLIs. Captain uses Herdr rather than a separate coordination
daemon or tmux layer, plus a small graph memory stored outside the repo and a
curated repo scope committed with it.

In the local Herdr desktop app, `[panel] enabled = true` installs a personal
Captain layout with Huddle cards, a Captain overview tab, inline pane-less crew
terminals, background reports and Changes. The overview includes release notes
and empty-state tips. Only **Next tip** requests a generated note; set
`[panel] generated_notes = false` to avoid model calls. Installing over the active
Captain layout reloads its mods and restores pane focus. The panel is off by
default. See the [desktop panel guide](docs/dashboard.md#herdr-app-captain-panel).

The app has current limits: no managed captain checkouts, remote spaces, splits,
relayout, manual `captain panel` command or recruitment from legacy temp-root
sessions. See [Start in the Herdr desktop app](docs/captain.md#start-in-the-herdr-desktop-app).

![Captain in the Herdr desktop app with four crew and the Changes panel open](docs/assets/captain-barbossa-demo.png)

*The interactive demo on [captainbarbossa.com](https://captainbarbossa.com), a
scripted replica of Captain in the Herdr desktop app. Try it on the site.*

## Requirements

- macOS or Linux, Python 3.11+
- `curl` for the installer
- The [Herdr desktop app](https://herdr.dev/download/), recommended. Herdr for Mac
  needs Apple silicon.
- Or the [Herdr TUI](https://herdr.dev/docs/cli-reference/), as your terminal workspace
- Claude Code, Codex, pi and/or Grok, installed and already signed in

## Install

```sh
curl -LsSf https://captainbarbossa.com/install.sh | sh
```

The installer adds uv if needed. If it updates your PATH, open a new terminal
before running `captain`.

## Upgrade

```sh
captain update
```

This runs `uv tool upgrade captain-barbossa`. Running captains keep the old
code until restarted with `captain --session <session-id>`. It is refused, naming the
crew, while any protocol crew is still running, so no owner continues on replaced code;
dismiss them first.

## Quickstart

1. Get the [Herdr desktop app](https://herdr.dev/download/).
2. Install Captain, as above.
3. Turn on the panel. Add this to `.captain/settings.toml` in your project, or to
   `~/.captain/settings.toml` for every project:

   ```toml
   [panel]
   enabled = true
   ```

4. Run captain in a Herdr app terminal at your project, not an ordinary shell:

   ```sh
   captain --agent codex
   # Ask the captain: "Review the current changes." (read-only: runs as a background crew)
   # Then ask: "Wait for Jack."
   ```

The captain stays in the current terminal and recruits crew as pane-less
terminals that the panel opens inline. Without the panel, crew open in unfocused
app tabs. You can ask it for every crew operation in plain language or run the commands
below from a shell attached to the same session.

To use the Herdr TUI instead, skip steps 1 and 3 and run `captain` in a terminal
inside a Herdr TUI workspace. Crew then fill the declared tab layout. The panel is
optional there too, with the same setting.

## Restarting a captain

Find the id with `captain session` before you exit. Then exit the running
agent with `/exit` or Ctrl+D, and rerun:

```sh
captain --session <session-id>
```

Graph memory carries over; the chat transcript does not. You get a fresh
native conversation, not a provider transcript resume. Use `captain session`
to print the ID; `--session ID` selects it when restarting. See
[memory.md](https://github.com/dev-preetamraj/captain-barbossa/blob/main/docs/memory.md)
for what persists.
A restart also reloads the session's [working-state checkpoint](https://github.com/dev-preetamraj/captain-barbossa/blob/main/docs/captain.md#working-state-checkpoints), if one was saved.

`captain --rename NAME` names the current session (`--session ID` targets another).
An unnamed session is titled by the captain's own model: while it has no name,
its instructions ask for a 2-5 word title of the first task via
`captain --rename TITLE --if-unnamed`, run alongside its first command. That flag
never replaces a name, so your rename always wins; a session not titled yet,
including one from before titles, shows `-` until its next launch titles it.
`captain --resume` opens a searchable picker of this project's sessions (title, last
activity, crew; no id). Without a terminal it prints the plain list, or reports none.
`captain --resume NAME|ID` skips the picker; a name shared by several sessions is
an error, so use the ID. Resume starts in the saved checkout and refuses a missing
or replaced one. For a Captain-managed worktree, use `--resume` to return to its
workspace or recreate it if Herdr confirms it is gone. Rename and resume do not
combine with a subcommand.

## Pane-free launch plans

`captain launch-plan --agent pi --model MODEL [--effort LEVEL] [--session ID]`
returns one versioned JSON object for a desktop host to start `pi --mode rpc`
over pipes. It needs no TTY or Herdr pane and does not start the CLI. Only pi RPC
is supported; missing choices and failures return structured errors and a nonzero
exit status. Agent/model settings may supply new-chat choices; no picker opens.

Preparation may create Captain session and extension files outside the checkout.
The `env` field contains overrides only (`null` means unset), never inherited
credentials. The host applies these to its own environment. `--session ID`
requires the exact existing pi session file recorded by the captain extension;
unlike terminal restarts, it resumes that native chat or fails, never starts a
fresh one. An omitted model on resume preserves pi's saved model. This does not
make Herdr-backed crew recruitment pane-free. `launch-plan` refuses managed
captain checkouts; use `captain --resume` for those sessions.

## Starting a captain

Launch `captain` from an interactive Herdr terminal in your project: a Herdr app
terminal, or a terminal in a Herdr TUI workspace.

```sh
captain                         # asks: Claude Code, Codex, pi, Grok?
captain --agent claude          # Claude Code in this pane
captain --agent codex           # Codex in this pane
captain --agent pi              # pi in this pane
captain --agent grok            # Grok in this pane
captain --prompt "Inspect this project"
```

`--agent claude|codex|pi|grok` selects the native CLI, `--prompt TEXT` supplies its
first task, `--session ID` resumes Captain state, `--resume [NAME|ID]` picks a
session to resume, `--rename NAME` names one, and `--no-dashboard` skips an
enabled dashboard for this launch.

It renames the current tab to **Captain Barbossa** and replaces itself with
the chosen native CLI, so native input, history, permissions, and login all
stay with that agent.

Outside Herdr, `captain` offers to bootstrap a Herdr TUI workspace instead of
failing. If the Herdr CLI is missing it asks before running Herdr's installer
(`curl -fsSL https://herdr.dev/install.sh | sh`); then it opens a Herdr TUI
workspace at the project, starts captain there with the same `--agent`,
`--session`, and `--prompt`, and attaches your terminal to it. Declining, or
running non-interactively, leaves the old error untouched. In a Herdr app
terminal it never bootstraps, so to use the app, run `captain` in an app terminal.

See [settings.md](https://github.com/dev-preetamraj/captain-barbossa/blob/main/docs/settings.md)
for launch defaults and
[troubleshooting.md](https://github.com/dev-preetamraj/captain-barbossa/blob/main/docs/troubleshooting.md)
for launch failures.

## Starting a captain in a worktree

This works in Herdr TUI only, because the desktop app does not support managed
captain checkouts. Run it from an interactive shell, not from a running captain:

```sh
captain --worktree feature/search --agent codex
```

This creates a new branch from local `main` and opens a separate Herdr workspace
in its checkout. Use `--base REF` for another local base, or `--worktree-path PATH`
for a new folder outside the main checkout. By default the folder is under the
sibling `<repo>.worktrees/` directory. Uncommitted changes are not copied. The
panel and shared crew use the new checkout, while project memory and the session
namespace are shared with the main checkout.

`captain worktree list` shows Captain-managed checkouts. To remove a clean one
while keeping its branch, run `captain worktree remove NAME` from outside it.
This also works if the checkout was created but the launch never entered its
session. Removal refuses unsafe Git configuration or a `HEAD` that no local
branch or tag contains. When the captain requests removal of its own checkout,
removal is queued until it exits. `--confirm-ignored` authorizes deleting ignored
files, not tracked changes or non-ignored untracked files. See the
[captain guide](docs/captain.md#start-a-captain-in-a-new-worktree) for launch,
resume, and removal safeguards.

## Recruiting crew

`captain crew` opens a native agent in the same workspace and project, then
submits its task without stealing focus. `NAME` is optional; flags select the
agent, model, pane or tab, split target, and direction. In the Herdr app, crew
open in unfocused tabs, or as pane-less terminals that the panel opens inline
when the panel is on. The app has no splits: a concrete `--direction` or
`--split-pane` is refused, and `--placement pane` is treated as a tab request.

```sh
captain crew --task "Review the current changes"
captain crew Gibbs --task "Review the current changes" --agent claude --model mid \
  --placement pane --split-pane auto --direction auto
```

Omitted flags resolve in code: `[crew] agent` is empty as shipped and follows the
captain's CLI, model uses the configured crew tier (`cheap` as shipped), and
`[crew] placement = "auto"` selects the next slot and reports `defaults.toml` as
its source. Explicit flags win; split flags imply a pane. Recruitment prints each
choice's source. Only an empty crew agent with no captain metadata needs a picker
(or explicit `--agent` in a non-TTY). Only the captain recruits; crew forward
delegation requests to it. See
[crew.md](docs/crew.md)
for naming, launch behavior, checkout modes, failure handling, and editing guardrails.

Claude crew use the native pane path. Codex protocol crew have a detached owner
driving `codex app-server` over a private Unix WebSocket. After the first turn
finishes, the pane attaches the native Codex TUI to that thread; users can type there.
`tell`, `answer`, `interrupt` and `model` also remain available. Mail reaches a busy protocol crew mid-turn, at its next
tool step. A missing viewer never stops the crew, and closing it is not a dismissal.
Codex protocol crew run every command and patch it cannot prove harmless past the
same approval gate and one-shot grants as the hooks. Pi protocol crew retain their
native TUI and managed pane writer; a private authenticated extension socket carries
mail and controls, alongside the existing approval/history extension. Grok and
`--background` crew are unchanged. `[crew] transport = "pane"` falls back to the
pane-driven Codex/pi paths. In the Herdr app, Codex crew always use the pane
transport and only pi keeps the protocol path; see
[protocol-crew.md](https://github.com/dev-preetamraj/captain-barbossa/blob/main/docs/_internal/protocol-crew.md).

Crew use the captain working tree by default, including its dirty, staged, and
untracked files. Give simultaneous shared-checkout writers disjoint files and
serialize edits to the same file. When `[crew] isolation_enabled = true`,
`--checkout auto|shared|worktree` selects shared work or a detached Git worktree;
`auto` isolates writable recruits with no owned paths or overlapping ownership.
If the captain is already in a linked worktree, use `--checkout shared` instead
of isolating a recruit. Isolated results include only owned paths. Review them with `captain result show`,
then use `result apply` to copy them into the captain checkout unstaged or
`result discard --reason TEXT`; retained checkouts appear under `captain worktree`.

Use `--profile NAME` on `crew`, `crew --background` and `quiet` to add a curated
skill profile to the worker's instructions. A profile changes only what the worker
is told, never its agent, model, checkout, placement or grants. `captain profile list`
shows each profile and when to use it, and `captain profile show NAME` prints the
rules. The captain picks a profile by its `use_when` text and uses one you name.
Write your own in `~/.captain/profiles/NAME.toml`. Built-ins include `writing`
for prose, `code-review` for evidence-backed, ranked defect findings, and
`overengineering-review` for behavior-preserving cuts in changes, plans or codebases.
They draw on MIT-licensed material from pstack, Matt Pocock's skills and ponytail (see
`THIRD_PARTY_NOTICES.md`). See
[profiles.md](docs/profiles.md) for the file format and size cap.

## Placing crew

In Herdr TUI, automatic recruits fill `[placement] captain_tab`, then existing
crew tabs, then a new `[placement] crew_tab`. The declared arrays are columns
whose numbers are pane counts; crew fill breadth first.

```sh
captain crew Gibbs --task "Review UI" --placement pane \
  --split-pane auto --direction vertical
```

`--placement pane|tab`, `--split-pane ID|auto`, and
`--direction vertical|horizontal|auto` override the grid for one recruit. See
[placement.md](https://github.com/dev-preetamraj/captain-barbossa/blob/main/docs/placement.md)
for slot order, split ratios, dismissal behavior, and validation.

## Choosing models

`--model` accepts a provider-neutral tier, model ID, or alias:

| Tier     | Claude Code      | Codex                | Grok                |
|----------|------------------|----------------------|---------------------|
| `cheap`  | claude-haiku-5-5  | gpt-5.6-luna         | grok-4.7-build-fast  |
| `mid`    | claude-sonnet-5-5 | gpt-5.6-sol          | grok-4.6             |
| `strong` | claude-opus-5-5   | gpt-6-astra          | grok-4.7             |

**`cheap` is the configured default** when `--model` is omitted, rather than
falling through to whatever the native CLI uses. When recruiting, the captain
chooses a tier by task complexity: `cheap` for a focused fix or established
pattern, `mid` for a normal feature or change inside one area, and `strong` for
design, debugging, or multi-file and long-context work. Risk or importance
alone does not call for a stronger model.

Retier a running crew with `captain model <name> cheap|mid|strong` when its
model stops fitting the work, such as a cheap crew that is stuck or a
mechanical follow-up on a strong crew.

Free text also works and is matched to the closest model the chosen CLI
offers (exact IDs and aliases first, then prefixes, substrings, and close
spellings): Claude Code also offers `claude-fable-5-1` (fable); Codex also
offers `gpt-5.6-terra`, `gpt-6-luna` (luna), `gpt-6-sol`, `gpt-6.1-terra`
(terra), `gpt-6.1-sol`, `gpt-6.2-sol` (sol) and `gpt-6.2-astra` (astra); Grok
also offers `grok-4.5`. [models.md](docs/models.md) lists every ID and alias.
Ambiguous or unknown text reports the options and creates nothing.

```sh
captain crew --task "Debug the failure" --model strong
```

See [settings.md](https://github.com/dev-preetamraj/captain-barbossa/blob/main/docs/settings.md)
for retiering providers and setting model defaults.

## Configuring defaults

Nothing is required. Project settings override global settings one key at a
time, and CLI flags win for one invocation. `init` writes a fully commented
template for a new file; existing files are left untouched.

```sh
captain init
captain init --global
```

The only flag is `--global`; without it the command writes
`<project>/.captain/settings.toml`, otherwise `~/.captain/settings.toml`. See
[settings.md](https://github.com/dev-preetamraj/captain-barbossa/blob/main/docs/settings.md)
for precedence, validation, and the complete key list.

## Waiting for crew to finish

```sh
captain wait Jack
captain wait Jack --timeout 300
captain wait Jack --json --ack <delivery-id>
```

New crew use explicit assignments: `wait` reports activity, questions, approval
prompts, or completion; native idle alone does not mean the assignment is done.
Claude Code crew, and Codex crew on 0.164.0+ once the user trusts the launch
hooks in Codex's review prompt, block their own turn via a `Stop` hook until
mail is read and the assignment finishes or asks a question; untrusted or older
Codex falls back to `notify`. Pi checks the same `Stop` decision before settling
and requests one continuation when blocked.
Crew never stop at a native permission prompt: Claude crew run in auto mode and
hooks deny only risky effects (losing others' work, history rewrites, push/publish,
writes outside the checkout) with a reason. The crew then asks; with your OK the
captain runs it or issues a one-shot `captain grant`. Grants are a guard-rail, not a
security boundary; grok has no hooks, so only its auto mode applies.
Notifications repeat until acknowledged with `--ack`; `--json` returns a stable
envelope with status, delivery ID, crew, assignment ID, and summary.
`--timeout SECONDS` overrides the 86400-second default. It follows native
lifecycle events, with transport-specific behavior documented in
[assignments.md](docs/assignments.md).

## Sending a follow-up

```sh
captain tell Jack "also update the changelog" --assignment <assignment-id>
```

`tell` appends to an active assignment while keeping the pane, model, and
conversation; it does not replace the original task. New assignments declare
owned paths with repeated `--owns PATH` (absolute paths outside the checkout are
allowed) and grants with repeated `--allow ACTION`.
Use `ask`/`answer` for a question, `done --report` for completion, and
`assign --handoff` to reuse a finished assignment's crew. Dismissed crew are refused.

`crew` and `assign` take `--verify TARGET`, a root Makefile target checked as
`captain do run` checks one, and require `--allow test`. At `done` the run must earn
the verdict the crew gate would give that crew for `make TARGET` against the current
Makefile (today only `make test` passes); otherwise the receipt says NOT RUN with the
reason code and nothing executes. `done` then runs it in the crew's checkout and
records a receipt beside the report: target, exit code, duration, the last output
lines, and the full log under the session directory. A failing run is recorded, not
refused, so `wait` shows the real result whatever the report claims. The receipt
leads the delivery, and report lines starting with `[verify]` are quoted so they
cannot pose as one.

`assign`, `tell`, and `answer` write a durable mail file. A protocol crew's owner
submits each body once and the mail counts as read only when the native shows it
consumed it (Claude replays the message, Codex records it as a user item); a refused
submission is resubmitted at most three times, then bounced, and `done` is refused
while mail is still in flight. For pane-transport Claude crew,
every ring is the fixed wake line; native hooks deliver the body as
`additionalContext` and write its receipt after flushing it. For other providers,
the first ring prompts the assignment plus a line to run `captain inbox NAME`;
a landed body already counts as delivered, and a later ring is the inbox line alone.
`inbox` remains a manual re-read and receipt writer. `done` receipts landed mail;
undelivered mail is served in its refusal.
Newly launched crew may omit `--assignment` on `ask`, `done`, and `check`: their
launch-bound `CAPTAIN_ASSIGNMENT` is validated against crew identity, incarnation,
and the active assignment. Missing or stale context fails; captain calls and
replacement assignments still require explicit IDs. See
[assignments.md](docs/assignments.md)
for assignment and event-cursor behavior.

## Checking crew status

```sh
captain status
captain status --all
```

`status` prints each crew's name, provider, model, pane, task, and evidence-based
`state:… source:… detail`. Missing evidence stays `unknown`; native idle is not done.
`--all` includes dismissed crew. See
[crew.md](docs/crew.md)
for fallbacks and output details.

## Watching crew token usage

```sh
captain dashboard
captain dashboard --interval 5
captain dashboard --refresh-prices
```

`captain dashboard` refreshes a plain-text table of the session's crew in the
current pane every 2 seconds by default (`--interval SECONDS` to change that).
Usage reads use cached prices; only `--refresh-prices` opts into a background
network refresh when the cache is missing or stale.

A captain can also open it for you: set `[dashboard] enabled = true` in
`.captain/settings.toml`. Launching `captain` in Herdr TUI then splits a second
pane below itself, titled **Dashboard**, running the same table. The Herdr app
opens a separate tab without selecting it. A launch that opens the side panel
skips it. It is off by default; `captain --no-dashboard` skips it for one launch
even when it is enabled.

```text
NAME    AGENT               STATUS   CTX NOW    CUM TOK  CUM $ $/h 10m
CAPTAIN claude/opus-5       idle     .....   7%   2.70M  $2.66   $1.84
Jack    codex/gpt-5.6-terra idle     #....  11%    130k  $0.07   $0.05
Will    claude/haiku-4-5    idle     ##...  31%    366k  $0.09   $0.00
TOTAL   -                   -        -            6.30M  $3.38   $1.89
TOTAL includes retired(1): 3.10M tok/$0.56; USD list est; rounded
```

The table distinguishes live context from cumulative tokens and list-price
cost, keeps dismissed crew in totals, and marks unknown readings instead of
inventing zeroes. See
[dashboard.md](https://github.com/dev-preetamraj/captain-barbossa/blob/main/docs/dashboard.md)
for every column, pricing and context sources, provider limits, totals, and
responsive pane behavior.

## Focusing crew

Tell the captain "focus on Jack", "switch to Will", or "take me to
Elizabeth", or run the command directly:

```sh
captain focus Jack
```

Names are case-insensitive; crew IDs and Herdr agent names also work.
`focus` has no flags and never sends input or interrupts work. See
[Focusing crew](docs/crew.md#focusing-crew) for native panes and side panel views.

## Switching a running crew's model

Ask the captain to step a crew up or down a tier when its model stops fitting
the work, or run the command directly:

```sh
captain model Jack strong
captain model Will cheap
```

The model argument accepts a tier, model ID, or alias. The command verifies
the native CLI's confirmation and keeps the pane, conversation, and assignment.
See [crew.md](docs/crew.md)
for provider-specific effects and failure behavior.

## Dismissing crew

```sh
captain dismiss Jack
```

`dismiss` permanently closes the pane, records the dismissal, and frees the name
for reuse. An explicit handoff is needed only to carry the old assignment forward.
Once a crew's done report is acknowledged, the captain dismisses it without asking; dirty owned files do not block it, but Git verification failures and unreachable reported commits do.
In Herdr TUI, after any dismissal auto-placed foreground crew are repacked into the configured tab shapes, filling gaps from the last occupied slots and closing emptied trailing tabs.
Use `captain relayout` to repack manually; tabs containing hand-placed or non-crew panes stay untouched. The app has no relayout.
`--confirm-unlanded` accepts Git-reported unlanded work only for forced, retry or dead-workspace dismissals.
`--force` is for when the user explicitly says to dismiss without a report; unread mail is still bounced and worktree results are still retired through the normal safety checks.
Unread mail is bounced, not delivered, and the command reports which messages
bounced. After a Herdr workspace disappears, `captain --session ID dismiss Jack`
from a new workspace releases that session's crew once Herdr confirms the old
workspace gone: no done report is needed, no pane is closed, unlanded work is
still refused, and a managed writer stays `cleanup_pending` until its shutdown is
confirmed, or until its owner is confirmed dead with its process group gone
(e.g. after a Herdr restart). See
[crew.md](docs/crew.md)
for dismissal and shared-checkout guardrails.

## Inspecting files, state, and Git

```sh
captain inspect files src
captain inspect read README.md
captain inspect search "literal text" src
captain inspect state repo graph.json
captain inspect git diff --staged
```

`inspect` runs without Herdr lookup. Paths are literal and project-bounded,
except that `files`, `read` and `search` accept an absolute path outside the
checkout (crew: never captain state);
`state` selects only `session`, `project`, or `repo` storage (crew: repo only).
Git operations are fixed: `status`, `log`, `current-branch`, `root`, `diff`,
`branches`, `ls-files`, and `grep --text TEXT`.
No shell, arbitrary flags, or external helpers are accepted. Results are JSON,
bounded to 64 KiB, 200 results, 10,000 entries, 8 MiB searched, and five seconds;
limits produce truncation markers or explicit errors. Filesystem deadlines are
cooperative. Git requires a trusted system installation and an ordinary stable
local checkout or a registered linked worktree; unregistered or non-reciprocal
linked worktrees, partial clones, alternates, and unsupported config are refused.
Git must be root-owned at `/usr/bin/git` on Linux or the Command Line Tools
installation on macOS; the macOS `/usr/bin/git` launcher is not used. Reads accept
regular UTF-8 text files; `files` and `search` skip symlinks and the directories
`.git`, `.venv`, `venv`, `build`, `dist`, `__pycache__`, `.ruff_cache`,
`.mypy_cache`, `.pytest_cache`, `.tox`, `target`, `.next` and `node_modules`, and
direct symlink reads fail. Native sandbox permissions still apply. See
[ownership.md](docs/ownership.md) for protocol and safety limits.

## Running work without a crew pane

`captain do` runs synchronous, deterministic work without recruiting crew:
`commit --message TEXT [PATH ...]` stages named paths, refuses staged entries
outside that scope or files mixing staged and unstaged changes, then commits the
verified index (omit paths to commit the existing index); `push` pushes the current
branch and sets its upstream on the first push; `branch NAME` creates and
switches to a branch; `switch NAME` switches to an existing branch; `fetch`
fetches from the remote; `pull` is fast-forward only.

`captain do run TARGET` runs a literal target declared in the root Makefile.
Outward-facing, destructive and history-rewriting actions require explicit user
authorization; a concrete request already authorizes its stated scope. Declaring
a target grants no permission. Git verbs still expose no force or rewriting flags.

For an operation request such as 'push the code', the captain runs `captain do push`
directly within that authorization, never through crew, quiet, a model, or a resolver.
Missing arguments or authorization are requested before execution.

`captain quiet` runs one headless model turn using the session captain's native
CLI, prints its report, and needs no crew assignment or wait. It is read-only
by default; repeat `--write PATH` to name files it may edit, leaving edits
unstaged, or `--read DIR` to let a read-only turn read outside the checkout. `--diff worktree|staged` appends the selected Git diff to the task;
`--model` selects a tier or model (the configured crew tier by default), and
`--timeout SECONDS` overrides the 900-second limit.

```sh
captain do run test
# Explicit synchronous opt-in; the captain defaults read-only work to a background crew:
captain quiet --task "Review the current changes" --diff worktree
captain quiet --task "Correct the setup instructions" --write README.md
```

Execution commands record runs in the session's `events/captain.jsonl` so work
without a pane can be reviewed afterward. They are captain-only commands.

### Crew session cleanup

Cleanup freezes usage and considers only native session identities recorded for
that crew incarnation. It never targets the captain's history or unrelated native
sessions. Claude cleanup removes the crew's recorded transcripts, their UUID sidecar
files and sessions recorded after `/clear`. Claude's shared prompt history is kept,
not rewritten; a complete record lists it as residue, and it does not block pruning.
Missing hooks/manifests, unobserved or ambiguous identities, partial provider
coverage and unknown writers remain reported as pending, partial, or unsupported,
with no broad deletion. Retained non-complete native-history journals block session
pruning. Authoritative lifetime checks and the usage freeze happen before any
targeted native deletion.

Each captain launch starts one detached cleanup worker, so startup does not wait
for it. The worker retries retained cleanups at every session age, including
stopped crew still in the current roster, and prunes sessions older than seven days
that have no live agent or unresolved work. A cleanup that fails the same way
retries at most once a day after its first attempt; `dismiss` retries at once.
Retry bookkeeping does not restart the seven-day clock.

### Background crew

`captain crew --background --agent codex|pi --task TEXT [NAME] [--model ...]` runs
the same read-only headless turn as `quiet`, without blocking the captain: a crew
with a name, assignment and report, but no pane. The captain defaults all delegated
read-only work (research, exploration, review, code questions), even one bounded turn, to it;
synchronous `quiet` or a visible read-only crew only when you ask, and writable work
stays foreground. A requested provider that cannot run it (claude, grok) is never silently
switched. Its report or failure arrives
through `wait` like any crew's, and a pi captain watches it automatically. pi takes a
steered message in only once its current turn ends, so a delivery can reach its history
late; the watch warns after 30 seconds and keeps checking history until it expires,
acknowledging the delivery only once it is there and never resending it.

- Opt-in only; plain `captain crew` is unchanged. Placement flags, `--owns`,
  `--handoff`, `--verify`, any `--allow` beyond `read`/`search`, a non-finite timeout, and the
  `claude` and `grok` agents are refused before anything is reserved.
- Only codex and pi run in the background, because only their read-only gate holds
  against the user's own configuration: codex ignores the user's config under its
  OS read-only sandbox, and pi adds `--no-extensions --no-mcp --exclude-tools
  mcp__* --no-skills --no-prompt-templates --no-approve`. A headless claude turn
  still runs the user's hooks and honours their settings' allow rules, and grok
  documents no flag to drop its MCP servers and plugins. `quiet` is unchanged for
  all four.
- A detached owner process runs the native CLI under a guard that leads its own
  process group, bounded by `[crew] background_timeout` (1800 seconds by default)
  and 8 MiB of output. When the run ends, for any reason, the whole group is
  killed. If the owner itself dies, at any point, the guard kills the group. That
  contains every process that stays in the group; one that leaves it (`setsid`,
  daemonizing, its own process group) is outside it and can outlive the run, and
  the owner stops waiting for output it holds after 5 seconds. The owner records exactly one outcome:
  `done` with the report, or an `error` for a failure, timeout, oversize output or
  cancellation. An exit status never counts as success; only a complete result
  document does.
- `captain interrupt NAME` asks the owner to stop the run and reports whether the
  cancel took effect or completion won; only the owner signals the native CLI. If the
  owner is gone, `status` shows `state:failed` with `[background-lost]` and the next
  `wait` records and delivers it; nothing is restarted.
- `tell`, `answer`, `focus` and `model` are refused: there is no conversation to
  continue. `dismiss` works once the outcome is acknowledged.
- The run continues when the captain exits; its outcome is delivered when the session
  is reopened with `captain --session ID`. `wait` and `interrupt` with `--session` need
  no Herdr pane when every crew they reach is a background crew. A session started by
  an older captain in temporary storage refuses `--background`.

Background execution remains one read-only headless turn in its selected checkout;
provider-specific read-only controls still apply. There is no PTY, persistent daemon,
worker pool, or automatic commit.

```sh
captain crew --background --agent codex --task "Find why startup is slow; report the cause"
captain status
captain interrupt Jack --reason "no longer needed"
```

## Memory

Captain stores session and project graph relationships outside the repository,
a third `repo` scope committed with the code as `.captain/graph.json`, and a
fourth `user` scope of your own cross-project preferences, loaded into every captain.
`add` accepts `--scope session|project|repo|user` plus `--because` (repo) and
`--supersede` (repo, user); `forget SUBJECT RELATION --scope user` drops a
preference; `show` accepts `--scope`, `--all`, and `--json`; `path` accepts
`--scope session|project|repo|user`; `prune` accepts
`--older-than DAYS`. `query` performs case-insensitive literal substring search over stored
subjects, relations, and objects in all four scopes; no external tool is needed.
`show` and `path` do not create, migrate, lock, or rewrite memory; scoped JSON
reads only the selected scope.

```sh
captain memory add "rate limiter" "uses" "per-user windows"
captain memory add "test command" "is" "python -m unittest" --scope project
captain memory add "placement" decided "declared tab shapes" --scope repo \
  --because "even ratios must survive a dismissal"
captain memory add "commits" "style" "conventional, no AI attribution" --scope user
captain memory forget "commits" "style" --scope user
captain memory init --apply
captain memory show
captain memory show --scope repo
captain memory query "rate limiter"
captain memory path
captain memory prune --older-than 30
```

The default scope is session; project facts survive into future sessions. New
sessions live in the durable state root, so a reopened session still holds its
assignments and undelivered outcomes; one created by an older captain in OS temp
storage is opened where it is. The main checkout and its validated linked
worktrees share one project namespace. Crew share their captain's session and
project memory. Repo facts come from the bound checkout and are shared with the
team through version control, so the code fixes their
shape: an explicit `--scope repo` only, a relation from the closed set
`decided|method|convention`, a required `--because` rationale, deterministic
sorted bytes that re-add as a no-op, and `--supersede` to change one rather than
newest-wins. Nothing is committed for you.

User preferences are stored once in the state root and lead every captain launch,
resume and `recover`, so you never repeat them. They hold one value per subject
and relation, their total size is capped at write time (`[memory] user_limit`), a
project can opt out with `[memory] user_enabled = false`, and crew can neither
read nor write them. The current request and repo rules override a preference, and
no preference grants permission.

`captain memory init` seeds that graph from the rules the project already
states, the counterpart of `captain init` writing `.captain/settings.toml`. It
reads `AGENTS.md`, else `CLAUDE.md` (`--from PATH` overrides), turns each bullet
under a `Rules`/`Key facts` section into one `convention` fact, and previews
them until you pass `--apply`. Re-running adds only what is new. See
[memory.md](https://github.com/dev-preetamraj/captain-barbossa/blob/main/docs/memory.md)
for paths, identity, retention, literal search, and pruning safeguards.

## Running commands from another pane

These commands run inside the launched agent's environment. From a separate
Herdr shell in the same project/workspace, pass the session explicitly:

```sh
captain --session <session-id> memory show
captain --session <session-id> crew --task "Check boundary cases"
captain --session <session-id> --agent codex
```

`--session` reuses the captain's graph memory; it starts a fresh native
conversation, not a provider transcript resume. See
[memory.md](https://github.com/dev-preetamraj/captain-barbossa/blob/main/docs/memory.md)
for session and project identity.

## Troubleshooting

For install, TTY, crew startup, approval, model confirmation, session,
memory-root and ambiguous-name failures, see
[troubleshooting.md](https://github.com/dev-preetamraj/captain-barbossa/blob/main/docs/troubleshooting.md).

```sh
herdr agent read Jack
```

Read the affected pane before retrying or approving anything.

## Command reference

| Command | Purpose |
|---|---|
| `captain [--agent claude\|codex\|pi\|grok] [--prompt TEXT] [--no-dashboard] [--no-plugins]` | Start a captain in this pane |
| `captain crew [NAME] --task TEXT [--label TEXT] [--profile NAME] [--checkout auto\|shared\|worktree] [--owns PATH] [--allow ACTION] [--handoff ID] [--verify TARGET] [--agent ...] [--placement pane\|tab] [--direction ...] [--split-pane ...] [--model ...]` | Recruit crew |
| `captain crew [NAME] --background --agent codex\|pi --task TEXT [--model ...]` | One read-only headless turn as a paneless crew |
| `captain interrupt NAME [--reason TEXT]` | Stop a crew's current turn; cancels a background run |
| `captain wait NAME [--timeout SECONDS] [--json] [--ack DELIVERY_ID]` | Read and acknowledge a crew notification |
| `captain wait --all [--timeout SECONDS] [--json]` | Read all crew's pending deliveries; acknowledge per name/ID |
| `captain recover` | Read-only JSON recovery digest with preferences, checkout and removal status, reports, memory, assignments, checkpoint and omission counts; Claude and pi reload state after compaction, other captains run this |
| `captain checkpoint --state TEXT --next TEXT [--open TEXT] [--keep TEXT]` | Replace this session's private working-state note; captain only |
| `captain model NAME cheap\|mid\|strong\|<model>` | Switch a running crew's model |
| `captain models [--agent claude\|codex\|pi\|grok]` | List model IDs, aliases, and tier resolutions |
| `captain tell NAME MESSAGE [--assignment ID]` | Append a follow-up to an active assignment |
| `captain inbox NAME` | Print a crew's queued mail oldest first and write the read receipt |
| `captain assign NAME --task TEXT --handoff ID [--label TEXT] [--owns PATH] [--allow ACTION] [--verify TARGET]` | Start the next assignment after acknowledged completion |
| `captain ask NAME QUESTION [--assignment ID]` | Record one pending question; ID may default for newly launched crew |
| `captain answer NAME QUESTION_ID MESSAGE --assignment ID` | Answer that question |
| `captain done NAME [--assignment ID] --report TEXT` | Record explicit completion; ID may default for newly launched crew |
| `captain check NAME ACTION [PATH ...] [--assignment ID]` | Check grants; ID may default for newly launched crew; executes nothing |
| `captain grant NAME --command TEXT --assignment ID` | Let a crew assignment run one exact flagged command once |
| `captain profile list\|show NAME` | List skill profiles with their `use_when` text, or print one |
| `captain inspect files\|read\|search\|state\|git ...` | Bounded local inspection |
| `captain do commit\|push\|branch\|switch\|fetch\|pull\|run ...` | Run deterministic work without crew |
| `captain quiet --task TEXT [--profile NAME] [--diff worktree\|staged] [--write PATH] [--read DIR] [--model MODEL] [--timeout SECONDS]` | One headless model turn; repeat `--write` for multiple files |
| `captain status [--all]` | Print a table of this session's crew |
| `captain dashboard [--interval SECONDS] [--refresh-prices] [--once]` | Refresh a crew token-usage table, or print one frame |
| `captain panel` | Open a side panel in this pane (Herdr TUI only) |
| `captain panel-data snapshot\|captain\|changes\|note\|report\|terminal\|diff` | Read versioned JSON for the desktop panel |
| `captain focus NAME` | Focus a foreground crew's tab or request its side panel view |
| `captain session` | Print the current session id |
| `captain --rename NAME [--if-unnamed]` | Name the current session (the captain titles unnamed ones) |
| `captain --resume [NAME\|ID]` | Pick or list project sessions, or resume one in its saved checkout |
| `captain update` | Upgrade the installed tool |
| `captain init [--global]` | Write a commented `.captain/settings.toml` template |
| `captain relayout` | Repack auto-placed crew into the configured tab shapes (Herdr TUI only) |
| `captain launch-plan --agent pi [--model MODEL] [--effort LEVEL] [--session ID]` | Print a pane-free pi RPC launch plan as JSON |
| `captain plugin add\|remove\|list\|sync\|status` | Register and inspect plugins that supply launch context and crew denials |
| `captain dismiss NAME [--confirm-unlanded] [--force]` | Retire acknowledged crew; confirmation accepts unlanded work only for forced, retry or dead-workspace dismissals; `--force` (only when the user says to dismiss without a report) skips the report, acknowledgement and unlanded checks |
| `captain result collect WORKTREE_ID` | Snapshot an isolated crew's owned paths |
| `captain result show\|apply RESULT_ID` | Review or apply an isolated result unstaged |
| `captain result discard RESULT_ID --reason TEXT` | Explicitly discard an isolated result |
| `captain --worktree NAME [--base REF] [--worktree-path PATH]` | Create a new captain branch, checkout, and workspace (Herdr TUI only) |
| `captain worktree list` | List project captain and selected-session crew checkouts in separate JSON arrays |
| `captain worktree cleanup WORKTREE_ID` | Clean up a retained isolated crew checkout |
| `captain worktree remove NAME [--confirm-ignored]` | Remove a registered captain checkout or queue self-removal at exit; keep the branch |
| `captain memory add SUBJECT RELATION TARGET [--scope session\|project\|repo\|user] [--because WHY] [--supersede]` | Save a memory relationship |
| `captain memory forget SUBJECT RELATION --scope user` | Drop a cross-project preference |
| `captain memory init [--from PATH] [--apply]` | Seed repo memory from the project rulebook |
| `captain memory query QUESTION` | Literal search of stored memory |
| `captain memory show [--scope SCOPE] [--json] [--all]` | Print memory relationships |
| `captain memory path [--scope session\|project\|repo\|user]` | Print a scope's directory without creating it |
| `captain memory prune [--older-than DAYS]` | Remove finished sessions' memory |
| `captain --session ID ...` | Run any command against another shell's session |
| `captain --version` | Print the installed version |

All `NAME` arguments are case-insensitive and accept the crew's display
name, ID, or Herdr agent name.

## Development

See [CONTRIBUTING.md](https://github.com/dev-preetamraj/captain-barbossa/blob/main/CONTRIBUTING.md)
for setting up a checkout, running checks, and the commit/PR workflow. Current
implementation scope is tracked in
[docs/_internal/plan.md](https://github.com/dev-preetamraj/captain-barbossa/blob/main/docs/_internal/plan.md).

Related CLIs: [Herdr](https://herdr.dev/docs/cli-reference/) and
[Codex's additional instructions](https://learn.chatgpt.com/docs/config-file/config-reference).

## License

Licensed under [MIT](https://github.com/dev-preetamraj/captain-barbossa/blob/main/LICENSE).
