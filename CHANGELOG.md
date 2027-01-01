# Changelog

All notable changes to Captain Barbossa. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). Newest first.

## [Unreleased]

## [0.66.1] - 2027-01-02

### Fixed

- In the Herdr app, Claude crews can start with a dim example prompt, even in a narrow
  pane. Typing the same text still holds delivery until you clear or submit the draft.

## [0.66.0] - 2026-12-27

### Added

- `captain checkpoint` saves a private working-state note. `captain --resume` and
  `captain --session ID` load it into the new chat, and `captain recover` shows it
  with its age. New sessions start without one.
- Claude and pi captains save a short note on Claude `/clear`, pi `/new`, exit and
  compaction. A background call to the provider's cheap model then rewrites it from
  up to 12,000 characters of recent chat, without adding a captain turn.
- After Claude `/clear`, compaction or `/resume`, and pi `/new` or compaction, the
  captain gets the note and session state again. After `/clear` or `/new` it also
  gets the previous chat's transcript path.

### Fixed

- `captain wait` no longer reports live Herdr app crew as gone; an unreported Core provider stays unknown.
- `captain quiet` and background crew show pi output tokens, not total tokens, in the cost note.
- A malformed headless result, or a Codex failure after completion, is reported as a failed turn.

## [0.65.0] - 2026-12-27

### Changed

- The Herdr desktop **Agents** sidebar now shows compact session cards instead
  of crew tiles. Crew activity affects priority, and a finished captain shows
  **Done**. Click an amber alert to open
  that crew or the working and done counts to jump to the session's Captain
  panel. A lighter border marks the current session, even with crew open
  inline. Hover over a card for the model and branch or over a **+N** alert
  to see who else needs you and why.

## [0.64.7] - 2026-12-26

### Changed

- User docs now recommend the Herdr desktop app first and describe Herdr TUI as the
  alternative. They mark TUI-only commands, correct the Codex aliases, app crew
  placement and linked-worktree reads, and describe 0.64.6 crew cleanup.

## [0.64.6] - 2026-12-25

### Fixed

- Detached native-history retries now run at every session age, including stopped
  writers left in the current roster, without delaying captain startup. Lost exit
  reports recover only with positive process-absence or previous-boot evidence plus
  a successful no-carrier sweep. Unchanged failed cleanup retries are limited to once
  a day after the first attempt; explicit dismissal still retries immediately.
  Cleanup bookkeeping no longer restarts the seven-day retention clock.
  macOS zombie-only group permission errors now poll until absence or the shutdown
  deadline, never treating EPERM as death or signalling after guard reaping.
- Claude cleanup removes recorded UUID sidecars and newly recorded `/clear`
  sessions; missing hooks recover only already-owned Claude/pi UUIDs. Shared Claude
  prompt-history lines remain explicitly reported residue, not a pruning blocker.
  Missing transcript directories are idempotent; replaced roots remain protected.
- Grok native deletion settles its recorded local session after verified shutdown,
  including nonzero exits, instead of remaining permanently partial after success.

### Removed

- The pi captain no longer lists background crew above the editor; the side panel
  and `captain status` show them.

## [0.64.5] - 2026-12-25

### Fixed

- Publishes the 0.64.4 startup fix. 0.64.4 was tagged but never reached PyPI because
  its release tests failed.

## [0.64.4] - 2026-12-25

### Fixed

- Captain startup now runs old-session pruning and native-history retries in a
  detached one-shot worker rather than waiting for cleanup. Concurrent passes
  coalesce, resumes mark sessions active before pruning, and repeated dismissal
  reports in-progress cleanup instead of waiting. A bounded project-state log
  records cleanup results and errors.

## [0.64.3] - 2026-12-25

### Fixed

