# Protocol crew

Status: Phase 4 integration wired (see Integration as built); the old pane paths stay
until phase 5. Codex interactive crew are protocol-driven by default with a native
remote TUI (`[crew] transport = "protocol"`; `"pane"` falls back). Claude uses the
earlier pane path; its stream adapter and tests remain dormant. Pi uses protocol
mail with its native TUI; grok remains pane-driven. Historical Claude protocol design
below is retained for reference. Captain CLIs and the existing read-only
`--background` contract are unchanged.
No SDK or new dependency.

## Pi native pane integration

The socket owner binds `pi_protocol.Listener` before the pane launches. Pi still
runs under the existing pane `lifetime.run` wrapper: no PTY relay and no second
native writer. A private bridge extension is loaded alongside pi_history; it
connects with a per-incarnation token, then the owner handles the same normalized
commands/events as other adapters. Native completion is not assignment completion.
The owner shares the pane's lifetime reference but never claims its managed job.
Socket EOF is owner-visible exit evidence; retirement stops the owner and then
uses the existing pane retirement path to stop pi and clean native history.
Model changes require an idle pi session and a full provider/model ID.
Short bridge directories remain retained pending authoritative native shutdown;
there is no broad temporary-directory sweep.

## Evidence and limits

The live spikes in `tmp-spike/claude/REPORT.md` (Claude 2.1.332) and
`tmp-spike/codex/REPORT.md` (Codex 0.172.0) establish persistent conversations,
interrupt, model selection, completed-history resume and subscription auth.
Their adjacent drivers and transcripts are development evidence, not production
implementations or publishable fixtures: redact account metadata and local paths.

Claude supports bidirectional stream-json in `claude -p`. The safety spikes
(`tmp-spike/safety-claude/REPORT.md`, `tmp-spike/safety-codex/REPORT.md`) settle
permissions: Claude needs no hidden flag, because the existing PermissionRequest hook
decides prompts in default mode (see Permissions). Hooks still work, including blocking Stop
and PreToolUse. An interrupted foreground tool stops, but background tasks can
survive and generate unsolicited turns. Codex app-server supports stdio RPC;
its approval decline was verified, but successful acceptance, file-change approval,
Captain hook blocking and in-flight crash recovery were not. Do not infer its
minimum version from the existing 0.164.0 hook floor. Gate rollout on these gaps,
not on the apparent success of ordinary conversation.

## Ownership and lifetime

Add execution kind `protocol`, separate from `pane` and `background`. Each crew
incarnation has one detached Python owner holding the native stdin/stdout pipes
and an exclusive owner flock. Reuse `lifetime.ManagedJob` and its lifeline guard:
only the owner signals the native process group, with authoritative shutdown before
history cleanup or checkout disposal. A SIGKILL leaves child processes: in the Claude
spike a Bash tool child finished about 20 s after its native was killed. So the owner
always shuts down the whole managed group, never only the native, before any resume or
cleanup, and treats in-flight tool effects as unknown. Reuse the background launch-intent/claim
pattern, not its single-turn timeout, headless report parser or automatic settlement.
A protocol owner survives assignment completion and serves successive assignments.

Recruitment allocates crew and assignment under existing locks, writes a bounded
launch intent, starts the owner, and opens the provider's native pane. The owner
claims the intent once, connects to the native process, completes the protocol
handshake and publishes readiness. Failed startup reports error, never done.
Bind every command/event to session, crew, incarnation, assignment and owner epoch;
reject stale commands after handoff or resume. Pin checkout, native binary/version,
settings and native conversation identity in the launch record.

Use private state-root files, atomic command publication and a single-writer bounded
journal, with stdlib polling rather than a new socket service. Commands carry unique
IDs and receive durable acknowledgements; do not hold protocol locks while waiting
for subprocess I/O. Drain stdout and stderr concurrently with bounded frames,
queues and diagnostics; malformed protocol, overflow and broken pipes fail closed.
Separate display deltas from durable control evidence so verbose output cannot
silently evict delivery/approval state. Compact only acknowledged control history.

