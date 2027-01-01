---
title: Crew
description: Recruit, supervise, and retire foreground or background crew with explicit assignments and checkout choices.
section: Concepts
order: 5
---
A crew works one assignment in the captain's checkout or an isolated worktree. This guide is for captains recruiting and supervising foreground or read-only background workers.

## Recruiting crew

In the Herdr desktop app, where a foreground crew appears depends on the
[desktop side panel](captain.md#desktop-side-panel). With the panel on, each crew
is a pane-less terminal that opens inline in the panel. With it off, each crew
opens in an unfocused tab in the captain's local space, and with automatic split
direction and target the app treats
[`--placement pane`](placement.md#herdr-desktop-app) as a tab request. The app
rejects concrete split requests and ignores TUI layouts. `captain focus NAME`
selects the crew tab, or opens a pane-less crew inline in the panel.
These are native terminal crew, not the read-only `--background` mode. Mail,
permissions, completion and managed dismissal still use Captain's protocols.

In the **Agents** sidebar's priority view, each session has one card.
**Needs you** means the captain is blocked, or a crew failed, was lost, or has
a pending question or grant request, even while the captain is working.
Otherwise a working captain or crew puts the session in **Working**. A
finished captain with no crew needing you or working shows **Done**, which
Herdr lists apart from **Idle**.
Click the amber **!** line to open the named crew. A **+2**, for example,
means two more crew need attention. The **Captain** tab lists the full crew.

Ask the captain to spin up a crew in plain language; its startup instructions
carry a recruiting ruleset. When you state no preference it recruits with no
questions. The command resolves omitted flags, using:

- **agent**: `[crew] agent` (empty as shipped, so it follows the captain's CLI)
- **placement**: `[crew] placement` (`auto` as shipped, so it uses the next slot),
  opening a new tab when the existing shapes are full
- **model**: `[crew] model` (`cheap` as shipped), stepped up for harder work

In Herdr TUI, explicit flags win and split flags imply pane placement. The command
prints the source of agent, model and placement. The TUI placement default reports
`defaults.toml`; the app reports `Herdr app panel` with the panel on and
`Herdr app tabs` otherwise.
Only an empty crew agent with no captain metadata needs a picker or explicit
`--agent` in a non-TTY.

Every choice you do state is used as given; the captain asks at most one
question, and only when you hand a choice back to it ("ask me where to put
it") or name one too vaguely to map to a flag. Only the captain recruits;
crew forward any delegation request back to the captain instead of spawning
their own.

You can also run the command directly from a shell attached to the captain's
session:

```sh
captain crew --task "Review the current changes"
captain crew Gibbs --task "Review the current changes"
```

Every crew gets a one-word Pirates of the Caribbean name from a fixed pool of
36, beginning Jack, Will, Elizabeth, and Gibbs, skipping names already in use. A dismissed crew's
name returns to the pool automatically; the next recruit, automatic or named,
gets it back with a fresh assignment. `crew NAME --handoff <old-assignment-id>`
is only needed to carry the old assignment forward instead of starting fresh.
Once every name is taken, numbering starts at Jack-1. Barbossa is
reserved for the captain. The same name is used everywhere: the crew ID, the
pane/tab label, and the name in memory, `wait`, `focus`, `model`, and `dismiss`.

New crew panes/tabs open in the same workspace and project without stealing
focus, and the task is submitted once the native agent is ready. A task that
never starts, or an agent waiting for approval, preserves the pane for
inspection. Mail is durable before delivery. Pane transport uses a doorbell;
protocol transport delivers through its managed owner rather than typing the body.
The startup launcher deletes itself before starting the native CLI and removes
its path from that process's environment. Crew may inspect project files and Git,
read repo state, add session memory, and use `ask`, `done`, and `check` for their
own assignment. `memory show` is forced to repo scope. Crew cannot inspect other
session/project state or recruit, answer, reassign, or dismiss crew.

For app crew using pane transport, Core must report the requested provider
before Captain treats the agent as ready. If startup needs attention, see
[app startup recovery](troubleshooting.md#herdr-desktop-app).

A direct command without `--background` opens a terminal. The read-only
background default is a captain instruction, not automatic CLI conversion.

## Checkout and results

Crew share the captain working tree by default, including dirty, staged, and
untracked files. Give writers disjoint paths and serialize same-file work.
By default the captain splits writable work into as many parallel writers as it cleanly divides into, one per cluster of files that change together, and runs cross-cutting changes after they report.
Overlapping active ownership in a shared checkout fails with `[owned-path-conflict]`.

Isolation ships disabled. With `[crew] isolation_enabled = true`, `--checkout auto`
puts writable recruits with no owned paths or overlapping ownership in detached
worktrees, sharing otherwise. `--checkout shared` and `--checkout worktree` force
the choice; explicit worktree use fails while isolation is disabled. External
owned paths cannot use worktree isolation.

Per-crew isolation is not available when the captain's session is bound to a
linked worktree. If a checkout choice would isolate a recruit, it is refused;
use `--checkout shared` and give writers disjoint paths in the captain's checkout.

```sh
captain result show <result-id>
captain result apply <result-id>
captain result discard <result-id> --reason "superseded"
captain worktree list
```

Results contain owned paths only. Review before applying them to the captain
checkout, unstaged. Discarding results requires user authorization. `worktree list`
returns separate `captain` (project-wide) and `crew` (selected-session) arrays;
`worktree cleanup` acts only on isolated crew checkouts.

## Skill profiles

`--profile NAME` adds a curated rule set to the worker's instructions. It works
with foreground and `--background` crew and changes nothing else: agent, model,
checkout, placement, ownership and grants come from the usual flags and settings.
The captain picks a profile from its `use_when` text and uses one you name. The
crew record keeps the profile name, revision and rendered text. See
[Skill profiles](profiles.md).

## Foreground transport

`[crew] transport = "protocol"` is the shipped default for Codex and pi. Codex
uses a managed app-server and native remote TUI; pi uses its native TUI with a
private extension bridge. These owners handle mail, approvals, interruption,
and model changes without relying on terminal scraping for protocol delivery.
`transport = "pane"` selects pane-driven delivery. Claude and Grok retain pane
transport; background runs are separate from this choice. In the Herdr desktop
app only pi uses protocol transport, and Codex crew use pane transport.

## Native-history cleanup

Before targeted native-history deletion, cleanup verifies authoritative writer shutdown and freezes
usage. The ownership manifest is crew-only and incarnation-scoped: only locally recorded
session IDs/transcripts are candidates, never the captain's or unrelated histories.
Missing manifests, unproved/resumed/ambiguous identity, unknown writers, missing
provider executables and failed deletion remain `pending` or `partial`. Missing
ownership manifests remain `unsupported`. No broad deletion is attempted; retained
non-complete history journals block pruning.

Claude cleanup removes recorded UUID transcripts, their subagent/tool-result directories,
UUID directories under `file-history`, `session-env` and `tasks`, and matching debug/todo
files. A recorded `/clear` start owns its new UUID; resuming someone else's session does
not. Missed hooks can recover transcript paths for UUIDs Captain already recorded.
Shared `history.jsonl` prompt recall is **retained**, not rewritten or blanked: the
native CLI exposes no verified session-scoped locking contract that protects against
concurrent rewrites. After the session files are removed the manifest is `complete`,
with this residue explicitly listed; those shared lines do not block pruning.

pi removes recorded UUID transcripts from its private session directory; unknown files
stay pending rather than being swept up. Grok uses `sessions delete UUID` in the saved
launch context, and Codex uses `delete UUID --force`. Successful native deletion settles
the recorded local IDs, not arbitrary unrecorded or cloud sessions. Grok deletion runs
once shutdown is verified, even when the native CLI exited nonzero. Background Codex
`--ephemeral` and pi `--no-session` are verified against the actual launch arguments
before recording `native-no-history`.

Codex cleanup can recover missed hooks from a saved fresh `thread/start` reply, or
from a rollout's initial crew developer instructions matched to its launch and an
incarnation-bound notification. New pane launches also carry a unique incarnation
marker in those instructions, so missing hooks alone need not strand history.
Notification IDs alone are never deletion targets: they can identify auxiliary
threads rather than the crew's conversation. Resumes, forks and conflicting matches
remain unowned.

Guardian reviews are deleted only when their native metadata explicitly identifies
an owned crew thread as their parent. That parent proof is saved before deletion;
verified children are deleted before their parent, with each success journaled for
retries. Both active and archived rollouts are inspected with bounded, no-follow
reads; compressed `.jsonl.zst` evidence requires the local `zstd` executable.
Unreadable or malformed rollouts are skipped and cannot supply deletion evidence;
valid unrelated entries do not become candidates.

Missing `zstd`, incomplete scans, timeouts or unavailable event/protocol evidence
only limit recovery and coverage, not deletion of an already observed, unambiguous
crew root. Malformed crew event lines are skipped; oversized journals skip recovery.
Once the root is deleted, its manifest is `complete`; separate `guardian_coverage`
records `done` or `incomplete` with a reason and never blocks pruning. A retry can
finish coverage without deleting the root twice. Failed rechecks never downgrade a
completed manifest. Recovery of an unobserved root still requires complete evidence.
A recorded guardian absent from a complete inventory counts as gone.

Scans and native deletes release the shared hook history lock. Cleanups of the same
incarnation serialize separately, revalidate evidence and journal proof before each
delete. Guardian deletes have a total 30-second budget per call; remaining coverage
is retried later. A lost owner can authorize native cleanup only when its recorded
managed process group is absent and no process carries the incarnation. A failed
process check or missing group evidence is not enough. A free owner lock plus both
owner and launch-state files predating the current machine boot can also prove death,
provided a fresh process sweep finds no incarnation carrier. Boot timestamps alone are
insufficient because clock adjustments can move them. Missing native exit reports can recover using these same checks. None of this authorizes
worktree removal or overrides a replaced root.

Repeat `captain dismiss NAME` for an already dismissed crew to retry its retained
incarnations without closing terminals again. Each launch's detached pruning worker
retries history immediately, including recent/current sessions, before applying the
seven-day age threshold to session-directory removal. After the first attempt, unchanged
failures (including incomplete guardian coverage) are retried at most once a day;
changed manifests or lifetime evidence and explicit dismissal bypass that delay.
Cleanup bookkeeping does not restart the retention clock. Stale roster entries are eligible
only after positive writer-death proof; live or unproven writers and pending launches
are untouched. Cleanup never delays captain startup. Older successful Codex cleanup
journals are checked for guardian coverage and retried while it is incomplete.
Captain sessions and their
guardians are never candidates.

## Background crew

`crew --background` recruits a crew with no pane for one read-only headless turn.
Generated captain instructions make it the default for all delegated read-only work
(research, exploration, review, code questions), even one bounded turn. Synchronous `quiet`
or a visible read-only crew only on explicit user request; `quiet --write` stays for one
bounded edit and writable work stays foreground. An unsupported requested provider is
asked about, never switched. No runtime auto-conversion: explicit `quiet` is unchanged.
It has the same name, incarnation, assignment, read/search grants and acknowledged
deliveries as any crew; only execution differs. Agent and model resolve as above,
with placement skipped; Herdr is never called to launch it. It shares the captain checkout;
the provider-specific read-only gate remains authoritative. There is no PTY, persistent
daemon, worker pool, or automatic staging/commit.

Lifecycle:

1. Recruitment refuses placement flags, `--owns`, `--handoff`, `--verify`, write grants, a
   non-finite `[crew] background_timeout`, and the `claude` and `grok` agents (a
   headless claude turn still runs the user's hooks and settings allow rules; grok
   documents no flag to drop its MCP servers and plugins) before reserving
   anything, and refuses a legacy temp-root session. codex and pi are supported.
2. The roster entry (`status: starting`) is written before the assignment is
   reserved, and the run record and intent before any process starts, so a
   recruiter killed at any step leaves a crew that `status` shows (`state:failed`
   when nothing ran), the next `wait` reconciles, and `dismiss` retires; its name
   stays taken until then. From before the assignment is reserved until the owner
   claims or the recruiter withdraws, the recruiter holds a lock that tells
   `status` and `wait` it is still deciding. A detached owner then starts. Claim and
   withdrawal are each one rename of the same intent file, so exactly one wins,
   atomically and with no lock a stopped process could hold: recruitment returns
   once the owner claims, or after 10 seconds withdraws the intent (`abandoned`),
   closes the assignment as `[background-start]` (waiting at most 2 seconds for the
   protocol lock, else leaving that to the next `wait`) and frees the name. An owner
   that resumes later finds the intent gone and runs nothing; a claim made more than
   20 seconds after the intent, or for an assignment already closed, withdraws too.
   That clock only expires stale intent; whether a recruiter or owner is alive is
   always decided by its lock, never by time or a PID.
3. The owner runs the provider's read-only headless argv (quiet's gate plus pi's
   isolation flags in the README) under a guard process that leads its own process
   group, with stdout capped at 8 MiB and stderr at 64 KiB, until the CLI exits,
   `[crew] background_timeout` passes, the output cap is hit, or a cancel is
   requested. The guard starts watching the owner before it starts the CLI, keeps
   running through TERM, and after the CLI exits reports its status and waits to be
   killed, so it is the group's last member until the owner's KILL. However the run
   ends, the owner sends the group TERM, then KILL after up to 5 seconds of grace
   (none after a clean exit), and only then reaps the guard; a descendant that
   ignored TERM or still held the output pipes is gone. Only a process that left
   the group (`setsid`, daemonizing, its own process group) can outlive the run; the
   owner waits 5 seconds more for output such a process holds and moves on.
4. A complete result document becomes `done` with the report (at most 4000
   characters in the delivery; the whole report is kept beside the run record).
   Anything else closes the assignment with an `error` delivery:
   `[background-failed]`, `[background-timeout]`, `[background-output-limit]`,
   `[background-cancelled]`, `[background-lifetime]` (an unmanaged legacy launch is
   retained), `[background-output]` (the output readers failed or stayed active) or
   `[background-shutdown]` (shutdown could not be verified). `status` shows those as
   `state:failed`, never done.
5. A free lock with no recorded outcome means the owner was lost. The guard holds a
   pipe only the owner writes to, so the owner's death, however and whenever it
   happens (before the CLI starts, after it exits, or between TERM and KILL), closes
   it and the guard kills the whole group. `status` then shows `state:failed` with
   `[background-lost]`, and the next `wait` records and delivers that. Nothing is
   restarted.

`interrupt NAME` writes a cancel request and waits up to 10 seconds for the owner to
confirm it, reporting `cancelled` only when the cancel took effect and otherwise the
outcome that won. Only the owner signals the native CLI's group, before reaping its
leader, so a recycled id cannot be hit. With no owner running, nothing is signalled.
`wait NAME`, `wait --all` and `interrupt NAME` with an explicit `--session` resolve
no Herdr pane when every crew they reach is a background crew; involving a visual
crew they still need Herdr and fail clearly without it. `tell`, `answer`,
`assign --handoff`, `focus` and `model` are refused as `[background-unsupported]`.
`dismiss` needs the outcome acknowledged, like any crew, and closes no pane.

A pi captain owns one watch per unresolved assignment, for pane and background
crew alike. It reconciles on startup/reload, after tool results (including recruit
and answer), and every 5 seconds for changes outside pi. Expiry renews silently;
acknowledged completion or dismissal removes coverage. A replacement assignment
cancels its predecessor's watch; late results cannot deliver or acknowledge it.
No model arming or rearming step is needed.

`captain_wait` with `cancel:true` pauses that assignment until manual rearm or
session restart. A watcher failure similarly pauses coverage, emits one degraded
supervision message, and leaves a persistent UI status until retry or retirement.
Discovery failures also report once instead of silently hiding missing coverage.
Delivery still uses the session journal and acknowledges only after pi history
proves ingestion; uncertain deliveries are never automatically resent.

Other captain providers still require native background `wait`: Claude hooks run
only at native lifecycle boundaries, Codex notify is an outbound event hook, and
Grok has no installed delivery bridge. None currently owns a continuous automatic
watch or can restore one on reload. Their native crew hooks and retained protocol
notices continue to feed `wait`; automatic captain-side coverage remains pi-only.

## Assignments and questions

New recruits receive separate crew-incarnation, assignment, and message IDs.
`crew --owns PATH --allow ACTION` records ownership and grants; repeat either
flag as needed. `read` and `search` are always granted. Other actions are `edit`,
`test`, `build`, `format`, `commit`, `version`, and `delete`. Overlapping active
ownership in the same checkout is refused. `--allow edit` needs at least one owned
path, from `--owns` or inherited through `--handoff`; without one the command fails
with `[missing-owned-paths]`. With an owned path, `check edit` also permits claiming
unowned, unprotected checkout paths through the native edit tool; other mutation
actions require owned paths.
An owned path may be absolute, outside the checkout: it is recorded resolved, runs
shared (never in a worktree), is passed to Codex as `--add-dir` and to Claude as an
additional directory, and is left out of Git's unlanded check. `.git` anywhere, `/`,
home, a project ancestor, captain state, `~/.captain` and native CLI config homes are
refused.
These checks do not intercept all native tools. Claude, supported Codex and pi crew
run through assignment-scoped hook decisions; grok has no hook, so its auto mode is
the only gate. Grants are a guard-rail, not a security boundary.

Here `check`, `ask`, and `done` run in Jack's new crew environment; `answer`
and `assign` run as captain:

```sh
captain check Jack edit src/example.py
captain ask Jack "Which behavior is intended?"
captain answer Jack <question-id> "Keep existing behavior" --assignment <assignment-id>
captain done Jack --report "Changed example.py; focused checks pass"
captain assign Jack --task "Next task" --handoff <old-assignment-id> \
  --owns docs/example.md --allow edit
```

New launches export `CAPTAIN_ASSIGNMENT`, letting crew omit `--assignment` on
`ask`, `done`, and `check`. The crew name, incarnation, and active assignment
must match; missing or stale context fails. Captain calls still require explicit
IDs, and replacement assignments require their new explicit `--assignment ID`.
Crew commands also validate `--incarnation`, defaulting to the launcher's
`CAPTAIN_INCARNATION`. Only one question may be pending. `--verify TARGET` needs
`--allow test`; `done` runs it only when the crew gate allows that target (today
`make test`), else the receipt says NOT RUN. `done` requires a report
and an answered question; it receipts landed mail and serves any undelivered body.
Reassignment requires `done`, acknowledgement of prior notifications, and the
exact handoff ID. Stale assignment, incarnation, and question IDs are refused.

`assign`, `tell`, and `answer` reach a crew as mail.
Each writes the message to a durable file. Protocol transport relays it through
its managed owner. With pane transport, Claude hooks deliver and receipt the body.
For other pane-transport providers, the first ring carries the body plus a
line to run `captain inbox NAME`; once that body lands, it counts as delivered even
without an inbox read. Dismissal therefore keeps the report check.
A later ring is the inbox line alone. `captain inbox NAME` remains a manual re-read
and writes the receipt. If `done` follows a landed body, it writes that receipt and
continues; otherwise it returns the undelivered body and refuses the report. Claude's
`Stop` hook also blocks while mail is unread, or while the active assignment is
unfinished with no question pending; a crew waiting on an answer to `ask` may still
stop. Supported Codex crew (0.164.0+, once the user trusts the launch hooks in
Codex's review prompt) block the same way; untrusted or older Codex falls back to
`notify`. Pi checks the same decision before settling and requests one continuation
when blocked. The second check lets the turn settle, so acting on delivered mail and
finishing with `done` remain instructions for it. See
[assignments and mail](assignments.md) for delivery and acknowledgement.

## Waiting for crew to finish

```sh
captain wait Jack
captain wait Jack --timeout 300
captain wait Jack --json
captain wait Jack --json --ack <delivery-id> --timeout 0
captain wait --all --json --timeout 0
```

For protocol crew, `wait` returns a notification with `status`, `delivery_id`,
`crew`, `assignment_id`, and the full, untruncated summary. `--json`
selects JSON output. Statuses distinguish `asked`, `awaiting_approval`,
`needs_attention`, `done`, `held`, `bounced`, `timeout`, and `error`; `idle` is only
the reply to acknowledging the final `done`. Native idle is activity evidence only;
assignment completion requires explicit `done`.
Crew normally run without permission prompts; older or untrusted pane-mode Codex
can fall back to native prompts. Do not approve them by keystroke. Claude crew launch with `--permission-mode auto`; the PreToolUse hook
passes the tool, command/paths, cwd, and active assignment grants to
`approval.decide`. A writer (edit grant) edits, builds and tests inside the checkout
unasked, and native Edit/Write claim unowned checkout paths under the recruitment
lock; later crew collide just as with `--owns`. Read-only crew get a deny on writes.

Only risky effects are flagged, and a flagged call is denied with a reason, never
prompted: loss of work the assignment did not create (delete or overwrite, `reset
--hard`, `clean -f`, stash, discarding changes), history or shared-ref rewrite (force
push, amend/rebase, branch/tag delete), leaving the machine (push, PR, publish,
deploy, package install), boundary escape (sudo, writes outside the checkout and
temp, protected files, captain state, `captain do`/`grant`), and another crew's
files. The deny is logged as a resolved PermissionDecision, so `wait` reports no
blocked or `awaiting_approval` state. The crew runs `captain ask`; once the user
authorizes, the captain either runs the action with `captain do` or grants that exact
command once:

```sh
captain grant Jack --command 'git push origin feature' --assignment <id>
```

The grant is consumed on first exact match and never inherited by handoff.
PermissionRequest is total for Claude and Codex: allow when granted, otherwise deny.
Recruit-time `--allow` is unchanged. Reads pass wherever they point.

With pane transport, Codex crew above the version floor (`native/models.py`) launch with
`check_for_update_on_startup=false` and no `approvals_reviewer`, and register four
identical hook commands: SessionStart, Stop, PreToolUse and PermissionRequest. The
user trusts them once in the pane (`wait` reports untrusted hooks); captain never
writes Codex's trust store. Below the floor, or with untrusted hooks, Codex falls back
to its native prompts and sandbox flags. pi's managed extension pipes a Claude-shaped
PreToolUse to the same hook command and requires an explicit allow, staying
prompt-free; a silent hook, timeout, non-zero exit or invalid output blocks the call.
An active pi assignment with an explicit `test` grant may run unclassified calls
(including opaque `python3 -c`, Node, scripts, unknown commands and unmapped extension
tools). Without `test`, deferred calls are denied; `edit` alone does not grant this
fallback. This is permission to execute unknown code, not proof that it is read-only.
Known `/bin` and `/usr/bin` reads and path-qualified Python unittest/pytest runs use
the normal read/test policy, as do pi's built-in read, grep, find and ls tools.
Explicit denials still win even with `test`: use the edit tool for `install`, `patch`
and Perl in-place writes. Path-qualified writers receive the same ownership checks
as their plain forms, and `<>` counts as a write redirect. Grok has no hooks: its auto
mode is the only gate, a documented gap.
Owned paths authorize overwrite, since the captain assigned them. Temp is shared
scratch across crew (a known ceiling). Hook and captain commands are written with the
`python3` sibling of the interpreter, since Codex trust hashes the literal command.
Hook, captain protocol and managed owner launches use Python's `-P` safe-path flag
so checkout modules cannot shadow the installed gate or standard library. This
changes the literal Codex hook command: existing users must review and trust the
new command once; Captain never updates trust on their behalf.
See the [native hook contract](https://code.claude.com/docs/en/hooks#pretooluse-decision-control).

Except for timeouts and final acknowledgement replies, `wait` returns a
notification carrying a delivery ID. Native inactivity never proves completion.
Protocol transport uses owner evidence; the following pane checks apply to pane
transport. Each polling tick reads Herdr's agent status by
pane ID, so a crew not yet registered by name still reads. A `blocked` status is one
`needs_attention` delivery with the visible screen and the sampled Herdr status or
read error; it is not reported again until a successful non-blocked read ends that
block, even one read while an earlier delivery awaits its ack, and a failed read never
does. A crew blocked during recruitment keeps its pane and starts with that same
queued delivery; the held ring's startup-screen notice and `wait` then add none. Each
delivered message must start its own turn: Claude mail handed over by
`UserPromptSubmit` or a blocking `Stop`, a native turn event after it landed, or for a
ring-delivered body the crew's own receipt or Herdr `working`. Mail handed over at
`SessionStart` is not a turn, nor is Codex's own title-generation turn. Landed mail with no turn after 60 seconds is the same
`needs_attention` once, whatever the provider and whether or not Herdr calls the
screen blocked. A crew Herdr confirms gone (pane missing, or no agent in it) after it
started on its mail is one `error` delivery tagged `[crew-gone]`; an unreadable status
is never taken as gone. Codex, pi and grok crew, whose CLIs report no approval, also
have their pane checked for a known modal, once when a wait starts and then every 30
seconds, unless Herdr says the agent is gone. Every Herdr read happens before the
session's protocol lock is taken, and is dropped if a handoff replaced the assignment
meanwhile.

A notification repeats with its existing delivery ID until acknowledged.
`wait --all` returns every protocol crew's current delivery in a `deliveries` array
with JSON, or prints each delivery in text. It scans the whole fleet before returning;
quiet, legacy, dismissed and fully acknowledged completed crew add no delivery.
It never acknowledges: use `wait NAME --ack ID` for each received delivery.
Each crew exposes one pending delivery at a time; queued notices follow its ack.
A fleet timeout returns an empty array. Acknowledging may return the next notification; consume that
too. `wait --ack ID` on the final `done` notification returns one `idle` status
instead of the next notification. Waiting again once the assignment is done and
every notification is acknowledged fails: dismiss the crew or hand off. After the
acknowledgement, text `wait` prints "done acknowledged; dismiss or hand off". Timeouts
have no delivery ID and do not imply completion. `--timeout 0` polls once; the
default is 86400 seconds. Neither waiting nor timing out retries a terminal prompt.
Mail is durable before the pane is touched. Queued, held, bounced, and delivered
states are tracked explicitly; uncertain native ingestion is not proof of delivery.

Legacy crew, recorded before crew incarnations, are retired: `wait` and `tell`
refuse them with an error to dismiss and recruit a fresh crew, and `status` shows
them as such. Their session files stay on disk; they are never adopted into the
protocol.

The pi captain's automatic bridge uses background JSON watches. Its optional
`captain_wait` tool retries or pauses coverage (minimum watch length 60 seconds)
and returns immediately. It records delivery receipts and
checks pi session history before acknowledging ingestion; uncertain ingestion
stops the watch without resend or acknowledgement. Idle/working updates do not
trigger a new turn; unresolved assignments renew automatically after expiry.
This is a local bridge, not a guarantee of exactly-once provider execution.

## Sending a follow-up

```sh
captain tell Jack "also update the changelog" --assignment <assignment-id>
```

`tell` prompts an existing crew in place; its pane, model, and running
conversation are kept. A message whose text repeats the last message on the
assignment is refused by that message's ID. `--assignment` is required and the
message is appended without replacing the original task, ownership, or grants.
Use `answer` for a pending question and `assign --handoff` after completion.
Dismissed and legacy crew are refused; recruit new crew instead.

## Checking crew status

```sh
captain status
captain status --all
```

`status` prints a plain-text table of this session's crew: name, provider,
model, pane, status, and the first line of their assigned task, truncated to
about 60 characters. `Crew.current_state()` prints `state:… source:… detail`
from current hook, pane, or assignment evidence. Missing evidence stays `unknown`;
native idle or done alone does not establish assignment completion. Dismissed
crew are omitted unless `--all` is given; `captain status` with no crew prints
`No crew.`

Captain can reattach a moved app crew tab if the saved Core endpoint and
terminal incarnation still match a single local app pane. If reattachment fails,
`status` reports the reason, such as a finished terminal, a changed writer,
ambiguous placement or an unreachable Core endpoint.

## Focusing crew

Tell the captain "focus on Jack", "switch to Will", or "take me to
Elizabeth", or run:

```sh
captain focus Jack
```

Names are case-insensitive; crew IDs and Herdr agent names also work. Focusing
does not send input to the crew or interrupt its work. An unknown or ambiguous
name reports the available choices.

- **Crew on the [side panel server](placement.md#side-panel-crew-server):**
  `focus` selects the panel's tab and asks the panel to open the crew. Click
  the panel if another pane still has keyboard focus. If a view is already
  open, return to the list to let the panel open the requested crew.
- **Other foreground crew:** `focus` switches to the crew's tab if needed and
  focuses its registered agent when available. For a protocol crew it selects
  the tab and prints the viewer pane ID.
- **Pane-less app crew:** `focus` selects the app space and asks the
  [desktop side panel](captain.md#desktop-side-panel) to open the crew inline.
- **Background crew:** `focus` is unavailable. Select the crew in the
  [panel's Background list](captain.md#open-a-crew-terminal-or-report) to read its report.

## Switching a running crew's model

```sh
captain model Jack strong
captain model Will cheap
```

Protocol transport asks the owner to switch models and verifies its result.
Pane transport drives the CLI's `/model` command through Herdr: without the CLI's
own confirmation line naming that model, the command
reports an error without recording a successful switch. Codex keeps the reasoning level it
already had. A confirmed switch updates the session and memory; the pane, the
conversation, and the assignment are untouched. The switch stays inside the
crew's session: named inline, Claude Code's `/model` would also save the model
as the user's default for new sessions, so the retier opens its picker instead
and takes the key that switches this session alone. The picker opens focused on
the model in use, so focus is moved one keypress at a time, and the key is
pressed only on a row the pane has just shown as focused and labelled exactly
the model asked for. A version is part of that label: a request for Opus 5 never
takes an Opus 5.5 row. Focus that stops moving, or never reaches the row,
refuses naming the row it stopped on, having selected nothing.
If Claude Code then asks to confirm the switch, because it re-reads the
conversation, the confirm is answered only when it names the model asked for.
A switch whose confirmation says it was saved as the default is refused, since
that confirm step can persist the default.
If the installed native picker does not offer the requested model, the switch
fails; a tier in Captain's catalog does not guarantee native availability.

## Interrupting a turn

```sh
captain interrupt Jack --reason "wrong file, reassigning"
```

For foreground crew this stops the current turn without discarding the conversation
or assignment. The reason is recorded in session memory. Background interruption
requests cancellation of its single run instead.

## Dismissing

```sh
captain dismiss Jack
```

This closes the crew's pane, retires the name (freeing it for reuse), and
records the dismissal in memory. Protocol crew must first finish with a report
and have all notifications acknowledged; a refusal names whichever of those, or
an unresolved delivery, is actually holding it. Any mail still unread at that
point is bounced with a reason instead of being left queued, and the command
names each bounced message.
Once its report is acknowledged, the captain dismisses it without asking, with no uncommitted-work refusal.
Git verification failures and unreachable reported commits still block dismissal.
A hash that resolves to a commit is checked wherever it appears in the report:
if no Git ref contains that commit, dismissal is blocked. An unresolved hash
blocks dismissal only when `commit`, `committed`, or `SHA` directly precedes it
on the same line (Markdown, punctuation, "as" or "hash" may sit between), never
after "not" or "no" (an article or Markdown may sit between). Other unresolved
content hashes and migration revisions are ignored, as are full UUIDs and
32-character IDs anywhere in the report. If
Git cannot answer for a hash, dismissal is blocked whatever the wording.
The captain asks the user only before dismissing unreported crew.
Dismissal is permanent, so commit only when the user explicitly requested it.
Without an acknowledged report, uncommitted work can require `--confirm-unlanded`.
`--force` skips the report, acknowledgement, and unlanded checks, but not worktree
result safety or managed-writer shutdown.

In the Herdr desktop app, resume the session in its saved space. Captain closes
a protocol crew's viewer tab only after confirming writer shutdown and verifying
that the tab still contains the recorded viewer terminal. For a crew Captain
cannot reattach, `captain dismiss NAME` completes cleanup only when the reachable
Core reports that the terminal is gone. An unreachable Core does not prove absence.

In the Herdr TUI, you can dismiss a crew from a new workspace with
`captain --session ID dismiss Jack`, but only when a well-formed Herdr workspace
list omits the old workspace. No done report or
acknowledgement is required and no pane is closed, since its ID may be recycled;
unlanded work is still refused unless `--confirm-unlanded` is given.

`captain dismiss NAME --force` dismisses a crew with no done report, unacknowledged notifications or unlanded work.
The captain uses it only when the user explicitly says to dismiss without a report.
Unread mail is still bounced, the assignment closes as "Dismissed without a report (--force).", and worktree retirement and result safety are unchanged.
A managed writer is released once its exit receipt confirms shutdown, or once its owner is confirmed dead with its managed process group gone (e.g. after a Herdr restart).
If the owner died before recording its process group, dismissal can also recover
when its owner lock is free, no process carries the incarnation, and its bound
pane is gone on its Herdr endpoint (or that server is confirmed stopped).
An unavailable endpoint or failed process scan is not proof. This recovery does
not waive unlanded-work checks or authorize history or worktree deletion.
Until then the crew stays `cleanup_pending` and `dismiss` can be retried.
A real done report is kept; otherwise the assignment closes as "Dismissed after Herdr workspace disappeared."

## Editing guardrails

Shared-checkout crew can collide directly. Every crew carries this contract:

- Edit only files in your own assignment; give simultaneous writers disjoint
  files and serialize same-file work.
- Re-read a file right before editing it, and keep others' unexpected
  changes in place.
- Stage and commit only your own files/hunks, never `git add -A` or
  repo-wide formatting.
- Never overwrite, rewrite from scratch, or discard existing or uncommitted
  work; edit in place, and ask the user first if an assignment implies
  replacing content.
- Finish or record a handoff before anyone else edits your file.
- Never commit or bump the version unless the user explicitly asks;
  otherwise leave the work in the working tree and report the diff.

Assignment records reject overlapping declared ownership and `check` validates
grants, but nothing locks files or intercepts arbitrary native tools. Keep the
native sandbox enabled; these commands are not broad native allow rules.

## Reference

| Option or setting | Effect or shipped default |
| --- | --- |
| `--task TEXT` | Required assignment |
| `--label TEXT` | Optional 2–4 word [side panel](captain.md#side-panel) label for `crew` or `assign`; does not replace `--task` |
| `--owns PATH`, `--allow ACTION` | Repeatable ownership and grants |
| `--agent`, `--model` | Override provider and tier or model |
| `--profile NAME` | Add a [skill profile](profiles.md) to the worker's instructions |
| `--background` | One read-only headless turn with no pane |
| `--checkout auto\|shared\|worktree` | Checkout choice; default `auto` |
| `--placement`, `--p` | `pane`, `tab`, or `auto` |
| `--split-pane ID_OR_AUTO` | Select the pane to split |
| `--direction vertical\|horizontal\|auto` | Select split direction |
| `--handoff ID` | Carry a completed assignment forward |
| `--verify TARGET` | Completion check; needs test permission |
| `[crew] agent` | Empty, follows the captain |
| `[crew] model` | `cheap` |
| `[crew] placement` | `auto` |
| `[crew] isolation_enabled` | `false` |
| `[crew] transport` | `protocol` for supported foreground providers (pi only in the Herdr desktop app) |
| `[crew] background_timeout` | `1800` seconds |

## See also

- [Assignments and mail](assignments.md)
- [Ownership and guardrails](ownership.md)
- [Placement](placement.md)
- [Models and tiers](models.md)
- [Settings](settings.md)
- [Skill profiles](profiles.md)
