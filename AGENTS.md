# AGENTS.md

Rules and orientation for AI agents working in this repository. Setup, checks, and
commit style are in [CONTRIBUTING.md](CONTRIBUTING.md); user-facing behavior is in
[README.md](README.md); current scope is in [docs/_internal/plan.md](docs/_internal/plan.md).

## What this is

Captain Barbossa is a small Python CLI (`captain`) that runs inside a Herdr
workspace. It launches a native agent CLI (Claude Code, Codex, pi, grok) as the **captain**,
and the captain recruits further native agents as **crew** in new Herdr panes or
tabs, or, with the side panel on, in an owned headless Herdr server fronted by a
curses panel beside the captain. Crew get one-word Pirates of the Caribbean names.
All coordination happens through generated role instructions and a small graph
memory stored outside the repo. There is no daemon or tmux layer. The token-usage
dashboard is a plain-text refresh loop in a TUI pane or desktop app tab.

## Layout

```text
src/captain_barbossa/   layers, lowest first; a module imports only its own layer or lower
  __init__.py     package version from installed metadata
  defaults.toml   every shipped default, read as package data by config
  foundation/     layer 0
    checkout_identity.py canonical project discovery and immutable checkout bindings
    config.py       settings layering, typed lookup, range checks
    crew_server.py  owned headless Herdr server for panel crew: start, reuse, stop, panel close
    host.py         terminal Host protocol, identity, state and capability types
    hosts.py        detection registry and saved host bindings
    herdr_tui.py    Herdr TUI implementation through runtime.herdr
    herdr_app.py    local desktop implementation through explicit app/Core sockets
    processes.py    bounded subprocess runs (process-group reaping), declared Makefile targets
    read_cache.py   bounded disposable state-root cache for passive reads
    runtime.py      herdr subprocess wrapper, JSON validation, current pane discovery
    safe_read.py    bounded no-follow file reads and hardened read-only Git
    sessions.py     session dirs, Session, crew naming
    store.py        state and temp roots, storage and socket dirs, atomic JSON read/write, locks
  transport/      layer 1
    claude_protocol.py Claude stream-json adapter (retained, unused)
    codex_protocol.py  Codex app-server RPC adapter, thread/turn state and approvals
    pi_protocol.py     private socket bridge and adapter for pi's native TUI
    protocol_state.py  protocol launch records, command queue, journal, snapshots and liveness
    websocket_transport.py bounded Unix WebSocket framing for Codex app-server
  native/         layer 2
    approval.py     pure assignment-scoped approval verdicts and reason codes
    capabilities.py data-only provider decisions for mail, model switching, gates and signals
    codex_history.py bounded Codex rollout evidence for crew roots and parented guardians
    eventlog.py     hook event files: bounded lines, incarnation stamps, offset reads
    headless.py     provider strategies for headless argv and successful result decoding
    history_manifest.py bounded, validated native-history manifest reads
    instructions.py role instructions, native CLI arguments and protocol launch options
    models.py       provider-neutral model tiers and free-text matching
    native_history.py crew-incarnation native-history ownership and conservative cleanup
    pane.py         native agent terminal interaction and pane parsing
    pi_captain.py   pi captain delivery and checkpoint bridge, shipped inside the wheel
    pi_history.py   crew-only pi session-boundary/identity extension and plugin denial gate
    skill_profiles.py curated crew skill profiles: validated TOML, size cap, render and index
    profiles/       built-in skill profile TOML files (package data)
    usage.py        tokens and cost from native session files or protocol owner snapshots
  checkout/       layer 2
    captain_worktrees.py project-owned captain checkout registry, creation and launch leases
    execution.py    crew execution roots and the active project (cwd guard)
    results.py      isolated result snapshots, preview, apply and discard
    worktrees.py    isolated crew checkout identity, creation and cleanup
  lifetime.py     layer 2: managed native-writer ownership, exit receipts, terminal closure
  protocol_view.py layer 2: native Codex TUI attachment after first-turn evidence
  coordination/   layer 3
    background.py   paneless read-only crew: detached owner process, cancel, outcome
    background_state.py background run files, owner liveness and status
    crew.py         crew identities, roster queries, pane/protocol state, native events
    events.py       native CLI hook entry, hook/RPC permission decisions and hook mail delivery
    protocol.py     assignment state, crew mail and owner relay, wait polling
    protocol_owner.py detached protocol I/O, approvals and managed lifetime
  workspace/      layer 4: the Herdr workspace
    app_panel.py    personal Herdr app layout installation and per-space session bindings
    dashboard.py    plain-text crew token-usage frame and refresh loop
    herdr_app_mods/ bundled Huddle cards, Captain overview, inline terminals, tabs and Changes mods
    host_ui.py      per-host dashboard and panel strategies
    layout.py       declared tab shapes: slot order, split target, even ratios
    onboarding.py   bootstrap Herdr when captain runs outside a workspace
    panel.py        curses side panel, fixed-width renderer and selection loop
    panel_binding.py confirmed Herdr return binding and identity-checked panel return
    panel_changes.py bounded hardened-Git reads of checkout changes: file list and one file's diff
    panel_data.py   versioned panel JSON, verified desktop terminal targets and note requests
    panel_diff.py   panel diff layout: numbered rows, word emphasis, Python syntax tones, wrapping
    panel_input.py  curses mouse handling: wheel-to-arrow-key, click/double-click, SGR reports
    panel_notes.py  project-scoped generated tip pool and detached refills
    panel_state.py  read-only side-panel snapshots of session and crew state
    placement.py    recruitment defaults/sources, workspace discovery, and crew Spot
    prompts.py      keyboard selectors for agent and placement choices
    text.py         text formatting shared by the dashboard, side panel and viewers
    viewer.py       in-panel native attach and wrapped background report views
    worktree_launch.py verified captain-checkout workspace dispatch and generation re-entry
    worktree_resume.py saved checkout resume and abandoned launch generation replacement
  lifecycle/      layer 4
    captain_hook.py shared captain checkpoint hook replies for both CLI entry points
    captain_removal.py inactive and queued captain-checkout removal, idle workspace shutdown
    checkpoint.py   private captain checkpoint and summary delivery receipts
    handoff_provider.py Claude/pi transcript, summary and event strategies
    recovery.py     stored recovery digest and bounded captain recovery brief
    retention.py    pruning old sessions with no live agent or unresolved work
    retirement.py   crew retirement (including owner shutdown), worktree disposal and artifact commands
    session_handoff.py shared checkpoint saves and detached boundary summaries
  memory.py       layer 4: graph memory in four scopes, repo rulebook, literal search
  commands/       layer 5
    agents.py       crew recruitment, pane/protocol launch, controls, status and dismissal
    do.py           `captain do` Git writes and Makefile targets, `captain quiet` headless turns
    inspection.py   the `inspect` command: local file, state and Git reads
    launch.py       native captain launch, launch plan, auxiliary panes, exit cleanup
    plugins.py      plugin registry, protocol, mirror generations, launch context and denials
    profiles.py     `captain profile list|show` and `--profile` selection
    update_check.py startup PyPI update check and `captain update` owner guard
  cli.py          layer 6: argparse entry point and dispatch: launch-plan, inspect, do, quiet,
                  profile, result, plugin, worktree, crew, wait, tell, inbox, assign, ask, answer,
                  done, check, grant, model, models, focus, interrupt, session, recover, checkpoint,
                  update, init, status, dashboard, panel, panel-data, relayout, dismiss, memory
  __main__.py     layer 7: entry point for python -m captain_barbossa
tests/            unittest suite; Herdr and model sessions are mocked, a real PTY is used
docs/             user guides, the source for the website
  _internal/      plan.md (current scope), designs and research
```

