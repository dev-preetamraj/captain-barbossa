---
title: CLI reference
description: Find Captain Barbossa commands, arguments, and options for sessions, crew, work, and memory.
section: Reference
order: 18
---
Use this reference when scripting Captain or issuing commands from a second shell. Crew names are case-insensitive; crew lookup also accepts IDs and registered Herdr agent names.

## Read the command notation

Commands below begin with `captain`. Brackets mark optional arguments, `...` marks a repeatable list, and alternatives are separated by a pipe. Replace placeholder IDs with values from the session, assignment, or delivery.

```sh
captain --help
captain crew --help
captain --session <session-id> status
```

Global flags precede the subcommand. Captain-only operations remain unavailable to crew even when run from a shell. See the linked guides for lifecycle and authorization requirements.

## Reference

### Session and setup

| Command or option | Purpose |
| --- | --- |
| `captain [--agent claude\|codex\|pi\|grok] [--prompt TEXT] [--session ID] [--no-dashboard] [--no-plugins]` | Start a terminal captain |
| `--worktree NAME` | Herdr TUI only. Create a new branch and checkout and start a captain in its own Herdr workspace |
| `--base REF` | Local base for `--worktree`; defaults to local `main` |
| `--worktree-path PATH` | New folder for `--worktree`, outside the main checkout |
| `--session ID` | Select session state for a launch or command |
| `--rename NAME [--if-unnamed]` | Name the selected session, optionally only if unnamed |
| `--resume [NAME_OR_ID]` | Pick or list project sessions, or resume one in its saved checkout; no subcommand |
| `--version` | Print installed version |
| `session` | Print current session ID |
| `recover` | Read the stored JSON digest, including checkpoint, checkout and removal status, without polling or acknowledging |
| `checkpoint --state TEXT --next TEXT [--open TEXT] [--keep TEXT]` | Captain only. Replace this session's private [working-state checkpoint](captain.md#working-state-checkpoints) |
| `launch-plan --agent pi [--model MODEL] [--effort LEVEL] [--session ID]` | Print a pane-free pi RPC launch plan; new sessions need a model choice. For managed captain checkouts, use `--resume` instead. Failures are [JSON errors](#launch-plan-errors) |
| `init [--global]` | Create a project or home settings template without overwriting |
| `update` | Upgrade the uv tool; refuses while protocol owners run |

Omitted terminal agent/model choices use `[captain]` settings. An empty agent setting prompts; an empty model keeps the native default. `--no-plugins` disables launch plugin context and crew denials; `--no-dashboard` skips an enabled dashboard.

`--worktree` starts a new session from an interactive shell. It cannot be combined
with a subcommand, `--session`, `--resume`, or `--rename`. See the
[captain worktree guide](captain.md#start-a-captain-in-a-new-worktree).

From a [local Herdr app terminal](captain.md#start-in-the-herdr-desktop-app),
use the `--resume` picker, `--resume NAME_OR_ID`, or `--session ID`. A session
saved in Herdr TUI or another app space can move to the current terminal if no
crew are live. The app refuses managed captain checkouts. `--worktree`, `panel`
and `relayout` are Herdr TUI only.

### Launch plan errors

On failure `launch-plan` prints `{"version": 1, "error": {"code": CODE, "message": TEXT}}` and exits 1.

| `error.code` | Cause |
| --- | --- |
| `invalid-arguments` | A flag or flag combination the parser rejects |
| `missing-choice` | No `--agent`, or a new session with no `--model` |
| `unsupported-transport` | An agent other than `pi` |
| `invalid-session` | `--session` names no readable session |
| `managed-checkout` | The project or session is a managed captain checkout |
| `session-provider-mismatch` | The session's captain is not pi |
| `resume-unavailable` | The session's `pi-session.json` is unreadable, or records no existing absolute session file |
| `launch-failed` | Any other launch error |

### Deterministic work

| Command | Purpose |
| --- | --- |
| `do commit --message TEXT [PATH ...]` | Stage named paths and commit the verified index, or commit the existing index |
| `do push` | Push current branch, setting upstream when needed |
| `do branch NAME` | Create and switch to a new branch |
| `do switch NAME` | Switch to an existing branch |
| `do fetch` | Fetch remote refs |
| `do pull` | Fast-forward only |
| `do run TARGET` | Run a literal target declared in the root Makefile |
| `inspect files [PATH]` | Enumerate files |
| `inspect read PATH` | Read one regular UTF-8 file |
| `inspect search TEXT [PATH]` | Literal case-sensitive search |
| `inspect state session\|project\|repo [PATH]` | Read stored state; crew are restricted to repo scope |
| `inspect git status\|log\|current-branch\|root\|diff\|branches\|ls-files\|grep [--staged] [--text TEXT]` | Fixed, hardened Git queries |

`--staged` selects index diff; `--text` supplies the literal grep pattern. File inspection accepts absolute external paths but does not let crew inspect captain state. Git writes require the user's authorization for the stated scope; declaring a Makefile target grants no permission by itself.

`inspect files` and `inspect search` skip symlinks and any entry named `.git`, `.venv`, `venv`, `build`, `dist`, `__pycache__`, `.ruff_cache`, `.mypy_cache`, `.pytest_cache`, `.tox`, `target`, `.next` or `node_modules`, at every depth below the PATH you give. An empty result can come from a skipped folder. Name one of these folders as PATH to walk it. `inspect read` takes an explicit path and is not affected. `inspect git ls-files` and `inspect git grep` read tracked files and skip no folders.

### Quiet turns

| Command or option | Purpose |
| --- | --- |
| `quiet --task TEXT` | Run one complete headless model task |
| `--diff worktree\|staged` | Append a bounded diff |
| `--write PATH` | Repeatable allowed edit file; read-only if absent |
| `--read DIR` | Repeatable extra read directory; incompatible with writes |
| `--model MODEL` | Tier, model, or alias; otherwise crew model setting |
| `--timeout SECONDS` | Default `900` seconds |

Quiet has no assignment or wait delivery. Delegated read-only work defaults to background crew, not synchronous quiet, unless the user requests otherwise.

### Recruitment

| Command or option | Purpose |
| --- | --- |
| `crew [NAME] --task TEXT` | Recruit a named or automatically named crew |
| `--label TEXT` | Set the [side panel task label](crew.md#reference) on `crew` or `assign` |
| `--agent claude\|codex\|pi\|grok` | Override crew provider |
| `--model MODEL` | Tier, model ID, or alias; default crew tier `cheap` |
| `--profile NAME` | Add a [skill profile](profiles.md) to the worker's instructions; also on `quiet` |
| `--checkout auto\|shared\|worktree` | Choose checkout mode; isolation ships disabled |
| `--owns PATH` | Repeatable ownership declaration |
| `--allow ACTION` | Repeatable work grant; `edit` needs at least one `--owns` path, or one inherited by `--handoff` |
| `--handoff ASSIGNMENT_ID` | Carry a completed assignment forward |
| `--verify TARGET` | Gate-checked Makefile completion receipt; requires test permission |
| `--background` | One read-only turn without a pane; Codex or pi. Refuses `--placement`, `--direction`, `--split-pane`, `--owns`, `--handoff`, `--verify` and any `--allow` beyond `read` and `search` |
| `--placement pane\|tab\|auto`, `--p pane\|tab\|auto` | Override automatic placement |
| `--direction vertical\|horizontal\|auto` | Split direction; Herdr TUI only |
| `--split-pane ID_OR_AUTO` | Select the split target; Herdr TUI only |
| `profile list` | List built-in and personal [skill profiles](profiles.md) with their `use_when` text |
| `profile show NAME` | Print the exact section a worker receives; fails for an unknown or invalid profile |

In the Herdr desktop app, a concrete `--direction` or `--split-pane` fails. With the
[desktop side panel](captain.md#desktop-side-panel) on, each foreground crew is a
pane-less terminal that opens inline in the panel. Otherwise it opens in an unfocused
tab. See [placement](placement.md#herdr-desktop-app).

### Crew controls and results

| Command | Purpose |
| --- | --- |
| `status [--all]` | Show evidence-based crew state; include dismissed crew with `--all` |
| `focus NAME` | Focus a foreground crew's tab, or [request a side panel view](crew.md#focusing-crew); an app crew without a pane opens inline in the desktop panel |
| `interrupt NAME [--reason TEXT]` | Stop a foreground turn or cancel a background run |
| `model NAME MODEL` | Switch a running foreground crew's model with confirmation |
| `models [--agent claude\|codex\|pi\|grok]` | List model IDs, aliases, and tier resolutions |
| `dismiss NAME [--confirm-unlanded] [--force]` | Retire crew subject to shutdown and result safety |
| `relayout` | Herdr TUI only. Repack auto-placed crew; the app fails with `relayout is not available for this terminal host.` |
| `result collect WORKTREE_ID` | Collect an isolated result |
| `result show RESULT_ID` | Review an isolated result |
| `result apply RESULT_ID` | Apply owned-path results unstaged |
| `result discard RESULT_ID --reason TEXT` | Discard a result with an explicit reason |
| `worktree list` | Read-only JSON: `captain` lists readable project registrations; `unreadable` lists skipped records as `{path, reason}`; `crew` lists checkouts for the selected session or is empty without one |
| `worktree cleanup WORKTREE_ID` | Clean up a retained isolated crew checkout subject to safety checks |
| `worktree remove NAME [--confirm-ignored]` | Remove a registered captain checkout by branch or ID, or queue self-removal at exit; keep the branch |

Removal can also handle a registered checkout whose launch never entered its
session. It still refuses unsafe Git configuration and a `HEAD` not reachable
from a local branch or tag. `--confirm-ignored` authorizes deletion of ignored
files only. See [removal safeguards](captain.md#remove-a-captain-checkout).

`--confirm-unlanded` records the user's acceptance of Git-reported unlanded work. `--force` is for explicitly authorized dismissal without a report: it skips report, acknowledgement, and unlanded checks, not managed shutdown or isolated-result safety.

For app crew that cannot reattach, [`status`](crew.md#checking-crew-status) names
why. [`dismiss`](crew.md#dismissing) completes cleanup only when the reachable
Core reports the terminal gone.

### Assignments and mail

| Command | Purpose |
| --- | --- |
| `wait NAME [--json] [--ack DELIVERY_ID] [--timeout SECONDS]` | Read or acknowledge a crew notification; without `--all`, a name is required |
| `wait --all [--json] [--timeout SECONDS]` | Read fleet deliveries without acknowledging |
| `tell NAME MESSAGE --assignment ID` | Append a follow-up |
| `inbox NAME` | Re-read queued mail and write receipts |
| `assign NAME --task TEXT --handoff ID [--label TEXT] [--owns PATH] [--allow ACTION] [--verify TARGET]` | Start a replacement assignment after acknowledged completion |
| `ask NAME QUESTION [--assignment ID] [--incarnation ID]` | Record one pending question |
| `answer NAME QUESTION_ID MESSAGE --assignment ID [--incarnation ID]` | Answer a pending question |
| `done NAME --report TEXT [--assignment ID] [--incarnation ID]` | Record explicit completion |
| `check NAME ACTION [PATH ...] [--assignment ID] [--incarnation ID]` | Validate permission without executing work |
| `grant NAME --command TEXT --assignment ID` | Captain-only one-shot exact-command grant |

Actions are `read`, `search`, `edit`, `test`, `build`, `format`, `commit`, `version`, and `delete`. Crew can use launch-bound IDs for `ask`, `done`, and `check`; replacements require their new assignment ID. `wait` defaults to `[crew] wait_timeout`, shipped as `86400` seconds. Zero polls once. A timeout is not completion; notifications repeat until acknowledged.

### Side panel and dashboard

| Command or option | Purpose |
| --- | --- |
| `panel` | Herdr TUI only. Open the [Herdr TUI side panel](captain.md#tui-side-panel) in this pane |
| `panel return PANE` | Herdr TUI only. Return an active TUI panel view to its list; used by the [Herdr binding](captain.md#set-up-the-return-binding) |
| `panel-data snapshot` | Read versioned JSON: session title, crew/background groups, assignments, status, usage totals and changed files |
| `panel-data changes` | Read checkout changed files and Git counts; session optional |
| `panel-data note` | Consume one generated tip or return a bundled-note fallback; may start a detached model refill |
| `panel-data captain` | Verify and return the session's existing live captain app terminal without focusing |
| `panel-data report --crew NAME --incarnation ID` | Read a background crew's bounded report without receipts |
| `panel-data diff --path PATH --width CELLS` | Read pre-laid-out diff rows with line-number, syntax and changed-word spans; width is 20..500 |
| `panel-data terminal --crew NAME --incarnation ID` | Verify and return an existing live app terminal identity without focusing or attaching |
| `dashboard [--interval SECONDS] [--once] [--refresh-prices]` | Print or refresh the usage table |
| `--interval SECONDS` | Override `[dashboard] interval`, shipped as `2.0` |
| `--once` | Print one frame and exit |
| `--refresh-prices` | Explicitly refresh the price cache in the background |

The [desktop side panel](captain.md#desktop-side-panel) uses `panel-data` for
JSON reads and explicit note requests. Run `captain --session ID panel-data ...`
with the project as the working directory. Unlike snapshots, `note` consumes the
project's tip pool and may spend model tokens on a refill. Only a Next tip click
requests it in the panel. Disable refills with `[panel] generated_notes = false`;
see [generated notes](dashboard.md#generated-empty-state-notes).
Passive reads may maintain a bounded, disposable accounting and
file-count cache under the state root's `read-cache/`, never in the checkout. Cache
failures fall back to ordinary reads; no assignments, receipts or source files change.
A selected session is required except for `changes` and `diff`: without
`--session`, those read the checkout enclosing cwd and return `session_id: null`.
A linked worktree reads its own changes, not the primary checkout's. No request
discovers sessions or starts Herdr. Snapshot `title` is null for an unnamed session.
`captain` rechecks the saved launch and live app terminal before returning a target.
Each response has `schema_version: 1`, `kind`, `generated_at`, `session_id`,
`project_path`, `checkout_path` (the checkout the request read), `ok`, `data`, and `error`. Unknown measurements remain `null`;
`cost_unknown` and `tokens_unknown` flag incomplete totals. App crew status uses
saved app terminal bindings, not the TUI agent list. Reports and terminals require
the exact crew incarnation from the snapshot; a stale selection is refused.
Diff paths must be in the current changed-file list. Operational failures return
`ok: false` with an error code/message and a nonzero exit status; parser errors
use the normal CLI stderr format. Consumers must reject unsupported schema
versions and visibly mark retained data stale after a failed refresh.

### Plugins

| Command | Purpose |
| --- | --- |
| `plugin add NAME EXECUTABLE [--required]` | Register in home settings and sync; required plugins block launch on version mismatch |
| `plugin remove NAME` | Unregister and drop cached context |
| `plugin list [NAME]` | Show registrations and negotiation state |
| `plugin sync [NAME]` | Refresh one or all plugin mirrors |
| `plugin status [NAME]` | Print freshness, expiry, and failure state |

### Memory

| Command | Purpose |
| --- | --- |
| `memory add SUBJECT RELATION TARGET [--scope session\|project\|repo\|user] [--because TEXT] [--supersede]` | Save a fact; default scope is session |
| `memory forget SUBJECT RELATION --scope user` | Remove a cross-project preference |
| `memory init [--from PATH] [--apply]` | Preview or seed repo memory from AGENTS.md, then CLAUDE.md as fallback |
| `memory query QUESTION` | Case-insensitive literal search across accessible scopes |
| `memory show [--scope session\|project\|repo\|user] [--json] [--all]` | Show facts; `--all` removes the recent-25 display limit |
| `memory path [--scope session\|project\|repo\|user]` | Print scope directory; default session |
| `memory prune [--older-than DAYS]` | Prune eligible inactive sessions; default seven days |

Repo writes require `--because` and a relation from `convention`, `decided`, or `method`. `--supersede` replaces an existing repo fact or user preference. Crew may run only `memory show`, pinned to repo scope, and `memory add` at session scope. They cannot run any other memory command, including `query`, `path`, `init`, `prune` and `forget`.

## See also

- [The captain](captain.md)
- [Crew](crew.md)
- [Assignments and mail](assignments.md)
- [When to recruit](when-to-recruit.md)
- [Memory](memory.md)
