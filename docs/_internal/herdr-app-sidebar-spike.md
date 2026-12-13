# Captain as a native Herdr desktop sidebar

Status: historical local-source spike, superseded by the shipped Huddle cards,
Captain overview and inline crew terminals. See [the panel design](herdr-app-panel.md)
and [installation and navigation](herdr-app-panel-attach.md) for current behavior.
The prototype below used synthetic data and was validated with `herdr-app 0.1.21`.

## Recommendation

**Replace the left navigation with Captain threads, with crew nested under each
captain. Keep the main work area for the native captain/crew terminal, reports and
diffs. Do not reproduce the narrow curses attachment panel on the desktop.**

Herdr's sidebar is ordinary JavaScript/GPUI composition, not a fixed list with
extension slots. A personal layout can replace it entirely. A T3-like project /
thread title / age / working-count list needs no Rust or Core changes. Captain's
assignment, incarnation and accounting semantics still need its Python backend;
Herdr's generic agent status is not a replacement.

Start with **one bound session per space**, matching the registry already built.
Offer nesting within the current Agents region as a smaller first release if
replacing the navigation feels too disruptive. A genuine multi-session thread
inbox is a second step, not something the existing registry already supports.

## Evidence and customization ceiling

Local evidence roots:

- **Home**: `/Users/preetam/.config/herdr-app`, read only.
- **App source**: `/private/tmp/claude-501/s/757908472147/scratchpad/src/herdr-app`.
- **Core source**: the sibling `herdr-core` checkout.
- Existing Captain work: [panel-data contract](herdr-app-panel.md),
  [installation/registry/attachment](herdr-app-panel-attach.md),
  `src/captain_barbossa/workspace/app_panel.py` and `workspace/panel.py`.
- Jack's earlier report in this session's `background/` directory establishes
  the right-side Files/Changes integration. This spike changes the presentation
  recommendation, not its backend contract.

| Surface | What is actually supported | Limit / consequence |
| --- | --- | --- |
| Entire window | Personal JSON layout trees: rows, columns, stacks, arbitrary mod blocks, tab/terminal blocks, headers, floating drawers, theme and sizing | Clone shipped assets; never edit `main` or `sheet-side` in place. Root appearance currently applies; per-block cascading look is documented as coming |
| Sidebar contents | Native GPUI elements, icons, text, status pills, nested rows, folds, menus, scrolling, virtual lists, click/double-click and keyboard handlers | No HTML, CSS, DOM, webview, Node APIs or `setTimeout`; not a T3 web component transplant |
| Layout settings | Declared switches/choices, persisted options, hide/show/resize and stack selection | Custom thread data and grouping belong to the mod; there is no Captain-aware upstream list extension |
| Rich detail | Readonly editor, text/Markdown, native diff spans, overlays and separate mod panes | Reports are untrusted text. Avoid executing markup/actions from them |
| Terminal display | Existing native terminal in a layout block; existing tab's panes; focus or peek commands | Not an ordinary JS child widget. Terminal text drawing is not customizable by mods |
| External data | Async `exec`, `readTextFile`, `watchFolder`, shared/local state; timers and native model rerenders | Mods run programs with real effects, including under `check`; not an untrusted-code sandbox |
| Global navigation | `setAgentOrder` publishes next/previous/select order | Last publisher wins; two competing agent-list mods can disagree |
| Distribution | Own layout and mod folders, hot reload, cloned originals, catalog recipes | Clones do not auto-merge upstream changes; preserve the existing installer hash/conflict policy |

Evidence: Home `AGENTS.md` sections “What you can and can't do”, “Layouts”,
“Pane frames”, “Layout options”, and “Layouts and mods other people made”;
Home `gpui-kit.d.ts` native element/event APIs; Home `herdr.d.ts`;
App `src/mods.rs:1403–1428` (real exec/write/hc during checks), `1753`
(check policy). The shipped `mods/sheet-side/agents.js:251–340` builds the whole
agent tree in JavaScript, sorts/groups it, publishes navigation order and renders
children. This is direct implementation evidence, not an inferred capability.

### T3-style public preset

No T3-named preset is installed in the inspected home. The local Herdr guide says
public layouts are catalogued at `https://herdr.dev/layouts` from GitHub repos
with topic `herdr-layout`; recipes and complete layout/mod sources are shareable.
The described screenshot is consistent with the available APIs, but **the exact
preset, author, license and implementation have not been verified**. A public
catalog fetch was blocked by the outbound gate and user authorization was pending
when this research was written. Do not attribute this prototype to that preset or
claim visual fidelity. The user's preset URL would settle this cheaply.