Key facts:

- Herdr TUI is driven only through `herdr` subprocesses in `runtime.herdr`, which
  validates the JSON response. Never shell out to TUI Herdr elsewhere. Terminal
  host selection is in `foundation/hosts.py`; the app implementation uses bounded
  direct app/Core socket requests without auto-start. Require unique local app
  membership plus matching Core `herdr.space`/`herdr.tab` labels. Legacy records
  remain TUI; unknown endpoints never prove a writer dead. Panel and dashboard
  strategies belong to `workspace/host_ui.py`, not foundation. Both hosts rename
  the captain tab. The app opens an enabled dashboard in an unfocused tab when
  no panel opens and reads native status from saved terminal bindings, not TUI
  inventory. The app has no curses panel, splits, relayout, managed captain
  checkouts or legacy-session recruitment. App pane readiness requires Core to
  report the intended provider.
  App reads use visible plain text, never scrollback. For a non-empty Claude
  composer, a bounded observe-only Core attach checks for a dim suggestion.
  Missing or mismatched styling evidence leaves the draft protected.
- Resume in the saved local app space reattaches crew from saved records. A crew
  terminal can move if the saved endpoint and incarnation still resolve to one
  local model pane with matching Core labels. Resume from a local app terminal
  can rebind a TUI session or a session from another app space when no crew are
  live. Captain names live crew that block the move and does not reuse the old
  TUI crew server or panel. App exit uses the same unlanded-work checks as TUI.
  App protocol viewer closure requires confirmed writer shutdown and a verified
  viewer identity. Pruning applies the same age and unresolved-work rules on both
  hosts; app pruning requires saved Core evidence that the captain and any
  non-dismissed crew terminals are absent.
