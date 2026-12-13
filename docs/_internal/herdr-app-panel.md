# Herdr app panel data contract

Status: approved version 1.

The desktop mods draw Captain's existing panel data. Python owns session and crew
identity, assignment interpretation, host status, usage accounting, bounded report
reads, hardened Git reads, diff parsing, word emphasis and syntax tones. The API is
read-only: no receipts, assignment mutations, terminal focus or terminal attachment.
The TUI panel keeps its existing behavior.

## Invocation and envelope

Set the subprocess cwd to the project path and use the existing session selector.
There is no new project flag; session lookup uses normal cwd/CAPTAIN_PROJECT
resolution. Session-less Git requests use `checkout_identity.enclosing()` on cwd,
not the canonical project, so linked worktrees retain their own changed files.

```text
captain --session ID panel-data snapshot
captain --session ID panel-data report --crew NAME --incarnation ID
captain --session ID panel-data diff --path RELATIVE_PATH --width 100
captain --session ID panel-data terminal --crew NAME --incarnation ID
captain --session ID panel-data captain
captain panel-data changes
captain panel-data diff --path RELATIVE_PATH --width 100
```

Explicit session selection is required except for `changes` and `diff`, which use
the cwd checkout when no session is selected. Session discovery remains separate;
checkout-only requests never discover a session or inspect terminals.
The CLI returns one UTF-8 JSON object on stdout, with no progress output:

```json
{
  "schema_version": 1,
  "kind": "snapshot",
  "generated_at": 1700000000.0,
  "session_id": "session-id",
  "project_path": "/absolute/checkout",
  "ok": true,
  "data": {},
  "error": null
}
```

`project_path` is the resolved session checkout when selected, otherwise the cwd
checkout. Session-less requests return `session_id: null`.
`generated_at` is Unix seconds. All nullable fields are present; unknown numeric
values are `null`, never fabricated zeroes. Consumers must reject unsupported
schema versions, ignore additional fields, and treat unfamiliar states/tones as
unknown/plain. Breaking changes increment `schema_version`.

Operational failures return the same envelope with `ok: false`, `data: null`, and
`error: {"code": "unavailable", "message": "..."}`, with nonzero exit status.
Identity mismatch uses `identity_mismatch`; invalid selection uses
`invalid_request`. Argument-parser failures may use the CLI's existing stderr
format and nonzero exit. Partial snapshot failures remain successful with explicit
unknown fields and `git_error`; there is no silent fallback to another session.

## Snapshot

`data` contains the existing `panel_state.Snapshot` fields with JSON arrays in
place of tuples:

- `project`, `branch`: display labels.
- `title`: session title from `name.json`, or null when unnamed.
- `captain_terminal_id`: saved captain app/TUI terminal address, or null.
- `added`, `removed`, `files`: nullable Git summary counts.
- `age_s`: nullable session elapsed seconds.
- `crew`, `background`: separate groups of rows in the TUI's priority/name order.
- `cost_usd`, `tokens`: nullable known subtotals, including retired incarnations
  and the captain exactly as in the TUI.
- `cost_unknown`, `tokens_unknown`: true when some accounting is unknown; a known
  subtotal must not be displayed as a complete total when its flag is true.
- `changes`: changed-file records from `panel_changes.FileChange`, preserving
  path, added/removed counts and untracked identity.
- `git_error`: nullable display-safe explanation; empty changes with a positive
  file count means the list could not be included, not a clean checkout.
- `filtered`: false in the unfiltered API snapshot.

Each crew/background row includes the existing fields `name`, `state`, `text`
(assignment label or original task), `age_s` (state elapsed time), `model`,
`cost_usd`, `context`, `limit`, and `observed_age_s`. Add `incarnation_id`,
`assignment_id` (nullable), and `execution` (`native`, `protocol`, `background`)
so selection cannot silently follow a replacement crew incarnation. `name` and
`incarnation_id` together are the stable row identity within a session.
Each row also carries `terminal_id`, its saved app/TUI terminal address, or null
for background crew or missing/invalid bindings. Both terminal ID fields are
display-only hints for deduplicating non-Captain agents in the sidebar, never
navigation authorization. Navigation requires fresh `terminal`/`captain` checks.

State values retain the TUI vocabulary: `grant`, `asked`, `working`, `running`,
`unknown`, `idle`, `done`, plus the existing background failure states. Question,
completion and owner evidence retain precedence over native status. Missing or
unverifiable terminal evidence stays unknown. App native status comes only from
`Host.terminal_state` using saved app bindings, never TUI agent inventory. TUI
native status retains its current endpoint-batched agent-list behavior.