- Codex crew history cleanup recovers verified identities when hooks were missed,
  includes guardian reviews only with recorded crew-parent proof, and accepts a
  lost owner's absent managed group plus absent incarnation carriers as native
  shutdown evidence.
  Repeating dismissal and age-eligible pruning retry retained incarnations,
  including older successful cleanups that did not cover guardians. Captain
  history stays protected; unproved or ambiguous root identity remains pending.
  Incomplete scans and event/protocol evidence failures do not prevent deletion of
  an already observed, unambiguous root. Guardian coverage is separate from root
  completion and never blocks pruning or downgrades completed manifests. Malformed
  events and unusable rollouts are skipped; missing recorded guardians count as
  gone after a complete scan. Scans and deletes no longer hold the shared hook
  history lock, concurrent cleanups serialize per incarnation, and guardian
  deletes have a 30-second total budget. Coverage retries do not repeat deletion.

## [0.64.2] - 2026-12-16

### Fixed

- Session resume, crew history cleanup, and crew-created file tracking survive
  a reboot that changes the checkout volume's device number.

## [0.64.1] - 2026-12-14

### Fixed

- Huddle cards outside a Git repository show only the captain model instead of
  a `-` branch placeholder.

## [0.64.0] - 2026-12-14

### Added

- Initial local Herdr desktop app support: detect an existing app terminal, start
  a new captain session, recruit foreground crew in unfocused tabs, and route
  screen reads, input, focus and managed closure through a host strategy. TUI
  behavior remains available through its own implementation.
- The Herdr desktop app installs a personal `captain` layout at launch when
  `[panel] enabled` is true. Huddle cards group crew under captains; the Captain
  tab shows a crew overview, background reports and installed-version release
  notes. Verified pane-less crew terminals open inline. The separate crew details
  screen is removed. Changes shows checkout diffs and a commit action.
- Installing over the active Captain layout reloads its mods and restores pane
  focus while preserving edited or unowned assets.
- Empty Captain overviews show bundled concepts and tips. Only a Next tip click
  requests a generated note. Refills use the captain provider's cheap tier;
  `[panel] generated_notes = false` disables model calls.
- Passive panel reads cache usage and file counts outside the checkout. The
  disposable cache falls back to ordinary reads on failure.
- The manual `panel` command, splits, relayout, remote spaces, managed captain
  checkouts and recruitment from legacy temp-root sessions are unsupported in
  the desktop app.
- Resume Herdr desktop app sessions in the same local space with the picker,
  `--resume NAME_OR_ID`, or `--session ID`. Existing crew reattach from saved
  records. Crew whose terminals are confirmed gone can be dismissed.
- Move a saved Herdr TUI session or a session from another app space to the
  current app terminal with the picker, `--resume NAME_OR_ID`, or `--session ID`.
  Captain names any live crew that block the move and does not reuse the old TUI
  crew server or panel.
- The Herdr desktop app names the captain tab **Captain Barbossa**, opens an
  enabled dashboard in its own tab when no panel opens, and reads live native
  status from the saved Core terminals. `--placement pane` falls back to a tab when no concrete split
  is requested. Pane-transport startup checks Core's reported provider and gives
  app-specific recovery steps when startup fails. Moved crew tabs reattach when
  Captain can verify their terminal identity. Retirement closes verified protocol
  viewers after writer shutdown. Exit uses the TUI unlanded-work checks, and
  pruning uses the same age and unresolved-work rules with saved Core evidence.

## [0.63.0] - 2026-12-11

### Added

- Built-in `overengineering-review` skill profile for evidence-backed,
  behavior-preserving simplifications in changes, plans and codebases, inspired by
  ponytail, pstack and Matt Pocock's skills (MIT).
- Built-in `code-review` skill profile for evidence-backed, ranked defect findings,
  adapted from Matt Pocock's skills and Lauren Tan's pstack (MIT).

### Fixed

- Captain launch and `captain profile list` warn and skip built-in profiles that
  exceed `[profiles] max_bytes` instead of failing.

### Removed

- **Breaking:** The `sources` field in skill profiles. Remove it from personal
  profiles to keep them valid.

### Security

- Generated `python -m captain_barbossa` launches (hooks, captain commands,
  protocol and background owners, auxiliary panes) run with `-P`, so a module
  planted in the checkout can no longer shadow captain code. Codex users review
  and trust the changed hook command once.
- pi crew gate: path-qualified writers (`/bin/cp`, `/usr/bin/tee`, `/bin/mv`) get
  the verdict of their plain forms, `<>` counts as a write redirect, and
  `install`, `patch` and `perl -i` are denied. Commands the gate cannot classify
  and unmapped pi extension tools run only with a `test` grant, and a silent or
  failed hook blocks the call. Path-qualified system reads and
  `.venv/bin/python -m unittest|pytest` use the existing read and test grants.