## Available data and events

| Need | Native source | What Captain must add |
| --- | --- | --- |
| Project / branch | `spaces()` names, folder, machine, branch; `panes()` live cwd/branch | Use bound checkout identity, not an agent's mutable cwd, for session ownership |
| Thread title | Named tab, pane name, agent terminal title | Session/assignment title is preferable to volatile terminal escape titles |
| Age | Tab `changed_at`, `working_since`, `settled_at`; agent `since`; raw Core records | These are different clocks, nullable and sometimes observed only since startup. Use snapshot `age_s` for session/state age; never label `changed_at` as creation time |
| Working / Settled | Tab `settled`, status and local view state | Settled is a screen-local put-away action, **not** assignment done or verified completion; it keeps the terminal running |
| Generic agent state | `agents()` status: working, blocked, done, idle | Captain asked/grant/completion/background outcome precedence from `panel-data`; Herdr done becomes idle when viewed |
| Nested helpers | `terminals()` parent, labels, state, report and program | Captain roster membership and incarnation are authoritative, including background crew with no terminal |
| Working count | Native statuses or Captain working/running rows | Count the bound Captain roster only; avoid counting unrelated descendants or counting the same crew twice |
| Current focus | `focused()`, active space/tab, pane flags | Session discovery first; terminal commands require fresh backend identity validation |
| Cost / tokens / context | Not supplied as a Captain accounting API by native agent lists | Snapshot known subtotals, unknown flags, limits and warning thresholds |
| Question / report / diff | No native Captain assignment or Git-parity data | Existing versioned `snapshot`, `report`, `diff`, `terminal` operations |

Home `herdr.d.ts:109–154` defines spaces and tab clocks; `180–210` defines agents;
`224–270` defines panes and raw terminals; `302` focus; `261` navigation order;
`530–562` shared state, command queue and cancellable folder watches.

**Updates:** model accessors trigger rerenders when native facts change. This is
not a JavaScript subscription to every terminal output byte. `terminalRows`
explicitly does not subscribe to output; pane scroll updates have documented
transition-only invalidation. `cx.timer.every`, async `cx.spawn`, `cx.notify`,
`watchFolder` and `nextCommand` cover polling, external files and mod commands.
Pause expensive polling when the window/sidebar is hidden; hidden stack children
can remain alive. Native data is event-fed internally (`src/hc.rs:70–127`), but a
mod should use the public model rather than another private Core event client.

**Core parent is not Captain membership.** Shipped helpers are grouped by raw
`parent` and live state. Captain app crew are separately launched app tabs;
launch ancestry is not a supported Captain roster relation. Do not rewrite Core
parentage or park/move terminals just to produce visual nesting. Render an
independent logical tree using session + crew name + incarnation. Keep non-Captain
agents visible in a separate ordinary Agents section.

## Three concrete designs

### A. Captain threads — recommended destination

Left sidebar, about 300–360 px:

```text
Captain                         Needs you 1
WORKING
  captain-barbossa
  Design the desktop sidebar            12m
  1 crew working · 1 needs you
    Will        working    Prototype sidebar
    Jack        asked      Choose session policy
    Gibbs       done       Background report
SETTLED
  captain-barbossa
  Verify terminal identity               1h
```

A thread expands to roster rows (background entries explicitly marked). Selecting
one shows detail; opening a native crew focuses its freshly verified existing
terminal in the work area. Background rows open a report there. Clicking the
thread returns to the captain only after validating its identity. Attention stays
visible even when a thread is folded. Footer shows session totals, partial markers
and Git summary; Changes opens full-width Captain diff content. Keep spaces and
unmanaged agents accessible rather than hiding the rest of the app.

Benefits: the user's unit of work is the captain's task, not a provider tab; room
for multiple projects later; crew relationship is obvious. Costs: largest
navigation change, responsive/rail behavior and keyboard ordering to own.
**Working/Settled must be explicitly presentation grouping, not task lifecycle.**
Consider “Active / Put away” if the distinction remains confusing.

### B. Captain nested in Agents — smallest credible increment

Retain Spaces, the main tab row, Files and Changes. Replace only the agent-list
mod region with a Captain-aware list: captain row, working/attention counts,
expandable crew, then unmanaged agents. Selecting a crew uses the existing work
area. Selected-row details or reports use the existing right-hand Captain detail
block, without treating that block as the primary roster.