- With `[panel] enabled` in the app, `app_panel.py` installs a personal `captain`
  layout with Huddle cards on the left and Captain and Changes on the right.
  It clones shipped assets, checks upstream anchors and preserves edited or unowned
  files. Installing over the active Captain layout cycles through main to reload
  mods and restores pane focus. The registry binds one session per app space.
  The Captain overview shows crew rows and installed-version release notes, not a
  separate crew details screen. Verified terminals open in their existing panes
  or inline when pane-less; background crew open reports. App crew do not use
  the TUI crew server or curses viewer.
- Only a Next tip click consumes a generated note through `panel-data note`.
  `panel_notes.py` keeps the shared project pool outside the checkout and refills
  on the captain provider's cheap tier. `[panel] generated_notes = false` uses
  bundled notes without model calls. Snapshot polling never requests notes.
- Passive usage and file-count reads use `foundation/read_cache.py` under the
  state root's `read-cache/`. The bounded cache is disposable; failures fall back
  to ordinary reads, without changing assignments, receipts or checkout files.
- With `[panel] enabled` in Herdr TUI, `foundation/crew_server.py` owns a short named headless
  Herdr server in the user's registry; crew tabs stay out of the default UI.
  `crew-server.json` records ownership; crew records persist `herdr` endpoints.
  Pane IDs are server-local: crew operations use `crew.pane.herdr` or an explicit
  `runtime.herdr(endpoint=...)`. Viewers verify terminal identity on that endpoint
  and attach inside the panel pane itself (no tab). Routing follows the launch, not
  the setting: `crew_server.panel_launch` (captain.json panel plus matching server
  generation). Exit stops/deletes only an empty owned server; preserved work or
  failed cleanup retains it, and its panel, until the last safe retirement.
- Memory lives outside the checkout: project-scope memory and new sessions'
  `sessions/<id>/` under `~/.local/state/captain-barbossa/<project hash>/` (or
  `$XDG_STATE_HOME`). Sessions made earlier under `<OS temp>/captain-barbossa-<uid>/`
  are opened in place via `sessions.locate`; each id has one directory, and
  enumeration (`sessions.session_directories`), allocation and prune cover both roots.
  Session and project facts append to `memory.jsonl`; a legacy `graph.json` beside it
  is read in place, never converted, and settled assignments move from `protocol.json`
  to `assignments/ORDINAL-ID.json` in the session directory.
  `CAPTAIN_MEMORY_ROOT` overrides both roots at once. Repo scope is the exception:
  `.captain/graph.json` in the checkout, written only by an explicit
  `memory add --scope repo`, read without migration, locked from the state root.
  Its write path is deterministic, not model judgement: the relation comes from
  `memory.REPO_RELATIONS` (the single place it is defined), `--because` is required,
  ids hash the label and rows are sorted so the same facts give byte-identical bytes
  and re-adding one is a no-op, and changing one needs `--supersede`.
  `memory init` seeds it from AGENTS.md/CLAUDE.md by a fixed markdown parse (bullets
  under Rules/Key facts sections), previewing until `--apply`; it only ever adds.