Liveness is the owner lock plus lifetime evidence, not PID, pane presence or a
heartbeat deadline. Closing the attached Codex TUI does not kill its owner. A lost owner triggers
guard shutdown, an error notice and retained recovery state, never assignment done.
Before replacement, prove the old writer stopped; otherwise retain everything and
refuse resume. Resume is explicit, preserving native session/thread identity and
assignment, with a new owner epoch. Claude uses `--resume`; Codex initializes then
`thread/resume`. Do not replay an uncertain in-flight tool or mail automatically:
reconcile recorded native evidence, report unknown outcome and ask the captain.
Completed-history resume is proven; safe in-flight reconciliation is a release test.
No exactly-once claim across the write-to-child/crash window.

Dismiss retains `dismiss_blocker` checks for reports and unserved mail for a live
owner: a report or `--force` is required. A lost or failed owner needs neither a
report nor `--force`, but shutdown must still be verified. Dismiss revokes new
commands, interrupts, shuts down the entire managed group (including background
tasks), drains bounded output, freezes usage, then runs existing native-history and
worktree retirement. Failed shutdown leaves cleanup pending. Only then close the
pane through existing Herdr runtime calls. Pane exit itself is not dismissal.

Captain restart reconnects through durable state, not inherited pipes. A Captain
package update must not turn an old owner into mixed-version code: `captain update`
refuses while any protocol owner is running and names those crew, so the owner and
its hook subprocesses never see replaced code. Version the command/state
schema. New captains can read supported old schemas; incompatible writes fail with
an actionable restart/resume requirement. Never hot reload or auto-restart an active
writer on update.

## Transport and assignment semantics

Keep `protocol.begin`, enqueue/render/receipt, assignment locks, question state,
verification, notices and wait acknowledgement semantics. Stream completion is
native inactivity, never assignment completion. The model still runs `ask`, `done`
and other permitted Captain verbs. The owner is transport, not a second scheduler
or a second authority for assignment state.

| Operation | Claude | Codex |
| --- | --- | --- |
| Ready | stream startup/init and correlated initialize control response; tolerate repeated init per turn | initialize response, initialized notification, thread/start or thread/resume |
| Idle mail | user stream-json frame with stable UUID | turn/start with text input; record returned turn ID |
| Active mail | write to stdin mid-turn; read at the next tool boundary | turn/steer with expectedTurnId |
| Delivery evidence | replayed user message matching UUID, not pipe write; the replayed UUID is the receipt | accepted request plus correlated user-item/turn evidence; RPC acknowledgement alone is not semantic reading, and receipt needs that evidence |
| Native completion | result, including error subtype and unsolicited turns | turn/completed, preserving completed/interrupted/failed status |
| Interrupt | correlated interrupt control; result follows | turn/interrupt bound to current turn ID; handle no-active-turn startup race using execution evidence and bounded retry |
| Model | set_model between turns; acknowledge resolved model | thread/settings/update immediately; wait for RPC acceptance, observe thread/settings/updated |
| Resume | --resume pinned session ID | thread/resume pinned thread ID |
| Usage | result usage/modelUsage/estimated cost; optional get_context_usage | thread/tokenUsage/updated totals/last/context window; no observed money field |

Mail to a busy crew is delivered mid-turn, not held. Claude: the owner writes the
message to stdin and Claude reads it at the next tool boundary; the receipt is the
replayed UUID. Codex: `turn/steer` with `expectedTurnId`; `receipt` is marked only
on correlated user-item evidence, and ambiguous evidence remains unserved. Never
cancel or resend on a mere timeout.
Persist sent, accepted and consumed as distinct states. `receipt` stays the sole
writer of read state; native acceptance is not the crew's explicit `inbox` read.

The first assignment is delivered once through this channel, not also embedded in
another initial prompt. Instructions carry identity and editing rules. Disable
Claude hook additionalContext mail injection for protocol crew, avoiding double
delivery. Answer is ordinary durable mail after question resolution. Native end
while a question is pending is allowed; otherwise retain Stop blocking. `done`
continues to verify its target and refuse unserved mail; its command handler must
consult protocol delivery evidence instead of pane landing. Owner/CLI races are
serialized by existing assignment locks. `wait` reads normalized journal evidence
and notices without Herdr screen reads, preserving pending acknowledgement IDs.

## Permissions are not a UI feature