Benefits: familiar app navigation, no duplicate top-level crew in the sidebar,
less visual disruption. Costs: either maintain a personal `sheet-side` fork or
own a composable replacement for its Agents region; verify space/rail behavior.
Keeping the default agent list active beside it risks duplicate rows and competing
`setAgentOrder` calls. Hide duplicates **visually**, never close their tabs.

### C. Native mission inbox + inspector

Left list groups Captain sessions by Needs you / Working / Put away. It shows
thread summary and crew counts but not the full roster. Clicking a thread opens a
native workspace: captain terminal in the center, optional crew inspector on the
right, full-width report/diff when requested. Best for many concurrent sessions;
more clicks for watching one crew. Requires session discovery/history beyond the
current one-entry-per-space registry. This is not the first milestone.

### TUI feature parity map

| TUI panel feature | A: Threads | B: Nested Agents | C: Inbox |
| --- | --- | --- | --- |
| Project, branch, elapsed | Thread header / selected summary | Captain row / inspector | Thread card / workspace header |
| Crew priority, task, state age | Nested rows; attention pinned or forced open | Nested rows | Inspector roster |
| Background separation | Badge + report-only row | Separate nested subgroup | Inspector subgroup |
| Model, cost, context 80%/95% | Selected-row detail | Inspector | Inspector |
| Session tokens/cost, unknown portions | Footer for selected session | Inspector footer | Selected workspace footer |
| Name/task and file search | Sidebar search, separate Changes search | Agent filter + Changes search | Inbox search + inspector search |
| Attention / active filters | Filter pills, totals unchanged | Filter pills | Inbox groups plus row filters |
| Keyboard, paging, mouse, expansion | Native focus/scroll/list navigation | Preserve native agent navigation | Native inbox and inspector navigation |
| Git summary, expandable file list | Summary + native Changes view | Existing right Changes slot | Workspace Changes view |
| Diff gutter, word emphasis, syntax, wrapping | Backend diff spans in main work area | Captain Changes mod | Main workspace detail |
| Background report/search/back | Main readonly report | Inspector or main report | Main report |
| Live crew open / return | Verified existing terminal focus; return to captain | Same | Same |
| Stale data, failures, disappearance | Visible stale badge; retain last good data; disable unsafe open | Same | Same |

Source parity inventory: `workspace/panel.py:142–179` rows/details,
`245–345` groups/footer, `367` diffs, `516–568` keys/filters, `588–734`
interaction, `784` poller; `workspace/viewer.py` terminal/report opening.
This table is a design map, **not a claim that the prototype implements parity**.

## Integration with work already built

Reuse the existing Python panel-data envelope and semantics unchanged. Do not
recompute assignment status, usage, report selection, Git parsing or terminal
identity in JavaScript. Use registry `argv` with argument arrays and bound cwd;
validate schema/version and selection generation; permit one request in flight;
reject late responses after session/incarnation changes; show stale last-good data.

Current discovery (`app_panel.py:146–170`) is an object keyed by **space ID** with
one `{project, session, argv, ended, generation}` value. This is sufficient for a
single thread per space, not several sessions in one space or historical threads.
It has no captain terminal binding or thread title. Snapshot supplies project,
branch and session age, but not an authenticated captain navigation target.

A multi-thread milestone needs a versioned registry keyed by session/generation,
explicit space membership, thread title and retained/ended policy, plus a backend
verified **captain** target operation. Keep the existing crew `terminal` operation
for crew. Never infer captain identity from a tab's label or terminal title.
Ended entries stop polling; a leftover entry is not proof of liveness.

The installer currently clones main/tab-row and inserts a right Crew slot. Its
safe ownership/hash policy can be reused, but A/B require a new personal layout
composition and sidebar assets; this is not just a new third button. Do not
overwrite an already modified generated layout to migrate it silently.

Prefer existing-terminal navigation over per-click `layout.set`. The current
inline attachment prototype persists layout edits and therefore conflicts with
installer hashes; Back does not guarantee byte restoration. A permanent work-area
stack or a documented ephemeral composition facility is preferable if inline
attachment remains a requirement. Actual layout/focus races still require live
integration tests. No close, kill, park, tab relocation or assignment mutation is
needed for any of these observational designs.

## Throwaway prototype and checks

Files under `tmp-sidebar-spike/`:

- `layouts/captain-threads-spike.json`: personal two-block native layout, 340 px
  thread sidebar and a full-width detail view using the same mod.
- `mods/captain-threads/main.js`: native card/crew rendering, working and settled
  headings, attention-only filter, thread folds, selected crew sharing and detail.