## [0.62.1] - 2026-12-11

## [0.62.0] - 2026-12-11

### Fixed

- Resume and start no longer fail with "Memory read exceeds 65536 bytes." when a captain
  checkout record grows: a blocked removal stores a count and the first 25 ignored
  entries, grouped by directory such as `.venv/`; an oversized record is compacted on
  its next write; start and resume skip an unreadable record with a warning naming it,
  and `worktree list` reports it under `unreadable`.
- State read errors name the file, and FIFOs, symlinks and other non-regular state or
  lock files are refused without blocking.
- Session and project memory append to `memory.jsonl`; `recover` and `memory show` read
  only the newest entries; existing `graph.json` files stay in place and are still read.
- Settled assignments move from `protocol.json` to `assignments/` in the session
  directory, so the live file stays small, and the side panel and report viewer keep
  working on large sessions.
- An unreadable `pi-session.json` gives `resume-unavailable` with the reason, and a
  memory write failure at launch only warns.

## [0.61.0] - 2026-12-09

Summary: Skill profiles give crew a curated rule set, starting with a writing profile.

### Added

- Skill profiles: `--profile NAME` on `crew`, `crew --background` and `quiet` adds a
  curated rule set to the worker's instructions. The bundled `writing` profile adapts
  rules from pstack (MIT), with the notice in `THIRD_PARTY_NOTICES.md`.
- `captain profile list` and `captain profile show NAME`. The captain's instructions
  list each profile's `use_when`; it picks a fitting one and uses any the user names.
- Personal profiles in `~/.captain/profiles/NAME.toml`, and `[profiles] max_bytes`
  (4096) as the size cap on a rendered profile. See `docs/profiles.md`.

### Removed

- Recruitment presets (`[profiles.NAME]` settings tables). `--profile` now selects a
  skill profile, and a name that matches an old preset fails with a message saying so.
  Pass `--agent`, `--model`, `--background`, `--checkout` and `--placement` directly.

## [0.60.0] - 2026-12-08

### Changed

- The captain splits writable work across as many parallel writer crew as it cleanly
  divides into, one per cluster of files that change together.

### Fixed

- The side panel lists untracked files, counts their lines in the totals and opens them
  as an all-added diff; its header reads "Changes vs HEAD".
- Hardened Git reads honor `.git/info/exclude`, so locally ignored files stay hidden.

## [0.59.0] - 2026-12-08

### Added

- `captain --worktree NAME` starts a captain on a new branch in its own checkout and
  Herdr workspace, with `--base REF` and `--worktree-path PATH`.
- `captain worktree list` shows captain checkouts; `captain worktree remove NAME`
  removes a registered checkout safely and keeps its branch. From inside the checkout,
  removal is queued and runs when the captain exits.
- `--resume` reuses or recreates the saved captain worktree workspace and refuses a
  missing or replaced checkout.

### Changed

- A session started in a linked worktree binds that checkout. The side panel, shared
  crew, approvals, `done`, dismissal, exit cleanup, `inspect`, `do`, `quiet`, pi RPC
  cwd, settings and repo memory follow it, while coordination stays with main's project.
- `recover` reports checkout registrations and removal state.

### Fixed

- The side panel no longer asks to re-confirm the return binding, or refuses crew attach,
  when the binding was installed under an equivalent `python`/`python3` interpreter path.

## [0.58.2] - 2026-12-06

### Fixed

- Read Git safely in repositories that set `worktreeConfig`; tighter report commit claims.

## [0.58.1] - 2026-12-06

### Fixed

- Close permission, cleanup and delivery gaps in crew handling.

## [0.58.0] - 2026-12-05

### Added

- Side panel shows honest status, filters and help.

### Fixed

- Git is read safely in any ordinary repository.

## [0.57.0] - 2026-12-05

### Added

- Opt-in crew side panel, with a diff view of tracked changes.

### Fixed

- Side panel lifecycle, routing and reads hardened; focus and split help text corrected.