Keep `approval.decide` pure and existing `events` command normalization, ownership
claims, plugin denials and assignment/incarnation-scoped exact one-shot grants.
Native approval requests only cover calls that would prompt: they cannot replace
PreToolUse. Preserve PreToolUse and Stop hooks, validate their availability/trust,
and fail startup closed if required enforcement cannot be established. Never write
Codex trust storage or silently fall back to a less guarded protocol launch.

Completion ends the assignment, not native-TUI access: reads, tests and protocol
verbs remain available; edits are limited to last-owned paths not held by another
live crew. Completion never carries one-shot grants or enables new claims;
`ask`/answer does not reopen the assignment. Flagged effects, lifetime revocation
and plugin denials remain enforced.

Claude needs no hidden flag. Verified on 2.1.332: under `claude -p` with
`--permission-mode default`, the existing PermissionRequest hook allows or denies each
prompt (a silent hook auto-denies) and no can_use_tool control request ever appears.
Under `--permission-mode auto` nothing prompts, so PermissionRequest never fires and
PreToolUse is the only gate, as for today's pane crew. The Claude adapter's
respond_permission is therefore a no-op. User-level hooks from `~/.claude/settings.json`
still run beside `--settings` hooks. Codex command/file-change approval
requests map to the same policy with explicit supported decision variants. Unknown
requests deny; never infer permission from availableDecisions. Denial immediately
returns control to the model, which must ask the captain; do not park at an approval
prompt. A grant authorizes a subsequent exact retry, not every request on the thread.
Retry the granted command verbatim, without wrappers, additions or appended `echo`
commands. A denied changed command leaves the grant unspent and explains the exact
retry requirement.

A single tool attempt may traverse PreToolUse, PermissionRequest and an RPC approval.
Persist the scoped tool/request identity and reuse that attempt's verdict so one
exact grant is consumed once, not once per layer. Retries with a different attempt
ID need a fresh grant. Test parallel approvals and crashes between verdict and reply.
Do not remove PermissionRequest enforcement until this shared verdict routing is
verified; do not allow a hook denial to be overturned by an RPC answer.

## Pane, usage and removal boundary

Herdr shows the interactive native TUI, not a text replay of the owner's log.
`protocol_view.py` only attaches Codex to the app-server and sanitizes startup
errors before printing them. Pi runs its TUI directly. The owner keeps bounded
`display.jsonl` diagnostics separate from durable control evidence.

`usage.py` accepts owner snapshots in its existing frame shape. Snapshots are
cumulative and replaced, never summed. Pi supplies totals, cost and current context;
Claude supplies model usage and estimated cost; Codex cost uses the pricing table.
Freeze final totals and cost before history retirement. Dashboard remains its
existing plain-text refresh loop.

Delete Claude/Codex crew branches for typing, echo/draft detection, composer nudges,
startup/modal/footer recognition, model picker keys and interrupt keystrokes in
`pane.py` and `agents.py`. Remove their ring/landing/screen polling paths from
`protocol.py`, their notify-derived activity fallback and Claude hook-mail delivery
from protocol-crew `events.py` paths, and their native-history usage scraping from
protocol-crew usage selection. Delete provider-specific tests that only assert old
keystrokes after replacement tests pass. Do not delete entire shared modules:
pi/grok still need pane transport; captain/legacy records may still need history
usage readers; headless/background commands still need `models.headless_argv`.
Keep native history identity capture/cleanup even though live usage no longer scrapes
history. Audit remaining callers before removing each helper. Existing pane crews
finish under their launch execution kind; no mid-incarnation transport migration.

## Flat module split and parallel implementation

Freeze the adapter contract first: launch/handshake, submit, interrupt, set_model,
resume, respond_permission and parse events. Adapters own wire correlation and
provider schemas only; owner owns pipes, persistence and lifecycle; assignment
policy remains in protocol/events. Requests and normalized events are bounded plain
records, with no upward imports from adapters into agents or protocol.