The mod implements display-only selection, expansion and filters. Name/task search
is case-insensitive; file search matches path. Attention matches
`asked`/`grant`/`failed`/`lost`/`unknown`; active matches `working`/`running`,
matching the TUI filter implementation. Filtering must never recalculate session
totals. Context warnings retain the TUI's 80% and 95% thresholds. An absent context limit is unknown.

Every invocation is a fresh bounded observation. Clients retain the last successful
snapshot on transport failure, visibly mark it stale, and reject late responses
from a previous selection. `observed_age_s` is nullable and not a persisted
cross-process heartbeat; a fresh CLI process cannot reconstruct previous polls.

## Background report

`report` requires the selected crew name and exact incarnation. Reject a stale
incarnation and non-background crew. Use the existing read-only viewer report
selection: retained bounded full report first, current assignment summary
fallback, then the existing no-report/running explanation. Never acknowledge mail.

`data` contains `name`, `incarnation_id`, `text`. `text` is plain Unicode report
content, not executable markup. Existing truncation notices remain in the text;
the mod uses a read-only searchable text view and does not infer completion from
whether report text exists. A selection race must not return a new incarnation's
report.

## Verified terminal

`terminal` requires the selected crew name and exact incarnation, and rejects
background or dismissed crew. Restore the saved host binding, require Herdr app,
and call `HerdrApp.checked(..., live=True)`. Missing, stale, ambiguous, or
unverifiable identity returns `identity_mismatch`, never a guessed terminal.
Recheck crew incarnation after resolving the terminal to reject selection races.

`data` contains `name`, `incarnation_id`, and `terminal`, a verified saved-binding
shape: `host`, `endpoint`, `terminal_id`, `space`, `tab`, `pane`, `incarnation`
(Core `{pid, created_ms}`), and `app_socket`. Placement is the newly verified
placement, which may differ from the originally saved tab/pane. No focus or
attachment occurs. The mod focuses the existing tab only after this fresh check,
discarding late results for a prior selection. Verification is point-in-time,
not a lease.

`captain` requires a session but no crew selection. It returns `data: {terminal}`
with the same verified terminal shape and live app checks. The launch generation
and host binding must remain unchanged, and the launch binding must match the
session binding. Missing or changing evidence returns `identity_mismatch`. Use
this fresh target when the thread row returns to the captain; never guess a tab.

## Changes

`changes` returns `project`, `branch`, `added`, `removed`, `files`, `changes`, and
`git_error` with the same meaning and hardened Git bounds as the snapshot. It
accepts an optional session; without one it reads only the cwd checkout. Partial
Git failures retain null counts and `git_error`, not fabricated clean status.

## Diff

`--path` selects an exact currently listed changed-file path. The server determines
tracked/untracked identity from the current change list rather than trusting a
client flag. Reject absolute paths, traversal and paths absent from that list using
the existing hardened Git reader. `--width` is a required integer in 20..500 text
cells; the mod derives it from its monospace viewport and reloads after resizing.

`data` contains `path`, `width`, `truncated` and `rows`. Read through
`panel_state.diff` (or its checkout-only `project_diff` reader without a session),
parse through `panel_diff.parse`, and lay out through
`panel_diff.rows`. A row is serialized directly as:

```json
{
  "kind": "+",
  "spans": [["12 + ", "gutter"], ["return", "keyword"], [" value", "word"]]
}
```

Line numbers and +/- markers are already present in gutter spans; wrapped
continuations have blank gutters. Row kinds are `@`, ` `, `+`, `-`.
Tones are `gutter`, `hunk`, `code`, `word`, `comment`, `string`, `keyword`,
`number`, `call`. Preserve span order and whitespace. `word` marks changed-word
emphasis; the row kind supplies the added/removed background. Python owns all
wrapping and syntax decisions. Binary/no-text-change/truncation notes are emitted
by the same parser as the TUI; do not parse raw unified diffs in JavaScript.

## Verification and integration

Add focused tests for version/envelope serialization, null/partial accounting,
stable crew identity, report incarnation rejection and bounds, changed-path
validation, diff span parity, terminal verification and incarnation races, and app
saved-binding status with no TUI query.
Run `make test` and retain existing TUI snapshot/rendering regressions.

CLI dispatch lives in `cli.py`; JSON assembly lives in `workspace/panel_data.py`;
host-aware observations and additive row identities live in
`workspace/panel_state.py`. Public CLI documentation must be updated before the
feature ships. Installation, app-space session discovery, mod assets and verified
live-terminal navigation are outside this contract's implementation scope.