## [0.56.4] - 2026-12-01

Includes the untagged 0.56.3 release.

### Fixed

- Codex attachment waits stop after owner loss; pi crew are nudged to file `done`
  before settling.
- Claimed files are protected from `git discard`; compound Git commands judged by
  their subcommand; invalid bytes in command output replaced.
- Timed-out native and worktree process groups are reaped; owner locks are retried
  when liveness probes hold them.
- Mail is retained when owner evidence is unreadable; plugin registration layouts
  that are unsupported are reported.

### Changed

- Hook and protocol state reads are bounded and skip unchanged checkpoints.

## [0.56.2] - 2026-11-30

### Changed

- Website rebuilds when the install script changes.

## [0.56.1] - 2026-11-30

### Added

- A curl installer that bootstraps uv.

## [0.56.0] - 2026-11-30

### Changed

- `docs/` is the single source for the website.

## [0.55.0] - 2026-11-30

### Changed

- Package split into layered subpackages with a documented, enforced import order.

## [0.54.0] - 2026-11-30

### Added

- Configurable startup context allowances for plugins.

## [0.53.0] - 2026-11-30

### Added

- Crew can be driven through a protocol owner for Codex and pi, with live Codex TUI
  attachment.

### Fixed

- Protocol crew after-done access, fallback and dismissal.

## [0.52.1] - 2026-11-29

### Fixed

- Crew recovery and result application hardened.

## [0.52.0] - 2026-11-29

### Fixed

- Blocked and dead crew are reported; idle deliveries are dropped.

## [0.51.0] - 2026-11-24

### Added

- `captain crew` can run without native permission prompts.

### Fixed

- Codex sandbox retry and the Codex 0.172 model picker.

## [0.50.1] - 2026-11-23

### Fixed

- Tests no longer depend on the developer's environment.

## [0.50.0] - 2026-11-23

### Added

- Self-dismissal, layout repack, `dismiss --force`, more crew names.
- Plugin system: registered plugins with mirrored context injected at launch.
- Home settings layer for cross-project configuration.

### Fixed

- Busy crew waits read the visible screen when history is blocked.
- Plugin commands denied through quoting, case and glob variants; plugin output bounded.

## [0.49.1] - 2026-11-14

### Fixed

- Lost-owner sweep on Linux; memory reads on Python 3.14.

## [0.49.0] - 2026-11-14

### Added

- Crew `done` is verified against a make target; Codex Stop hook keeps crew working
  until the assignment is finished.

### Changed

- Safer crew teardown.

## [0.48.0] - 2026-10-30

### Added

- User-scope memory for cross-project captain preferences.

## [0.47.2] - 2026-10-26

### Fixed

- Spacing between resume picker rows.

## [0.47.1] - 2026-10-26

### Fixed

- Resume picker uses compact, aligned metadata.

## [0.47.0] - 2026-10-26

### Added

- Resume restores memory; resume picker restyled.

## [0.46.1] - 2026-10-26

### Fixed

- Resume picker has no cursor and matches Claude Code's style.

## [0.46.0] - 2026-10-25

### Added

- Searchable, title-first resume picker.

## [0.45.1] - 2026-10-25

### Fixed

- Approval tests no longer depend on macOS symlink layout.

## [0.45.0] - 2026-10-25

### Added

- Self-titled sessions with `--resume` and `--rename` flags.

### Fixed

- Renames no longer count as session activity.

## [0.44.0] - 2026-10-25

### Changed

- Simpler operation routing, memory queries and settings.

### Fixed

- `git -C` in a checkout is allowed; unverifiable inline shell is denied.
- Crew roots validated and directory replacements transferred safely.
- Background claims cancelled before launch are released; native event polling is
  bounded; cleared approvals are not shown again.
- Pushes are bounded; recruitment and resume simplified.

## [0.43.0] - 2026-10-25

### Added

- Pane-free pi RPC launch plans.

## [0.42.2] - 2026-10-25

### Fixed

- Audit findings resolved; stuck crew dismissal fixed.

## [0.42.1] - 2026-10-25

### Fixed

- `session` resume list scoped to the current project.

## [0.42.0] - 2026-10-25