| Workstream | Exclusive files and responsibility |
| --- | --- |
| Shared foundation, completed first | `protocol_state.py`: private records, command IDs, snapshots and schema; `protocol_owner.py`: managed process and adapter dispatch; `protocol_view.py`: Codex attachment launcher |
| Claude crew | `claude_protocol.py`, `tests/test_claude_protocol_transport.py`: stream-json codec, controls, correlation, capabilities |
| Codex crew | `codex_protocol.py`, `tests/test_codex_protocol_transport.py`: RPC codec, bidirectional ID namespaces, thread/turn state, approval variants |
| Integrator after adapters | existing agents/protocol/events/crew/instructions/models/usage/dashboard/lifetime and CLI wiring; shared lifecycle tests and docs |

Adapters import only lower-level utilities/contracts; the owner imports adapters,
not vice versa. If the contract needs another shared definition, finish that change
before either crew uses it. No re-export shims, subpackages or duplicate owner loops.
Reuse lifetime directly; extract a shared primitive only if background and protocol
both actually need it, updating both callers together. One integrator owns shared
files; provider crews never edit them concurrently.

1. **Contract and safety spike:** sanitize minimal fixtures; prove Codex approval
   acceptance/file changes, Captain hooks and blocking, stream correlation and
   in-flight recovery. Establish tested version/capability checks, whether the
   PermissionRequest hook alone decides Claude prompts, and hidden flag support only
   as fallback. Codex below 0.172.0 recruits as a pane crew with an explicit
   fallback message; do not guess protocol support from the older hook floor.
2. **Shared foundation:** implement durable command/evidence state and guarded
   owner with fake adapters; test launch claim races, stale incarnations, lock
   liveness, owner/recruiter death, malformed/oversized output and shutdown.
3. **Parallel adapters:** each crew owns only its two files above; use fake native
   subprocesses and sanitized protocol fixtures. Test out-of-order replies,
   unsolicited notifications, approval duplication, EOF, interrupts, model changes,
   resumed usage and multiple turns. Opt-in live smoke tests use existing login,
   not network-dependent ordinary unit tests.
4. **Integration:** route execution kind without changing pi/grok/background;
   test ask/answer, busy mail, lost acknowledgements, explicit done verification,
   handoff, grants/claims, wait acknowledgements and no screen reads. Test update
   refusal while an owner runs, compatible reconnect and incompatible schema refusal.
5. **Deletion and release:** remove unreachable provider pane paths, run module
   cycle tests and full gate; add focused regressions to existing behavior-named
   test files where applicable. All test state lives in external temp directories.
   No version bump, commit or push follows from this design alone.

## Adapter contract (frozen)

Phase 2 implements the shared side: `protocol_state.py` (records, ids, schema, the
types below) and `protocol_owner.py` (owner). Shared owner tests use the fake
adapter in `tests/fake_protocol.py`.

Socket transport extension: adapters may expose
`connect(deadline)` after the managed child starts, returning a transport with
`fileno()`, `read(size)`, `write(bytes)` and `close()`. The deadline is monotonic;
connection/handshake must be bounded. Connected I/O is nonblocking: reads return
newline-delimited JSON bytes (empty means EOF), writes accept those bytes and return
the number consumed, and either may raise `BlockingIOError`. A WebSocket transport
owns framing, masking and control frames, not JSON or approval policy. The owner
retains bounded queues, journaling, approval decisions and process lifetime. Native
stdout/stderr remain drained diagnostics when a socket transport is present. Pi may
use a private Unix listener through this same interface. Dict frames and `feed`
remain unchanged; adapters without `connect` retain stdio behavior. Optional
`wants_write()` and nonblocking `flush()` schedule control output even with an empty
owner queue. A transport must not report JSON bytes consumed until their wire frame
is fully sent; on partial writes it retains the frame and raises `BlockingIOError`
until the same owner buffer can be acknowledged. `flush()` must not interleave a
control frame into a partially written data frame.

`store.socket_directory()` allocates a private short per-incarnation directory below
a checked per-uid temporary root. Codex records its absolute `unix://` endpoint in
`launch.json`; only confirmed managed-group shutdown removes the socket directory.
The native pane runs `codex --remote ENDPOINT resume THREAD_ID` with Codex's default
screen behavior once the owner sees turn 1's first `turn` event. An empty thread
cannot be resumed ("no rollout found"), but Codex 0.172 writes the rollout before it
answers `turn/start`, so the TUI attaches mid-turn about a second after launch and
renders the live turn
(`tmp-spike/codex-tui-launch`). A TUI-first launch was rejected: the owner cannot
resume the TUI's empty thread either, and that thread's policy would come from the TUI.