- User scope is the captain's cross-project preferences in `<state root>/user/graph.json`
  with its own lock: one value per subject/relation (`--supersede`, `memory forget`),
  total size capped at write (`[memory] user_limit`). `recovery.preferences` reads it
  apart from the other scopes and `digest` puts it first, so neither a broken graph
  nor `launch.RECOVERY_CHARS` truncation hides it; `[memory] user_enabled = false`
  opts a project out. Crew can neither read nor write it.
- New sessions start without a checkpoint. `--resume` and `--session ID` reload the saved note.
  Claude reloads a recovery brief (checkpoint, preferences, open work, memory, reports)
  on clear, compact and resume; pi does so on /new and compaction. Both bind launch
  recovery from the system prompt; startup does not send a duplicate brief. Native pi /resume, /fork and /reload retain
  context, so do not save or reload checkpoints. Provider strategies own transcript,
  cheap-summary and event formats; selection, limits and persistence are shared.
  Clear/new, exit and pre-compaction save a fallback without waiting for Git or a model.
  Pre-compaction saves are silent; summaries arrive in the reload or a later prompt once.
  Captains are never asked to save a checkpoint. Hook failures
  do not block the captain. Claude binds after flushing; pi binds only accepted context.
  See [working-state checkpoints](docs/captain.md#working-state-checkpoints).
- Recruitment resolves flags/settings/session defaults through `Placement.resolve` under
  the crew metadata lock. Shipped crew agent follows the captain;
  TUI's shipped `[crew] placement = "auto"` reports `defaults.toml`. The app
  reports `Herdr app tabs` and treats `--placement pane` as a tab request unless
  a concrete direction or split target was given. `status` prints evidence only.
- Crew never stop at a native permission prompt; the captain owns grants. Hooks pass active
  incarnation grants to `approval.decide`, which stays pure. Claude crew launch with
  `--permission-mode auto`; PreToolUse (crew only, fires on every call) denies a flagged
  effect with a reason, never `ask`. PermissionRequest is total: allow when granted, else
  deny. Flagged: loss of work the assignment did not create, history/shared-ref rewrite,
  leaving the machine, boundary escape (sudo, outside checkout, protected files, captain
  state), another crew's files. The crew runs `ask`; the captain, with user
  authorization, runs `captain grant NAME --command TEXT --assignment ID`: a one-shot
  exact-command grant, consumed on first match, never inherited by handoff. Grants are a
  guard-rail, not a security boundary. Native edits with an edit grant claim unowned
  checkout paths under the allocation and protocol locks. Crew reach the captain CLI
  through the gate, limited to the protocol verbs and the exact interpreter in their
  instructions. Codex crew (above the version floor in `native/models.py`) get
  `check_for_update_on_startup=false` and four identical hooks (SessionStart, Stop,
  PreToolUse, PermissionRequest), no `approvals_reviewer`. pi's managed extension pipes a
  Claude-shaped PreToolUse to the same hook command and blocks on a deny. Grok has no hook:
  its auto mode is the whole gate, a documented gap.
  The pi extension fails closed (missing hook, timeout, non-zero exit or invalid output
  blocks); pi extension tools outside the tool map pass (known gap). Codex below the
  floor or with untrusted hooks falls back to native prompts. Owned paths authorize
  overwrite; temp is shared scratch across crew (known ceiling). Hook and captain commands always use
  the python3 sibling (`instructions.python_command`), since Codex trust hashes the literal
  command.
- Crew state is signalled by the native CLI's own hooks (Claude `--settings` hooks,
  Codex `notify`), which append JSON lines to `sessions/<id>/events/<crew>-<incarnation>.jsonl`.
  `wait` reads that file from the assignment's acknowledged offset; codex and pi panes
  are also checked for a modal. Filter Codex's title-generation turn. Claude's, supported Codex
  and pi crew's `Stop` hooks block on an unfinished assignment with no pending question.
  Codex Stop requires a verified CLI version (0.164.0+) and user hook trust; notify remains
  the fallback. Codex hook commands are identical across launches, resolving identity from
  CAPTAIN_PROJECT/SESSION/CREW/INCARNATION, so one user review per hook survives new crew.
  Never write Codex's trust store or bypass hook trust.
  A crew awaiting an answer may stop; recursive Stop calls fail open. Pi checks Stop before settling and continues once.