### Added

- `session` resume and rename commands.

## [0.41.3] - 2026-10-24

### Fixed

- Crew may touch paths outside the checkout when granted; dead-workspace dismissal.

## [0.41.2] - 2026-10-17

### Fixed

- Crew approval and lifecycle boundaries hardened.

## [0.41.1] - 2026-10-17

### Fixed

- Supervision coverage preserved through reloads.

## [0.41.0] - 2026-10-17

### Changed

- Read-only crew work defaults to background; pi background jobs appear in its UI.

## [0.40.3] - 2026-10-15

### Changed

- Crew isolation is disabled by default.

## [0.40.2] - 2026-10-15

### Fixed

- Linux process credentials and zombie groups handled; deleted cwd inspected.

## [0.40.1] - 2026-10-15

### Fixed

- Native config preserved in crew isolation; native history safety hardened.

## [0.40.0] - 2026-10-15

### Added

- Crew isolated in worktrees, with native history cleanup.

## [0.39.0] - 2026-10-14

### Added

- Recruitment profiles (explicit presets with flag precedence).

### Fixed

- Pi background waits.

## [0.38.0] - 2026-10-14

### Added

- Durable read-only background crew (`crew --background`).

## [0.37.2] - 2026-10-13

### Fixed

- Crew mail delivered promptly; false approval flags removed.

## [0.37.1] - 2026-10-13

### Fixed

- Crew no longer prompted for reads or protocol verbs.

## [0.37.0] - 2026-10-13

### Added

- `captain recover` prints a startup and compaction digest.
- `wait` collects fleet deliveries with full report text.

## [0.36.1] - 2026-10-13

### Fixed

- Approval prompts report the command and reason.

## [0.36.0] - 2026-10-13

### Fixed

- Crew no longer prompted for reads or unclassified commands.
- `wait` reports every crew approval prompt, not only the first.

## [0.35.0] - 2026-10-12

### Added

- `code-review` skill.

### Fixed

- Mail receipts cover only the messages actually rendered.
- Shell operand paths resolved for approval; basename trust removed.

## [0.34.1] - 2026-10-11

### Fixed

- Recruit naming test no longer depends on PATH.

## [0.34.0] - 2026-10-11

### Added

- Crew tool calls gated on assignment grants; `do` resolves operation intent from rules.

### Fixed

- Placement panes evened in whole cells and never resized on refusal.
- Crew state reported from evidence, with source and detail.
- Protocol reason codes added.

## [0.33.1] - 2026-10-11

### Fixed

- Crew mail bounced only after the pane closes.

### Changed

- Documentation corrected for crew defaults, model ids and mail ring; `do` and `quiet`
  documented.

## [0.33.0] - 2026-10-10

### Fixed

- pi model tiers ranked by family, not catalog position.

## [0.32.0] - 2026-10-10

### Changed

- Settings topped up and the model catalog refreshed.

## [0.31.0] - 2026-10-10

Includes the untagged 0.30.3 documentation correction (default wait timeout 86400s).

### Changed

- Tab ratios are even and free panes are released on captain exit.

## [0.30.2] - 2026-10-05

### Fixed

- Native hooks run through a stable entry point.

## [0.30.1] - 2026-10-04

### Fixed

- Test fixtures use an explicit initial branch.

## [0.30.0] - 2026-10-04

### Fixed

- A submitted wake line no longer reads as a draft; a Claude crew's model switches
  for the session only; a landed doorbell that started no turn is retried.
- Assignment inherits owned paths and actions across a handoff.

## [0.29.0] - 2026-10-04

### Added

- `captain quiet`: a headless turn with no pane, across providers.

### Fixed

- Crew doorbells ring a painting pane and prove a turn started.
- `inspect` no longer walks dependency directories.
- Quiet turns let every provider read and relay turns with no answer.

## [0.28.0] - 2026-10-04

### Added

- `captain do`: deterministic Git and Makefile work with no crew.
- `captain interrupt`, a lifecycle channel beside mail.

### Changed

- Crew mail is delivered through the crew's own hook (breaking for older mail flow).

### Fixed

- A stale crew is unwedged and a repeated approval is no longer prompted.