- `mods/captain-threads/fixture.js`: explicit synthetic sessions/crew; includes
  working, asked, done, background, partial accounting and context examples.
- `mods/captain-threads/mod.json`: non-auto-placed, focusable mod metadata.
- `mods/captain-threads/jsconfig.json` and `gpui-kit.d.ts`: checker-generated
  editor configuration and API declarations, retained with the throwaway assets.

The prototype does **not** execute programs, read user files, contact a network,
focus terminals, poll Captain, or publish global agent order. Selection uses a
namespaced shared key in the selected app home. In checker mode Herdr shared
storage is in-memory and non-writable. Demo footer counts are static fixture
labels, not backend accounting. It is a visual/interaction sketch, not a backend
client, performance test or production implementation.

`herdr-app check` passed against
`/tmp/captain-sidebar-check.RVv52R` as `HERDR_APP_HOME`, checking the repository mod
folder. The first run exposed `props()` being null outside a mounted layout; the
prototype now uses optional access and the second run passed. No user app home
was copied or modified. Initial sidebar construction is checked; detail props,
clicks, async updates, responsive scrolling and actual GPU layout are not verified
by this result. No full project test was needed for standalone prototype assets.

### Screenshot boundary

No screenshot was captured and no second app/Core was started. The installed CLI
supports `shot` of an **already running window**, including covered/minimized
frames, not a documented standalone offscreen layout renderer. Source
`src/main.rs:139–157` accepts no headless launch flag; headless renderer references
found in `terminal.rs` and `sprites.rs` are test infrastructure, not a mod CLI.

Core isolation itself is supported: sibling Core
`crates/herdr-core/src/paths.rs:26–55` derives
state from `HC_SESSION`/`XDG_STATE_HOME`, sockets from explicit `HC_SOCKET` (including
a separate holder socket), and config from `XDG_CONFIG_HOME`. App control sockets
are under `HERDR_APP_HOME` (`src/control.rs:30`). However **these variables alone
do not prove a side-effect-free full app launch**: `src/main.rs:167–200` also runs
startup update logic, CLI-link installation and telemetry. On macOS
`src/core_bin.rs:21–28` installs the CLI link under the OS home, not the app home.
I did not launch into that uncertainty or use the user's window for a screenshot.

A follow-up isolated render harness must cover those startup paths as well as
Core/session/socket isolation, explicitly disable network/update behavior, and
own a verified shutdown path. This is a remaining visual-validation task, not
an assertion that Herdr cannot render offscreen. A normal screenshot of a
separate test window is feasible once that isolation is proven.

## Effort, risks and decisions

Rough engineering estimates, assuming the existing backend and installer land:

- B, single-session nested Agents plus verified navigation: **2–4 days** for
  integration, filters/details and focused tests; **1–2 more days** for isolated
  live keyboard/focus/resize validation and docs.
- A, single-session-per-space thread navigator: **4–7 days** including responsive
  layout, unmanaged-agent coexistence and parity UI; **2–4 additional days** for
  multi-session discovery, lifecycle and registry migration.
- C, multi-session inbox/workspace: **1–2 weeks**; depends on registry/history and
  captain target decisions, not just rendering.

These are planning ranges, not measured delivery commitments. Prototype time is
not evidence that production identity, installation and lifecycle work is done.

Main risks: confusing settled with completed; native status hiding Captain
questions; duplicate crew navigation; stale incarnation targets; one-session
registry silently losing other threads; unknown usage shown as complete totals;
cloned upstream layout drift; persistent attachment edits invalidating installer
hashes; expensive hidden pollers; inaccessible keyboard/fold/rail behavior;
remote terminal records exceeding Captain's local-host identity guarantees.

Questions for the user:

1. Replace left navigation with Captain threads (A), or first nest crew in the
   familiar Agents list (B)? Should unmanaged agents/spaces stay always visible?
2. Is a thread one Captain session or one assignment? Must multiple sessions in
   the same app space be supported immediately?
3. Does “Settled” mean put away locally, or completed/verified work? Should ended
   sessions stay in history, and for how long?
4. Should clicking crew focus its existing full-sized terminal, peek, or replace
   a dedicated inspector? Is “Back to captain” enough, or preserve prior focus?
5. Should Captain own the Changes view for exact TUI diff parity, or leave native
   Git UI intact and offer Captain diffs separately?
6. Can you share the exact T3-style preset URL/image? That resolves source,
   licensing and the expected visual target without guessing.

No commits, version changes, production code changes, user configuration writes
or running-app mutations were made by this spike.