An adapter is a class registered as `protocol_owner.ADAPTERS[provider]` and built once
per owner from the launch record. It does no I/O, takes no locks, starts no process and
imports only `protocol_state` and lower utilities. Frames are JSON objects: the owner
writes each as one stdin line and parses each stdout line into one object before
`feed`. Adapters raise `ProtocolError` for wire violations and return nothing for
native messages they do not need.

| Call | Returns | Meaning |
| --- | --- | --- |
| `Adapter(launch)` | adapter | launch keys: provider, binary, version, model, native_id, resume, options, cwd, session, crew, incarnation, epoch |
| `argv()` | `list[str]` | full native argv. Claude is prepared with a fresh native_id for `--session-id`, or `--resume native_id`; Codex is `app-server` and learns its thread id at ready. Version and capability checks run before prepare; argv may refuse. |
| `start()` | frames | first handshake frames; later steps (Codex initialized, thread/start or thread/resume) are `feed` replies |
| `submit(command)` | frames | deliver `command.data["text"]` tagged with `command.id` (Claude uuid is `UUID(hex=command.id)`); idle versus mid-turn is the adapter's choice (Claude user frame; Codex turn/start, or turn/steer with expectedTurnId) |
| `interrupt(command)` | frames | bound to the current turn; Codex retries from `feed` on that turn's execution evidence, bounded, and reports `rejected` when it gives up |
| `set_model(command)` | frames | `command.data["model"]`; emit `accepted` on native acknowledgement and `model` on confirmed settings |
| `respond_permission(event, allow, reason)` | frames | answer one `permission` event; Claude never emits one, so it returns none |
| `feed(message)` | `(events, frames)` | one native stdout object; frames are bookkeeping (handshake chain, control acknowledgements, interrupt retry) |

`Event(kind, command=None, data={})` with small JSON data. `Command(id, kind,
assignment, data)` is what the command calls receive.

| kind | command | data | Owner |
| --- | --- | --- | --- |
| `ready` | none | `native_id` (required), `model` | first one pins native_id (a different one fails closed) and opens commands; repeats are ignored |
| `accepted` | required | none | native took it: Claude queued lifecycle, Codex RPC result |
| `consumed` | required | none | receipt-grade delivery: Claude replayed uuid, Codex completed user item with the marker |
| `rejected` | required | `reason` | native refused it; terminal unless already consumed |
| `turn` | none | `state` started/completed/interrupted/failed; optional `turn`, `unsolicited` | native inactivity, never assignment done |
| `model` | none | `model` | resolved model; updates the launch record |
| `permission` | none | `request`, `tool`, `summary` | `protocol_owner.decide` answers via respond_permission; unwired, it denies |
| `error` | none | `reason` | native error notice |
| `usage` | none | cumulative provider snapshot | replaces `usage.json`; never summed |
| `text` | none | `text` | display only |
| `tool` | none | `name`, `phase` start/result, `summary` | display only, clipped |

Fail closed: an unknown kind, non-object data, accepted/consumed/rejected without a
command, evidence naming a command this owner never received, a stdout line over 16 MiB
or not a JSON object, a control record over 64 KiB, a broken stdin pipe and any adapter
exception. The owner then shuts down the managed group and records `exit`.

Commands: captain CLIs call `protocol_state.publish(base, kind, epoch=, assignment=,
data=)` with `submit`, `interrupt`, `set_model` or `shutdown` (owner-handled). Each is
numbered under a short lock and written atomically. The owner reads commands only after
ready, journals `received` or `rejected` (malformed, stale-incarnation, stale-epoch,
duplicate, missing text/model) and deletes the file. Delivery states only move forward:
received, sent (last frame byte written), accepted, consumed. The owner never resends
or cancels on a timeout, and `receipt` stays the only read-state writer.