## [0.27.1] - 2026-10-02

### Fixed

- Held mail no longer wedges the doorbell or dismissal.
- Dashboard keeps retired usage when a crew name is reused.

## [0.27.0] - 2026-09-30

### Fixed

- A dismissed crew name returns to the pool automatically.

## [0.26.1] - 2026-09-29

### Fixed

- The assignment is on the first doorbell.

## [0.26.0] - 2026-09-28

### Added

- Grok as a native captain and crew CLI.

## [0.25.0] - 2026-09-28

### Added

- `captain update` upgrades the installed tool.

## [0.24.1] - 2026-09-28

### Fixed

- Held doorbells are pumped on captain activity, not only in `wait`.

## [0.24.0] - 2026-09-28

### Changed

- A crew's Stop hook blocks until its mail and report land.

## [0.23.0] - 2026-09-28

### Changed

- Crew mail delivery is proven; keystroke-era guards removed (breaking).

## [0.22.1] - 2026-09-27

### Fixed

- Mail lifecycle closes out for `done`, dismiss and `wait`.

## [0.22.0] - 2026-09-27

### Changed

- Crew messages are delivered as mail, not keystrokes; the captain is woken only by
  real crew signals.

## [0.21.1] - 2026-09-26

### Fixed

- Inspection tolerates Git metadata that disappears mid-read.

## [0.21.0] - 2026-09-26

### Added

- Assignment protocol: `assign`, `tell`, `answer`, `inbox` and `done`.

## [0.20.2] - 2026-09-21

### Fixed

- Codex submit and signals repaired; crew role launches guarded.

## [0.20.1] - 2026-09-20

### Fixed

- Test suite isolated from real captain memory roots.

## [0.20.0] - 2026-09-20

### Added

- Committed repo memory scope (`.captain/graph.json`), seeded from the rulebook.

### Fixed

- Crew panes sized evenly in a declared tab shape.

## [0.19.0] - 2026-09-20

### Added

- `.captain/settings.toml` project settings over shipped defaults; declared tab shapes
  for placement.

### Changed

- Placement follows pane geometry, not pane counts.

## [0.18.0] - 2026-09-20

### Added

- Crew token-usage dashboard pane.

### Fixed

- Codex models retiered to its five current picker choices.

## [0.17.1] - 2026-09-19

### Fixed

- A task starting with `-` is guarded before submit; memory log and lock directory
  permissions hardened; onboarding passes the launcher path without shell text.

## [0.17.0] - 2026-09-19

### Added

- Outside Herdr, captain bootstraps a Herdr workspace.

## [0.16.1] - 2026-09-16

### Changed

- Captain's recruit rule clarified and hardened.

## [0.16.0] - 2026-09-16

### Added

- Startup PyPI update check.

## [0.15.3] - 2026-09-14

### Fixed

- Context no longer bleeds between crew sessions.

## [0.15.2] - 2026-09-14

### Added

- pi provider integration, with a cheap default crew model and pi captain `wait`.

## [0.15.1] - 2026-09-13

### Changed

- Internal split of crew, pane and placement logic. No user-facing change.

## [0.15.0] - 2026-09-13

### Added

- `captain session` command; tab labels show all crew occupants; captain tab holds at
  most two crew and fills crew tabs.

## [0.14.0] - 2026-09-13

### Added

- `captain tell` and `captain status` for crew.

## [0.13.2] - 2026-09-13

### Changed

- Makefile for checks, builds and releases; install and release docs.

## [0.13.1] - 2026-09-13

### Changed

- Release process only: uat builds publish to TestPyPI. No user-facing change.

## [0.13.0] - 2026-09-13

First tagged release.

### Added

- Crew recruited into Herdr panes with one-word Pirates of the Caribbean names, with
  automatic or chosen placement (horizontal and vertical splits), per-crew model
  selection with tiers, `wait`, `dismiss` and `focus`.
- Shared-checkout editing contract in agent instructions; `--version` flag.

### Changed

- Smaller agent instructions and memory output to reduce tokens (breaking).

### Fixed

- Crew launch, naming and reports; dismissed names return to the pool; session prune
  keyed on terminal identity; memory snapshot race and project crowd-out.