- `assign`/`tell`/`answer` write mail (`sessions/<id>/mail/<crew>/<id>.json`). The body
  is the captain's text alone: `protocol.render` adds the identity block at read time
  and `protocol.receipt` is the one writer of `read`.
- `crew`/`assign --verify TARGET` requires `--allow test` and stores the Makefile target
  on the assignment. `done` runs it outside the protocol lock only when the crew gate
  allows that target (today `make test`), else the receipt says NOT RUN with the reason;
  it records a receipt shown by `wait` and verification never refuses `done`.
- A provider with `hook_mail` in `capabilities.REGISTRY` (claude) gets mail from its own
  `SessionStart`/`UserPromptSubmit`/`Stop` hook as `additionalContext`, stamped only after
  the body is flushed. Its doorbell is payload-free (`pane.WAKE_LINE`) and it is never
  told to fetch mail. Everyone else gets the rendered body on the first ring; landing
  counts as delivery before `inbox`, which remains a manual re-read and receipt writer.
  A landed retry is content-free.
- A busy crew holds the ring, so mail sent mid-turn lands at the turn boundary. `done`
  receipts landed bodies and refuses with any body not yet served; Claude uses `Stop`.
  Dismissing delivered work still requires its report and unlanded checks.
- `captain do` is the write side of `captain inspect`: `commit`, `push`, `branch`,
  `switch`, `fetch`, `pull`, and `run <target>`. Not built on `inspection`'s
  hardened Git, which strips the user config, hooks and credentials a write needs;
  the captain runs operation requests directly with `do VERB`, never via crew, quiet,
  a model or a resolver. Outward-facing,
  destructive and history-rewriting actions require explicit user authorization; a
  concrete request authorizes only its stated scope. Every run appends a `{"type": "quiet", ...}` record to
  `events/captain.jsonl`, raised if it cannot be written, because work with no pane is
  reviewable only through that record.
- `crew --background` is read-only and the generated-instructions default for
  all delegated read-only work, even one bounded turn (`quiet` or foreground only on explicit request; writable work and
  unsupported requested providers never switch): a crew record with `execution:
  "background"` and no pane, running `headless.headless_argv(isolated=True)` (codex
  and pi only; claude and grok refused; quiet never passes `isolated`) under a
  detached `coordination/background.py` owner. The roster entry precedes `protocol.begin`, which runs
  under the recruiter's launch flock; claim and withdrawal are renames of one intent
  file. Recruiter and owner flocks are liveness (never a PID or a clock); the one clock
  only expires intent unclaimed past twice the startup window; a guard leads the
  native group, survives TERM and the CLI's exit, and kills the group when the
  owner's lifeline pipe closes; only the owner signals that group, before reaping the
  guard, and only after KILL.
  Exactly one outcome is written; failures, timeouts, cancels and a lost owner
  close the assignment with an `error` notice and `outcome`, never a `done`. No pane
  reads, doorbell, `tell` or `answer` for it.
- The delegation axis is judgment, not file-touching: `make test` writes nothing and
  needs no crew, while research changes no file and does.
- Settings layer bottom to top: `defaults.toml` (package data, the only place a default
  is written), `~/.captain/settings.toml`, the project's `.captain/settings.toml`, then
  CLI flags. Read a value with `config.lookup/text/flag/number` when the command needs
  it, never while `cli.parser()` is built.
- Crew use the captain checkout unless enabled checkout isolation selects a detached
  worktree. Shared writers need disjoint files; isolated results transfer owned paths only.
- Native-history cleanup is crew-incarnation-only. After authoritative writer shutdown
  it freezes usage, then targets only recorded local session identities; captain and
  unrelated histories are never candidates. Codex can recover missing-hook identity
  from bound launch evidence; unproved or ambiguous identity stays pending/partial.
  Guardian coverage is separate: incomplete coverage retries without blocking pruning
  of a completed root. Detached retries cover all ages and proven-dead current roster
  entries; unchanged failures retry at most daily after the first pass, while dismissal
  bypasses the delay. Cleanup bookkeeping does not reset retention age. A prepared launch
  or live/unproven writer is never revoked by retry. Missing exit reports may recover
  from group/carrier absence or pre-boot launch evidence plus a fresh no-carrier sweep.
  Claude UUID sidecars and recorded `/clear` sessions are owned; shared prompt recall is
  retained and listed on complete manifests, never rewritten. No broad deletion.
