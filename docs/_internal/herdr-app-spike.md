# Herdr desktop support spike

## Scope and evidence

This spike records the design and isolated Core tests behind Captain's local
Herdr desktop app support. Herdr TUI uses a workspace API. The app uses Core
terminals and a separate placement API. Fabricated `HERDR_*` variables cannot
bridge the two APIs. See [current behavior](#phase-2-lifecycle-and-placement-coverage)
and the [public guide](../captain.md#start-in-the-herdr-desktop-app).

Inputs are the read-only dependency inventory by Will and the app/Core inventory
by Jack in session `4763dcba59c640b38468b096fdb89697`, plus Jack's failure analysis
in session `3a811522e58743048b4110c80d5fba49`. Their reports are stored in those
sessions' `background/` directories outside the checkout. Source references below
use these roots:

- **A**: `/private/tmp/claude-501/s/757908472147/scratchpad/src/herdr-app`
- **C**: `/private/tmp/claude-501/s/757908472147/scratchpad/src/herdr-core`
- **I**: installed declarations and guide under `~/.config/herdr-app`
- Captain paths are relative to `src/captain_barbossa/`.

Installed help reported `herdr-app 0.1.21`, `hc 0.1.23`, and TUI `herdr 0.7.5`.
The supplied source trees have matching package versions but are not proven to
match release tags. Prior live app inventory and Core schema requests were blocked
by sandbox permissions. Source/help evidence is not a successful integration test.

**Live Core PoC passed:** the corrected isolated run confirmed P1-P8 in the bounded
scope below on `hc 0.1.23`. The first run exposed a shutdown-probe hazard:
`hc server status` auto-starts a stopped Core. Both scratch sessions are cleaned up
(the first required captain intervention). The isolated run did not exercise app
placement, agent-provider behavior, recovery or desktop rendering.

## Feature mapping

| Captain feature and current owners | Desktop/Core equivalent | Gaps and disposition |
| --- | --- | --- |
| Caller discovery: `foundation/runtime.py`, `cli.py` | Core injects `HC_TERMINAL_ID`, `HC_TERMINAL_SOCKET`, and configured `HC_SESSION` [P2]. Resolve terminal through app inventory to space/tab/pane. | A terminal is not a pane. Never use keyboard focus as caller identity. Reject wrong endpoints and ambiguous/non-model views. |
| Ordinary launch and resume: `commands/launch.py`, `foundation/sessions.py` | Launch native captain in its existing app terminal; app tab rename and backend-aware session binding. | From a local app terminal, the picker, `--resume NAME_OR_ID` and `--session ID` can resume a session saved in Herdr TUI or another app space when no crew are live. Captain names any live crew that block the move. |
| Outside-host onboarding: `workspace/onboarding.py` | App space/tab creation could open a project terminal. | Current flow installs/attaches TUI. Detect desktop before offering nested TUI; defer desktop bootstrap. |
| Crew tabs: `commands/agents.py`, `workspace/placement.py` | `tab.new {space,folder,argv,name,focus:false}` returns space/tab/terminal; Core background launch provides cwd/env independently [P1]. | App has no direct env argument. Use a safely quoted launcher or prove a Core-create/app-reveal flow. Resolve pane after tab creation. Test that focus stays put. |
| Crew splits, moves, relayout: `workspace/placement.py`, `workspace/layout.py` | `pane.split {pane,direction,argv}` and app pane controls. | `--placement pane` falls back to a tab without concrete split flags. Splits and relayout remain unsupported. Captain can resolve existing crew tabs after the user moves them. |
| Shell startup, native-agent readiness and naming: `native/pane.py` | Core terminal metadata and screen reads [P3], Core status [P5], app terminal names. | For pane transport, Core must report the intended provider. Captain accepts `done`, reports `blocked` as startup attention, and checks the composer before accepting stable `idle`. Startup diagnostics use the saved Core endpoint, not TUI registration. |
| Mail, wait, interrupt, model selection: `native/pane.py`, `coordination/protocol.py`, `commands/agents.py` | Core `read`, `send`, `keys` [P3,P4]; `send` pastes and submits with Enter, with draft/idle controls. | Preserve Claude hook wake-up versus rendered mail semantics. Verify draft safety, modals, ANSI/picker fidelity and keyboard mappings separately. Do not substitute an unconditional paste for `agent prompt`. |
| Status, dashboard, roster: `workspace/host_ui.py`, `workspace/dashboard.py` | Core status [P5] from saved terminal bindings and Captain's own execution state. | The app supports one-shot and continuous dashboards. An enabled dashboard opens an unfocused tab. Core `done` or `idle` is not Captain's done receipt. |
| Background/protocol execution: `coordination/background.py`, `coordination/protocol_owner.py` | Existing pane-independent owner paths remain; Core can host a native terminal without app placement [P1]. | General CLI current-pane gate still blocks arbitrary non-TUI recruitment. Preserve owner authority and inherited-host-env scrubbing. Background app tabs are not `crew --background` read-only headless jobs. |
| Panel and owned server: `foundation/crew_server.py`, `workspace/panel.py` | Later native app mod with roster/questions/reports; hidden Core terminals are possible [P1]. | Do not start a named TUI server for app sessions. Decide shared app Core versus separate owned Core only when designing panel execution. Never stop the user's shared Core. |
| Focus and viewer: `commands/agents.py`, `workspace/viewer.py` | App tab/pane focus; `terminal.keep`, `peek`, `show`; Core observe attach. | Distinguish owned terminal from temporary displayed view. Interactive attach/return is not validated; TUI detach binding cannot be reused. Phase 1 focuses crew tabs. |
| Return binding: `workspace/panel_binding.py` | App mod focus/layout/keybinding APIs. | App does not read TUI `config.toml`; no `HERDR_ACTIVE_PANE_ID` or TUI attach receipt contract. Replace rather than translate later. |
| Managed captain checkouts: `workspace/worktree_launch.py`, `workspace/worktree_resume.py`, `lifecycle/captain_removal.py` | App spaces and Core terminal ownership could represent checkout launch roots. | Workspace registry, dispatch/re-entry, saved endpoint and idle-close proofs are TUI-specific. Defer app managed-checkout launch/resume/removal. |
| Exit, dismiss, retention: `lifetime.py`, `lifecycle/retirement.py`, `lifecycle/retention.py`, `foundation/sessions.py` | Core terminal exit/events [P7], identity-qualified metadata, app placement cleanup. | Terminal address continuity is not native-writer continuity after recovery. Retire owned writers first, recheck identity before closing, retain uncertain work and never infer absence from an unreachable endpoint. |
| Instructions, approval, inspection: `native/instructions.py`, `native/approval.py`, `commands/inspection.py` | Backend-appropriate diagnostics and bounded read operations. | Generated TUI commands and help/schema classifications must change together. Preserve assignment gates; do not grant unrestricted app/Core writes. |
| Usage, memory, results, approvals and completion | Existing Captain state and native session/owner evidence. | Keep authoritative protocols unchanged. Desktop presentation must not become an alternative supervisor or completion writer. |

Relevant source anchors: A `src/control.rs:30` (app socket),
`src/window.rs:2964` (labels), `:3033` (tab result), `:3176` (split), `:3573`
(split arguments), `:4785` (inventory); C `crates/herdr-core/src/api/run.rs:236`
(identity), `:283` (session), `crates/herdr-core/src/client.rs:338` (endpoint
check), `schema/hc.openrpc.json:2854` (env), `schema/README.md:155` (events);
I `herdr.d.ts:62` (commands), `:180` (status), `:290` (displayed terminals).
These are navigation aids into the inspected trees, not pinned release guarantees.

## Host detection and backend seam

Detection must be explicit and endpoint-qualified:

1. Retain TUI discovery through its three `HERDR_*` IDs and live lookup.
2. Treat `HC_TERMINAL_ID` plus `HC_TERMINAL_SOCKET` as a Core caller candidate,
   not proof of desktop membership. Verify the selected Core endpoint and terminal
   [P2,P3], then map that terminal through the selected app's live inventory.
3. Select the app control socket under `HERDR_APP_HOME`; select Core independently
   via its endpoint/session. Validate that app inventory refers to this Core and
   machine. App-home selection alone does not isolate Core.
4. Refuse conflicting host evidence, missing/ambiguous membership, remote machines
   initially, or stale identity with a useful diagnostic. Do not fall back to the
   user's default server or whichever pane is focused.
5. A Core-only terminal is a distinct context, not automatically an app terminal.
   An ordinary shell can retain existing TUI onboarding. `TERM_PROGRAM` is not a
   reliable discriminator: inspected Core normalizes app's `herdr` to `ghostty`.

`herdr-app ls` inventories terminal-backed model panes, not all mod panes, layout
terminal blocks, or temporary terminal views. Phase 1 should require a normal local
model pane, and re-resolve membership after moves. Labels `herdr.space` and
`herdr.tab` are useful grouping metadata, not identity environment variables.

Keep dependency layers intact and avoid a giant translator for TUI command strings:

- **Foundation (layer 0):** leave `runtime.herdr()` the sole TUI subprocess wrapper.
  Add separately owned Core transport and app-control modules with bounded calls,
  endpoint validation, typed results/errors, and explicit no-autostart reads where
  needed. Core uses newline-delimited JSON-RPC; app uses its own one-request JSON
  protocol. Share only transport-independent host/terminal identity types here.
- **Native (layer 2):** adapt `native/pane.py` around terminal operations (read,
  submit, keys, readiness) and endpoint-qualified identity, retaining provider
  behavior. Update generated instructions and approval classifications together.
  Lifetime retains authoritative writer shutdown, not UI status as proof.
- **Coordination (layer 3):** keep assignment/mail/receipt semantics; consume backend
  status as evidence rather than substituting it for hook/owner state.
- **Workspace (layer 4):** separate desktop placement from existing TUI placement,
  layout, onboarding, viewer and binding behavior. Expose capability checks for
  tabs, splits, focus, attach, and mod UI; reject unsupported operations explicitly.
- **Commands (layer 5) and CLI (layer 6):** route host detection, launch, recruit,
  focus and diagnostics through those operations. Keep pure protocol commands
  independent of current-pane lookup. Update launch/resume validation ordering.

Persist backend, app endpoint, Core endpoint/session, machine, space/tab/pane and
terminal binding separately. Add native-writer/incarnation evidence and endpoint
restart/recovery handling; a terminal ID alone must not authorize cleanup. Read
legacy bindings as TUI bindings. On a move into the app, bind the captain to the
verified caller instead of treating the old workspace IDs as app IDs.

## Isolated Core proof results

The corrected test used an environment allowlist with only PATH, scratch HOME,
`SHELL=/bin/sh`, its own `HC_SESSION`, and scratch XDG config/state/runtime homes.
No inherited `HC_*`/`HERDR_*` identity or user config was passed to Core. It used
explicit cwd and a nonsecret env marker, direct JSON-RPC for launch/subscription,
and the CLI for terminal read/input. It never contacted the user's Core or app.
`HC_SOCKET` alone would not have isolated state.

| ID | Verdict | Observed evidence and limits |
| --- | --- | --- |
| P1 | Confirmed | Headless `terminal.run` with `wait:false`, cwd/env, `no_parent:true`, `no_notify:true` returned live `t1`, `parent:null`, `notify:false`; child printed the requested cwd and marker. No app view or parent was created. |
| P2 | Confirmed | Child printed `t1`, the exact isolated socket, and `jack-d06ba5bd`; these match the launch result and selected session. |
| P3 | Confirmed for metadata and bounded screen reads | `hc get` and `hc read --lines 20` returned metadata and actual child output without a view, including output after exit. Overflow scrollback and ANSI fidelity were not exercised. |
| P4 | Confirmed for text/Enter and Escape | Raw-mode child, with terminal echo disabled, printed `TEXT poc-text-731`, `KEY 1b`, and `EXIT_TEXT exit-poc`. This is program receipt, not shell echo. Draft protection and other key encodings remain separate acceptance tests. |
| P5 | Confirmed | Child emitted OSC `7501;state=idle`, then `working`, then `idle`; `get` and status events agreed. Exit cleared status. |
| P6 | Confirmed for a label-filtered subscription | Initial empty snapshot at seq 0; created/status/foreground/turn/finished events at seq 1-8 for `t1`. Nonmatching-label exclusion, heartbeats, missed snapshots and reconnect were not exercised. |
| P7 | Confirmed | Child exited normally; finished event and metadata gave `reason:exited`, `exit_code:0`. No user pane/tab was closed. |
| P8 | Confirmed with corrected cleanup | Start PID `19442`, isolated state and endpoint; stop returned true, PID exited, socket disappeared, scratch `lsof` output was empty, and scratch root was removed. No subsequent hc probe ran. First-attempt cleanup and the refuted status-probe assumption are recorded below. |

Use a bounded test and unconditional owned-resource cleanup on failure. If cleanup
cannot be confirmed, report the exact owned endpoint and remaining artifacts rather
than claiming success. Starting/stopping an owned scratch Core is not permission to
stop the shared desktop Core.

### First attempt: shutdown probe must not auto-start

The first run used `hc 0.1.23`, session `jack-1c259967`, scratch root
`/tmp/cb-core-__tf2834`, and Core PID `14602`. Terminal `t1` was created with
`parent:null` and `notify:false`; its test program failed with
`SyntaxError: unterminated string literal`. This is a harness failure, not evidence
against Core input/status support. The event stream recorded creation and exit 1.

**Confirmed caveat:** `hc server status --json` after a successful stop starts a
new Core. It is not a non-mutating stopped-server probe:

```text
$ hc server stop --json
exit=0
{"stopped":true}
$ hc server status --json
exit=0
{"core":{"id":"a05623ace61e6200df9989dc2fcd5a07","name":"mac"},"finished":1,"holder":null,"holders":[],"installed_by":null,"keeps_running_after_logout":null,"live":0,"logout_linger_user":null,"pid":14658,"uptime_ms":2,"version":"0.1.23"}
```

The test's environment-based process scan missed that restarted Core and wrongly
reported cleanup. The captain subsequently identified PID `14658` by its scratch
cwd/socket using `lsof`, sent SIGTERM, and confirmed it gone with no scratch dirs
remaining; the user's Core processes were untouched. This cleanup is captain-reported,
not a successful assertion from the test harness.

**Plan correction:** host detection, retention and shutdown checks must use direct
non-autostart socket/process evidence, not `hc server status` to prove absence.
Record the start-response PID and socket ownership; verify PID exit, socket removal
and scratch-path `lsof` evidence before removing state. Match ownership by cwd/socket,
not by `HC_SESSION` in process environments. Never run another `hc` probe after stop.

### Corrected run: raw evidence by claim

All `hc` commands in this run exited 0; the enclosing test exited 0. `lsof` returned
1 both when listing matching files and when empty on this host, so cleanup used
its actual output plus independent PID/socket checks, not that exit code alone.
The following are selected verbatim request/output blocks, grouped by claim;
repeated intermediate screen reads and metadata are omitted.

**P1/P8: isolation and startup**

```text
ISOLATION {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": "/tmp/cb-core-2jlu4kqq/home", "SHELL": "/bin/sh", "HC_SESSION": "jack-d06ba5bd", "XDG_CONFIG_HOME": "/tmp/cb-core-2jlu4kqq/config", "XDG_STATE_HOME": "/tmp/cb-core-2jlu4kqq/state", "XDG_RUNTIME_DIR": "/tmp/cb-core-2jlu4kqq/run"}
$ hc --version
exit=0
hc 0.1.23
$ hc server start --json
exit=0
{"core":{"id":"4bf5f3c4f677200571c61b9970309e0f","name":"mac"},"finished":0,"holder":null,"holders":[],"installed_by":null,"keeps_running_after_logout":null,"live":0,"logout_linger_user":null,"pid":19442,"uptime_ms":9,"version":"0.1.23"}
```

**P1: background launch**

```text
REQUEST {"jsonrpc": "2.0", "id": 1, "method": "terminal.run", "params": {"argv": ["/opt/homebrew/opt/python@3.14/bin/python3.14", "-u", "/tmp/cb-core-2jlu4kqq/child.py"], "cwd": "/tmp/cb-core-2jlu4kqq/cwd", "env": {"CAPTAIN_POC_MARKER": "jack-live-marker"}, "name": "jack-poc", "no_parent": true, "no_notify": true, "wait": false, "keep": false, "labels": {"captain.poc": "jack-d06ba5bd"}}}
RESPONSE {"id":1,"jsonrpc":"2.0","result":{"address":"t1","argv":["/opt/homebrew/opt/python@3.14/bin/python3.14","-u","/tmp/cb-core-2jlu4kqq/child.py"],"cols":200,"created_ms":1797063459053,"cwd":"/tmp/cb-core-2jlu4kqq/cwd","die_with_parent":false,"exit_code":null,"finished_ms":null,"identity":"ghostty 1.3.2-dev","keep":false,"labels":{"captain.poc":"jack-d06ba5bd"},"name":"jack-poc","notify":false,"parent":null,"pid":19475,"reason":null,"reported":false,"rm":false,"rows":120,"screen":"exact","signal":null,"state":"live","status":null,"status_ms":null,"template":null,"title":"","turn":0}}
```

**P2/P3/P4: terminal identity, cwd, env, screen and received input**

```text
$ hc send t1 poc-text-731
exit=0
{"started":true,"status":"idle","turn":0}
$ hc keys t1 esc
exit=0
{"status":"working","turn":0}
$ hc send t1 exit-poc
exit=0
{"started":false,"status":"idle","turn":1}
$ hc read t1 --lines 20
exit=0
IDENTITY {"HC_TERMINAL_ID": "t1", "HC_TERMINAL_SOCKET": "/tmp/cb-core-2jlu4kqq/run/herdr-core/jack-d06ba5bd.sock", "HC_SESSION": "jack-d06ba5bd", "CAPTAIN_POC_MARKER": "jack-live-marker"}
CWD /private/tmp/cb-core-2jlu4kqq/cwd
READY_TEXT
TEXT poc-text-731
READY_KEY
KEY 1b
READY_EXIT
EXIT_TEXT exit-poc
EXIT 0
```

The `/tmp` versus `/private/tmp` cwd spelling is macOS canonicalization. Input
responses can carry the previous status; `started:false` did not mean failed
receipt here: the child received `exit-poc` and exited without reporting a new
working turn. Do not treat that field alone as a mail-delivery verdict.

**P5/P6: snapshot and event stream** (subscription preceded launch)

```text
REQUEST {"jsonrpc": "2.0", "id": 2, "method": "events.subscribe", "params": {"labels": {"captain.poc": "jack-d06ba5bd"}}}
SNAPSHOT {"id":2,"jsonrpc":"2.0","result":{"channel":null,"seq":0,"terminals":[]}}
EVENT {"jsonrpc":"2.0","method":"event","params":{"data":{"address":"t1","argv":["/opt/homebrew/opt/python@3.14/bin/python3.14","-u","/tmp/cb-core-2jlu4kqq/child.py"],"cols":200,"created_ms":1797063459053,"cwd":"/tmp/cb-core-2jlu4kqq/cwd","die_with_parent":false,"exit_code":null,"finished_ms":null,"identity":"ghostty 1.3.2-dev","keep":false,"labels":{"captain.poc":"jack-d06ba5bd"},"name":"jack-poc","notify":false,"parent":null,"pid":19475,"reason":null,"reported":false,"rm":false,"rows":120,"screen":"exact","signal":null,"state":"live","status":null,"status_ms":null,"template":null,"title":"","turn":0},"seq":1,"terminal":"t1","type":"created"}}
EVENT {"jsonrpc":"2.0","method":"event","params":{"data":{"records":{},"reported":true,"status":{"state":"idle"},"status_ms":1797063459077},"seq":2,"terminal":"t1","type":"status"}}
EVENT {"jsonrpc":"2.0","method":"event","params":{"data":{"argv":["/opt/homebrew/Cellar/python@3.14/3.14.6/Frameworks/Python.framework/Versions/3.14/Resources/Python.app/Contents/MacOS/Python","-u","/tmp/cb-core-2jlu4kqq/child.py"],"cwd":"/private/tmp/cb-core-2jlu4kqq/cwd","name":"Python","pid":19475},"seq":3,"terminal":"t1","type":"foreground"}}
EVENT {"jsonrpc":"2.0","method":"event","params":{"data":{"records":{},"reported":true,"status":{"state":"working"},"status_ms":1797063460121},"seq":4,"terminal":"t1","type":"status"}}
EVENT {"jsonrpc":"2.0","method":"event","params":{"data":{"records":{},"reported":true,"status":{"state":"idle"},"status_ms":1797063460476},"seq":5,"terminal":"t1","type":"status"}}
EVENT {"jsonrpc":"2.0","method":"event","params":{"data":{"state":"idle","turn":1},"seq":6,"terminal":"t1","type":"turn"}}
EVENT {"jsonrpc":"2.0","method":"event","params":{"data":{"records":{},"reported":true,"status":null,"status_ms":1797063461506},"seq":7,"terminal":"t1","type":"status"}}
EVENT {"jsonrpc":"2.0","method":"event","params":{"data":{"exit_code":0,"finished_ms":1797063461506,"reason":"exited","signal":null},"seq":8,"terminal":"t1","type":"finished"}}
```

**P3/P5/P7: metadata during work and after exit**

```text
$ hc get t1 --json
exit=0
{"address":"t1","argv":["/opt/homebrew/opt/python@3.14/bin/python3.14","-u","/tmp/cb-core-2jlu4kqq/child.py"],"cols":200,"created_ms":1797063459053,"cwd":"/tmp/cb-core-2jlu4kqq/cwd","die_with_parent":false,"exit_code":null,"finished_ms":null,"foreground":{"argv":["/opt/homebrew/Cellar/python@3.14/3.14.6/Frameworks/Python.framework/Versions/3.14/Resources/Python.app/Contents/MacOS/Python","-u","/tmp/cb-core-2jlu4kqq/child.py"],"cwd":"/private/tmp/cb-core-2jlu4kqq/cwd","name":"Python","pid":19475},"identity":"ghostty 1.3.2-dev","keep":false,"labels":{"captain.poc":"jack-d06ba5bd"},"name":"jack-poc","notify":false,"parent":null,"pid":19475,"reason":null,"reported":true,"rm":false,"rows":120,"screen":"exact","signal":null,"state":"live","status":{"state":"working"},"status_ms":1797063460121,"template":null,"title":"","turn":0}
$ hc get t1 --json
exit=0
{"address":"t1","argv":["/opt/homebrew/opt/python@3.14/bin/python3.14","-u","/tmp/cb-core-2jlu4kqq/child.py"],"cols":200,"created_ms":1797063459053,"cwd":"/tmp/cb-core-2jlu4kqq/cwd","die_with_parent":false,"exit_code":0,"finished_ms":1797063461506,"identity":"ghostty 1.3.2-dev","keep":false,"labels":{"captain.poc":"jack-d06ba5bd"},"name":"jack-poc","notify":false,"parent":null,"pid":19475,"reason":"exited","reported":true,"rm":false,"rows":120,"screen":"exact","signal":null,"state":"finished","status":null,"status_ms":1797063461506,"template":null,"title":"","turn":1}
P1-P7 ASSERTIONS PASSED
```

The exited record still has `pid:19475`; metadata PID presence alone is not proof
of a live writer. Use state/lifecycle evidence and incarnation-safe checks.

**P8: owned process evidence, shutdown and cleanup**

```text
$ lsof -nP +D /tmp/cb-core-2jlu4kqq
exit=1
COMMAND     PID    USER   FD   TYPE DEVICE SIZE/OFF      NODE NAME
herdr-cor 19442 preetam  cwd    DIR   1,15      256 290956135 /private/tmp/cb-core-2jlu4kqq
herdr-cor 19442 preetam    2u   REG   1,15        0 290956149 /private/tmp/cb-core-2jlu4kqq/state/herdr-core/jack-d06ba5bd/core.log
herdr-cor 19442 preetam    3w   REG   1,15       55 290956146 /private/tmp/cb-core-2jlu4kqq/state/herdr-core/jack-d06ba5bd/core.lock
herdr-cor 19473 preetam  cwd    DIR   1,15      256 290956135 /private/tmp/cb-core-2jlu4kqq
herdr-cor 19473 preetam    2w   REG   1,15        0 290958119 /private/tmp/cb-core-2jlu4kqq/state/herdr-core/jack-d06ba5bd/holder.log
$ hc server stop --json
exit=0
{"stopped":true}
$ lsof -nP +D /tmp/cb-core-2jlu4kqq
exit=1

POST_STOP {"core_pid": 19442, "pid_alive": false, "socket_exists": false, "lsof_empty": true}
SCRATCH_REMOVED /tmp/cb-core-2jlu4kqq exists=False
```

No scratch Core/holder was left according to PID, socket and scoped open-file/cwd
checks. The child exited 0 before shutdown; the scratch script, config, state and
runtime dirs were removed only after those checks. No `hc` call followed stop.

## Implementation phases

### Phase 1: captain in an app terminal, crew in background tabs

With the bounded P1-P8 proof complete, support local ordinary app terminals and
new sessions. Implement non-autostart liveness reads first. Detect host,
validate caller, launch the captain in place, and recruit crew via explicit-space
`tab.new` with `focus:false`. Here “background tabs” means real native terminal tabs
not selected on creation, not the read-only background execution mode.

Use launcher-based cwd/env propagation if required by app's argument surface, with
no inherited parent link or automatic parent mail. Prove those properties through
the app launch path too; a Core-only PoC does not prove app defaults. Preserve
native permissions, hooks, assignment delivery, wait, interrupt and completion.
Support focus and conservative owned-writer retirement/dismissal before calling the
phase usable. Leave the user's shared Core running.

The app rejects the side panel, concrete split requests and managed captain
checkouts. App sessions do not use TUI layout settings. Phase 2 adds the app
dashboard without changing how TUI opens its dashboard pane.

Acceptance: caller identity survives focus switching; creation preserves focus;
cwd/env/parent controls are correct; mail reaches only the intended crew; wrong
endpoint/stale/recovered terminals cannot receive input or be closed; partial
launch rollback preserves unrelated work. Exercise at least one real supported
native provider, then provider-specific readiness/modal behavior before claiming
parity. Add focused tests to existing behavior files or new behavior-named files.

### Phase 2: lifecycle and placement coverage

Resume in the saved app space reattaches existing crew from saved terminal
records. A move from Herdr TUI or another app space rebinds the captain to the
calling terminal and does not reuse the old TUI crew server or panel. Captain
refuses the move if any crew are live and names those crew in the error.

Captain renames the app captain tab to **Captain Barbossa**. An enabled dashboard
opens in its own tab without changing focus. Native status comes from the saved
Core terminals. Recruitment reports `Herdr app tabs` and falls back from
`--placement pane` unless the request specifies a concrete split. App startup
recovery points to the saved Core terminal and Captain's focus and status commands.

Moving a crew tab does not invalidate the saved terminal. Captain re-resolves its
placement and requires the same incarnation, one local model pane and matching
Core labels. On failure, `status` reports the reason. `dismiss` can clean up an
unattached crew only when the saved Core endpoint reports terminal absence.

On exit, Captain applies the TUI unlanded-work checks before retiring foreground
crew. After writer shutdown, retirement closes a verified app protocol viewer.
If a lost owner never recorded its process group, the absence check can use saved
Core evidence along with the owner-lock and process checks. App pruning applies
the TUI age and unresolved-work rules. The saved Core endpoints must confirm the
captain and any non-dismissed crew terminals are absent. An unreachable endpoint
proves neither absence nor writer shutdown.

Captain deliberately reads only the plain-text screen from Core. History reads
can scroll a native TUI, and plain text cannot distinguish dim suggestions from
typed drafts. Side panel, splits, relayout, managed captain checkouts and
legacy-session recruitment remain unsupported. Outside-app bootstrap and remote
spaces are separate from local app launch.

### Phase 3: native side-panel mod

Build a Captain mod with roster, questions, reports, usage and terminal preview.
App supports side panels/bars, full views, pane/tab mods, overlays, commands,
palette entries and keybindings. A mod can read Captain state or use a narrow
command interface, but Captain remains the authoritative supervisor.

There is no demonstrated public API for injecting rows into another mod's sidebar.
Use a separate Captain block/list or a user-owned layout clone; shipped layout/mod
files can be replaced on app startup. Hidden mod copies retain timers and command
routing reaches shown copies, so do not put authoritative orchestration in them.
Choose view/focus/return semantics explicitly instead of porting curses attach and
TUI detach bindings. Decide hidden shared-Core terminals versus an owned Core only
with proven routing and cleanup ownership.

Each implementation phase updates relevant public docs (`captain`, `crew`,
`placement`, `settings`, `install`, `troubleshooting`) when behavior ships and runs
the repository gate. This internal spike alone changes no runtime behavior.

## Open questions for the user

1. Is local app launch and resume with crew tabs enough for the first release,
   without panel, splits or managed checkouts?
2. Which native providers must pass live phase-1 acceptance before release?
3. For the later mod, prefer an independent Captain sidebar block or a custom
   layout/sidebar integration? Should crew remain app tabs or become hidden Core
   terminals revealed on demand?
4. Are remote machines and launch from an ordinary shell required soon, or can
   they remain explicitly unsupported until local lifecycle correctness is proven?