Files per incarnation under `sessions/<id>/protocol/<crew>-<incarnation>/`:
`launch.json` (schema, identity, epoch, pinned binary/version/native_id/cwd,
lifetime_id, state launching/starting/ready/stopped/failed/abandoned);
`intent`/`claimed`/`abandoned` (rename claim, intent unclaimed for twice the claim wait
expires); `launch.lock` (recruiter) and `owner.lock` (owner); `commands/`;
`journal.jsonl` (control: owner records received/sent/decision/exit plus control
events, bounded at 16 MiB with no compaction yet); `display.jsonl` (bounded
diagnostic ring); `usage.json`;
`native.err` (bounded tail); `owner.log`. `protocol_state.status` reads `lost` when no
flock holder remains for an unfinished launch.

Owner exits: the `shutdown` command, a TERM/INT/HUP signal and lifetime revocation are
requested and end `stopped` when the group receipt is clean; native exit, closed
output, a missing handshake and fail-closed errors end `failed`. Shutdown is lifetime's
group TERM then KILL (no separate protocol interrupt), then a bounded drain of what the
group wrote; output still open afterwards leaves cleanup pending. Killing the owner
closes the guard's lifeline, so the guard kills the group.

## Integration as built

- Recruit: Codex and pi in durable sessions default to `protocol`, while Claude
  and Grok remain pane crew. Codex starts the app-server owner and opens an attached
  native pane via `protocol_view`; pi's native pane connects through its bridge
  extension. Legacy temporary sessions and Codex below 0.172.0 fall back to pane
  transport, as does an explicit `[crew] transport = "pane"`.
- Mail: `deliver` still enqueues; `ring`/`drain` become `protocol.relay`, which publishes
  one `submit` per unread message (rendered with the identity block), receipts it on
  journal `consumed`, resubmits a `rejected` one up to `RELAY_ATTEMPTS` (3) times, then
  bounces it, and bounces everything once the owner is stopped, failed or lost. Sent or
  accepted mail is never resent. Claude hook mail injection is off for protocol crew;
  the Stop hook still blocks an unfinished assignment.
- `done` relays first and refuses with `[mail-pending]` while any mail is unconsumed;
  the body then arrives at the native's next boundary.
- `wait` reads no Herdr state for protocol crew. A stopped, failed or lost owner of an
  unfinished assignment posts one `[protocol-exit]` error notice; the assignment is
  never closed as done. A lost or failed owner can be dismissed without a report
  or `--force`, but only after shutdown is verified; live owners still require a
  report or `--force`. `status` and the dashboard use `protocol_state.describe`.
- Approvals: `protocol_owner.decide` turns a Codex approval request into the
  PermissionRequest hook event the crew gate judges (`events.record_event(...,
  reply=False)`), so plugin denials, claims and one-shot grants apply and the audit line
  lands in the events file. Login-shell wrappers are unwrapped; file changes are judged
  by the paths of their `item/started` fileChange. Anything unreadable denies.
- Codex launch: `codex app-server` with `developer_instructions`, the SessionStart, Stop
  and PreToolUse hooks (the same trusted declarations as pane crew),
  `approvalPolicy: on-request` and `sandbox: workspace-write`, so it behaves like pane
  crew: PreToolUse denies flagged effects, the sandbox holds the rest, and only an
  escalation reaches the owner's gate, which plays the PermissionRequest hook (not
  installed). A grant spent at PreToolUse is honoured once there, matched by item id.
- Codex threads: the app-server broadcasts every loaded thread (an attached TUI's
  ephemeral title thread); notifications for another thread are ignored and its approval
  requests declined. A `turn/started` notification for this crew's thread records the
  active turn even when the native TUI started it, so captain mail uses `turn/steer`
  and interrupts target that turn.
- Interrupt: the owner reports `rejected` with `unknown: true` when an interrupt is
  unconfirmed after `INTERRUPT_WAIT` (10 s); an adapter that cannot act on a command
  raises `Refused` and the command is rejected without ending the owner (Codex idle or
  already-pending interrupt). `captain interrupt` prints the outcome. Codex acknowledges
  only after `thread/backgroundTerminals/clean` succeeds: `turn/interrupt` alone leaves
  the shell running. Cleanup stops all background terminals in this crew's thread.
  Pi reports success only when `agent_settled` confirms `aborted: true`, emitting
  `consumed`; invoking `ctx.abort()` alone is not confirmation. The captain recognizes
  that settlement even if it arrives before the CLI polls; natural completion rejects
  the pending interrupt.