- Shared-checkout crew still use the generated editing contract (disjoint files,
  re-read before edit, stage only owned hunks). Nothing locks files or authorizes commits.
- Generated instructions are token-budgeted. Every added line costs context in every
  captain and crew session; prefer short rules over explanations.
- Plugins (`docs/plugins.md`) are registered only in home settings and read through
  `config.home_settings()`. Without a registration or a session `plugins` binding nothing
  imports `commands/plugins.py`; hooks read crew denials from session meta, never home settings.
- The version is defined once in `pyproject.toml` and read via `importlib.metadata`.

## Rules

- The package is on PyPI as `captain-barbossa`. Every push to `main` must bump
  `version` in `pyproject.toml` (semver); users update with
  `captain update` (`uv tool upgrade captain-barbossa`), so an unbumped push is invisible.
- Every version bump moves `CHANGELOG.md`'s Unreleased entries under a new `## [X.Y.Z] - YYYY-MM-DD` heading.
- Run the full gate before pushing:
  `uv run --locked pre-commit run --all-files --hook-stage pre-push`.
- Keep changes to the requested scope. Add a focused regression test for changed
  behavior; use temp directories outside the checkout for test state.
- A change to user-facing behavior (commands, flags, settings, defaults, output) updates its
  `docs/*.md` page in the same commit, per "Writing docs" in CONTRIBUTING.md; plans,
  designs and research go in `docs/_internal/`, which the website never publishes.
- Commits follow Conventional Commits with a subject under 72 characters. Never add
  `Co-Authored-By` or other AI attribution to commits or PRs.
- Keep Captain and generated instruction state outside the repo. The one
  exception is `.captain/`: `settings.toml` and the curated `--scope repo` graph
  (`graph.json`) are committed on purpose.
- Comments are short and only for non-obvious "why"; no banners or restating code.
- One module owns one subject, named for what it owns, not for its callers. It may
  be long, never two subjects. Check in order: (1) if another module imports one
  name from a file and wants nothing else in it, that cluster is its own module;
  (2) if two things that must be read together sit more than ~400 lines apart, the
  file is two subjects; (3) if splitting makes the halves import each other's
  internals, leave it whole. Line count is a prompt for these checks, never a limit.
- Internal imports stay acyclic, local imports included; `tests/test_modules_import_without_cycles.py`
  enforces it. Move a shared piece down instead of importing upward.
- Subpackages are dependency layers, imported downward only; the test above enforces
  the order. A new module joins the package that owns its subject; adding a package or
  changing the order is the user's decision. `__main__.py`, `cli.py` and `defaults.toml`
  stay at the root so command strings stay byte-stable (Codex trust hashes them).
  `lifetime.py`, `memory.py` and `protocol_view.py` stay at the root for persisted import and `-m` paths
  (`crew-<name>.sh` launchers, pre-0.30 hooks). Every subpackage has an empty `__init__.py`.
  Moved names get no re-export shim; every caller, test, `mock.patch` target and `-m`
  module string moves in the same commit.
- Tests: one file per behaviour, named for what it checks, never for a component or
  the product. Add to the file whose name already describes it; create
  `test_<behaviour>.py` only when none does. Each file carries its own `setUp`.

### Branching and releases

- Cut feature branches from `main`. Never commit directly to `main` or `uat`.
- Merge a feature into `uat` to publish `X.Y.Z.devN` to TestPyPI (`release.yml`,
  environment `testpypi`); no version bump is needed there.
- When it is good, merge the feature into `main` with a version bump, then tag
  `vX.Y.Z` to publish to PyPI (environment `pypi`).
- `uat` is disposable and may be reset to `main` at any time.
- Releases are tag-driven and use trusted publishing; there are no tokens.
- Use the Makefile targets where they exist: `make gate`, `make bump VERSION=x.y.z`,
  `make uat`, `make release`.