- Model: Claude waits for the `set_model` acknowledgement; Codex sends experimental
  `thread/settings/update` immediately, idle or busy, and waits for RPC acceptance.
  Shared thread settings apply to subsequent owner and native TUI turns; an active
  inference is not restarted. Initial model selection is on `thread/start`, not a
  sticky owner-only turn override. Codex `status` reads the native-confirmed launch
  model (including TUI changes), not requested crew metadata. Settings notifications
  carry it under `params.threadSettings.model`, not `params.model`. Live 0.172.0 proof:
  `tmp-spike/codex-model/REPORT.md`. Rejected frames stay in the exit diagnostic.
- Codex pane: immediately before native TUI exec, clear the visible screen and
  scrollback and home the cursor, removing shell/launcher/waiting output.
- Codex steering: mail published while a `turn/start` is unanswered is held and steered
  into that turn; a steer accepted into a turn that ends before its user item appears
  is rejected as unread, so the relay resubmits it.
- Usage: `usage.py` reads the owner's `usage.json` snapshot (replaced, never summed);
  Claude cost is the native estimate, Codex cost is priced from the totals at the current
  model, and pi supplies its native cost and context window without a pricing lookup.
- Dismiss revokes the lifetime and waits for the owner to stop and drain its group, then
  runs history and worktree retirement and closes the pane. Captain exit does the
  same. `captain update` refuses while any owner or recruiter lock is held under the state
  root and names the crew.

Native Codex TUI rollout: both owner and TUI receive approval requests. The owner
answers immediately through the existing gate; a user typing in the TUI may answer
first. This is an explicit user approval, not exclusive owner authority. Conflicting
simultaneous responses remain untested; server-side PreToolUse still applies when
hooks are trusted. Do not disable TUI approval input.

Codex footer model: the isolated 0.172.0 native remote-TUI probe in
`tmp-spike/codex-label/REPORT.md` observed `thread/settings/update` repaint the
footer from GPT-6.2-Sol to GPT-6.2-Astra immediately, before keyboard input or a
new turn. Subsequent owner and TUI turns both completed on Astra. The existing
settings broadcast therefore already reaches the native footer in that setup;
no extra RPC, simulated keys or TUI restart was needed. The reported stale footer
in an attached crew remains unreproduced, not a proven universal native limitation.
Both default-screen and `--no-alt-screen` local PTYs refreshed; switching back to
Sol during an active turn also repainted the default-screen footer. A live Herdr
crew and the initial attachment race remain untested by this probe.
Captain status's native-confirmed model remains preferable to a stale label.

Known gaps for live testing: Codex hook trust under `app-server` has no trust screen
(hooks must already be trusted from a pane crew; untrusted hooks lose the Stop block and
the PreToolUse denial of in-sandbox flagged effects, while escalations still reach the
RPC gate); in-flight crash resume is not wired (no `resume`
command yet); `focus` focuses the crew's tab, not the pane.
Codex owner resume is not implemented: its handshake always uses `thread/start`.
The owner `thread/resume` descriptions above are future design, distinct from the
native TUI's supported attachment to the running owner's thread.

## Decisions

- Busy mail: deliver mid-turn (Claude stdin at the next tool boundary, UUID replay
  receipt; Codex `turn/steer` with `expectedTurnId`, receipt on correlated
  user-item evidence). No hold-by-default.
- Updates: `captain update` refuses while any protocol owner runs and names those
  crew. No pinned runtime snapshots.
- Claude permissions: no hidden `--permission-prompt-tool stdio`. The PermissionRequest
  hook decides prompts in default mode (safety spike); in auto mode PreToolUse is the
  only gate.
- Process groups: a SIGKILLed native leaves its children running, so the owner stops the
  whole lifetime-managed group before resume or cleanup.
- The native Codex pane accepts user typing and approvals; there is no text viewer.
- Crash resume is explicit, with conservative unknown-outcome handling and no
  automatic replay.
- Supported native versions start at the spike versions: Claude 2.1.332, Codex
  0.172.0.
