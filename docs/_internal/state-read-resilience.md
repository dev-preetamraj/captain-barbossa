# State reads that never block start or resume

Status: plan, no code.

## Goal

An oversized or unreadable state file must never block `captain`, `captain --resume` or `captain --session ID`.
A command reads only the files and fields it needs, when it needs them.
A bound against hostile files stays (CODING_STANDARDS.md B-4), but crossing it costs the one record, not the command.
Where a skipped file could hide a safety fact, the command proves the fact another way or fails naming the path.

## Trigger

`captain-checkouts/<id>.json` grew to 763 KB.
`captain_removal._contents` (lifecycle/captain_removal.py:126-129) puts `repr()` of every ignored path (9786 `.venv` files) in the error, which line 287 stores as `removal_error`.
Line 249 stores the same full list as `removal_ignored`.
`failure_reason` is also uncapped: captain_worktrees.py:198, worktree_launch.py:31 and `failed()` at worktree_launch.py:272.
`captain_worktrees.read` (captain_worktrees.py:26) caps each record at 65536 bytes and raises.
`inventory()` (captain_worktrees.py:40-43) reads every record, so one bad file fails every launch at launch.py:415.
`store.read_json` (foundation/store.py:170,174) raises "Memory read exceeds N bytes." with no path, and the user cannot tell which file to look at.

Real sizes on this machine: session `protocol.json` up to 1.28 MB, session `graph.json` up to 390 KB, project `graph.json` 282 KB, `session.json` up to 53 KB, checkout records now under 2 KB.

## Reads on the start and resume path

| Read (file:line) | File | Cap | Growth bound | Failure today | Plan |
|---|---|---|---|---|---|
| sessions.py:101 `all_sessions`, :129, :137 | every session.json, name.json | none | roster only | soft, but a FIFO hangs | non-blocking open, below |
| cli.py:450 `resume_target` | all checkout records | 64 KiB each | none | hard | skip unreadable, warn |
| cli.py:662, sessions.py:190 `read_session` | own session.json | none | roster only | hard | keep hard, path named |
| worktree_resume.py:66 | own checkout record | 64 KiB | none | hard | keep hard, bounded at write |
| worktree_resume.py:67, :80 | own session.json, captain.json | none | small | hard | keep hard |
| launch.py:399 `_managed_checkout` (launch-plan) | all checkout records | 64 KiB each | none | hard | proof-or-fail, below |
| launch.py:415 reserved-session guard | all checkout records | 64 KiB each | none | hard | proof-or-fail, below |
| launch.py:421 | own checkout record | 64 KiB | none | hard | keep hard, bounded at write |
| launch.py:279 `launch_plan` | pi-session.json | none | small | hard | soft: resume-unavailable |
| sessions.py:326 `session()`, :284 `crew_meta` (launch.py:214) | own session.json | none | roster only | hard | keep hard |
| sessions.py:223 `backfill_terminal_id` | captain.json | none | small | soft | keep |
| retention.py:53, :68-69, :94 `prune_sessions` | old sessions' captain.json, session.json, checkout records, protocol.json | 64 KiB for records, else none | protocol.json none | soft, session kept | keep kept-on-doubt |
| recovery.py:39 `checkout_summary` | own checkout record | 64 KiB | none | soft | keep |
| recovery.py:94 `session_digest` | protocol.json | none | none | soft, whole digest "unavailable" | live file plus newest 25 archive files, below |
| recovery.py:102-106, lifetime.py:49,83 | session.json, lifetimes/*.json | 1 MiB | bounded fields | soft, whole digest | keep |
| recovery.py:133 `read_scoped_graphs` (memory.py:556) | project, session, repo graph.json | none | none | soft per scope | newest log rows for session and project, limited returned rows for repo, below |
| launch.py:236 `add_memory` (memory.py:114) | session graph.json | none | none | hard | soft, warn; append only, below |
| crew_server.py:41 `launch_record` | captain.json | 64 KiB | small | soft | keep |
| crew_server.py:25 via `start()` :104 | crew-server.json | 4 KiB | fixed fields | hard | keep hard, path named |
| worktree_launch.py:162,177,184,232,252 | own checkout record | 64 KiB | none | hard | keep hard, bounded at write |

Event logs already use offset reads (native/eventlog.py:88 `read_events`, `MAX_EVENT_BYTES`) and need no change.

## Fail-soft policy

Warn and continue when the file is not this command's subject and no safety decision depends on it.
The warning goes to stderr as `captain: skipped unreadable <path>: <reason>`, matching launch.py's existing `captain: no dashboard pane:` line.
Lower layers return the unreadable paths; `commands/` and `cli.py` print them.
Keep on doubt for retention: an unreadable file still proves nothing is safe to prune.
Fail hard, naming the path, when the file is the command's own subject: own session.json, own checkout record, own crew-server.json.
Fail hard, naming the path, when a skipped record could hide a safety fact that cannot be proven otherwise.

## Changes by file

### foundation/store.py

Lines 170 and 174: raise `Cannot read memory at {path}: not a regular file.` and `Cannot read memory at {path}: larger than {max_bytes} bytes.`.
Every capped read on every path then names its file, with no caller change.
`read_json` opens with `O_NONBLOCK | O_NOFOLLOW` and checks `fstat` for a regular file on every read, capped or not, so a FIFO `session.json` or `name.json` (sessions.py:101, :129) cannot hang enumeration.

### checkout/captain_worktrees.py

Add `TEXT_LIMIT = 2000` characters and `IGNORED_LIMIT = 25` paths of at most 200 characters each.
Add `publish(project, record)`: clip `failure_reason`, `removal_error` and `removal_state`, keep the first `IGNORED_LIMIT` of `removal_ignored`, record the rest as `removal_ignored_omitted`, then `durable()`.
This follows the `recovery.LIMIT` first-N-plus-omitted pattern; recovery is layer 4, so the constant lives here.
Worst case is about 10 KB, well under the 64 KiB read cap, so the cap stays.
Route every record write through it: lines 88 (`update`), 185, 199, 201 (`create`), captain_removal.py:27, worktree_resume.py:97.
Delete `captain_removal._publish`; its 10 callers call `captain_worktrees.publish`.
`read()` (line 26): on a record over 64 KiB, re-read once with a legacy bound of 4 MiB and return it compacted in memory.
The next locked `update()` or `publish()` persists the compact form.
`read()` must not take `registry.lock` itself, because `update()` already holds that flock and a second open would deadlock.
`inventory()` (lines 40-43) returns `(records, unreadable)`, where `unreadable` lists `(path, reason)` for records `read()` refused.
`create()` (lines 152-153) uses the same scan.
With the default location, skip unreadable records and warn: the new path embeds a fresh uuid, `_destination` checks occupancy, and lines 160-164 check the branch in Git.
With an explicit `--worktree-path`, fail naming the unreadable paths.

### commands/launch.py

Lines 399 and 415: skip unreadable records when the launch root is the main project checkout.
That is safe because `_destination` (captain_worktrees.py:114) never registers a path inside or above the project.
From any other root, fail with `Cannot verify this checkout is not reserved: <path>: <reason>.`.
Print the skipped paths as warnings.
Line 236: catch `CaptainError` and `OSError` around `add_memory`, because `add_memory` only appends, warn naming the graph, and continue; the row only records which provider ran.
Line 279: treat an unreadable pi-session.json as no identity, so `launch_plan` returns its existing `resume-unavailable` error with the reason appended.

### cli.py

Line 450: search the pending lookup among readable records only.
If none matches and some were unreadable, re-raise the original error with the unreadable paths added.
Line 691 (`worktree list`): print `"unreadable": [{"path", "reason"}]` beside `captain`.

### lifecycle/retention.py

Line 69: `records, unreadable = inventory(...)`; return `True` when `unreadable` is non-empty.
This keeps today's behaviour, where the raise already kept the session.

### lifecycle/captain_removal.py

`find()` (lines 16-24): an exact id match uses that file and ignores other unreadable records.
A branch match with any unreadable record fails naming the paths, because the unreadable one may hold the same branch.
`_contents()` line 123: add `--directory` to `ls-files`, so a wholly ignored directory is one entry such as `.venv/`.
`_contents()` (lines 126-129): the error states the entry count and the first `IGNORED_LIMIT` entries, then `and N more`.
Line 249 stores the full list; `publish()` bounds it.

### workspace/worktree_resume.py

Lines 87-96: also clear `removal_ignored` and `removal_ignored_omitted`, as `removal_error` already is.

### workspace/worktree_launch.py

Lines 31 and 272 need no change of their own; `update()` now bounds `failure_reason`.

## Partial and latest reads

Checkout records need no partial read once writes are bounded.
A JSON document cannot be parsed partially, and prefix parsing would depend on key order, so it is rejected.
Instead settled assignments leave `protocol.json` as one file each, and new session and project facts append to a JSON Lines log read newest first before the unchanged legacy graph.
Repo memory `.captain/graph.json` keeps its format and bytes unchanged.
User memory keeps `user/graph.json`, already bounded by its write cap.

### What grows

`protocol.json` keeps every assignment forever: the 1.28 MB session holds 130 assignments, all `done`, and `active` names 7.
Of its bytes, `notices` take 348 KB, `report` 308 KB, `messages` 273 KB and `original_task` 198 KB.
The session and project memory logs gain one fact line per `add_memory`, which appends under the existing graph lock without reading or rewriting `graph.json`.
The session memory log gains rows on every launch, recruit, model change, interrupt and dismissal (launch.py:236, agents.py:197-214, 350, 393, 622, 753-755, 1264-1289).
User memory cannot grow past `[memory] user_limit` (default 4000 characters, below 16000), checked at write (memory.py:482-489).

### What each reader needs

| Reader (file:line) | Needs |
|---|---|
| every `checkpoint` (protocol.py:104), wait, hooks, status, viewer, panel, `stalled` :1125-1138, doorbell retries :1186-1187, crew-gone :1465 | active and unfinished assignments, whole |
| `project_assignments` protocol.py:184, `occupant` :207, `begin` handoff :307, :338 | unfinished assignments and the previous active one |
| recovery.py:93-96 `reports` | newest 25 done assignments by creation and an exact count of older ones |
| retirement.py:46 `result collect` | one assignment by id, possibly long finished |
| recovery.py:132-146, `memory show` memory.py:560 | newest 25 rows per scope, 5 reserved for project and repo |
| `memory show --all`, `memory query` :662 | every row, streamed |
| `memory show --json` memory.py:602 | every node and link with all fields, legacy order then log append order |
| `add_memory` memory.py:114 for session and project | only the append target and a possible torn final line |
| user add, supersede, forget memory.py:444, :494, `recovery.preferences` | the whole user graph, small by cap |
| repo add and init memory.py:212, :347 | the whole repo graph, unchanged |

### Assignment archive

An assignment is settled when it is `done`, `pending` is null, `ack_seq` equals `len(notices)`, no `active` value names it, and its incarnation is retired: the roster marks that crew dismissed or holds a newer incarnation.
Every other assignment stays in `protocol.json` with its notices and messages untouched, so `stalled()`, doorbell retries, `begin` path checks (protocol.py:291-338) and older-CLI crew-gone detection keep working.
`checkpoint` (protocol.py:104-115) archives after the yield, under `protocol.lock`, before the snapshot compare:
- it reads the roster through `sessions.read_session` and archives nothing when that fails;
- it writes each settled record to `assignments/<ordinal>-<id>.json` in the session directory with `foundation/store.durable`;
- only then it removes the record from live state, and the existing write saves `protocol.json`;
- archiving is best-effort: if writing `assignments/` fails, those records stay live, a warning names the path, and the caller's changes still save.
A crash between the two writes leaves both copies: readers take the live one, and the next checkpoint rewrites the same file, so the step is idempotent.
`begin` (protocol.py:340-357) gives each assignment an immutable `ordinal` from `next_ordinal` in `protocol.json`; a checkpoint numbers legacy and older-CLI records in `assignments` insertion order, which is creation order.
Readers:
- recover `reports`: uses one glob over `assignments/`, counts done assignments exactly from live state plus that listing, counts an id in both once, and shows the newest 25 by `ordinal`.
- `result collect`: `protocol.find(directory, assignment_id)` checks live state, then looks up `assignments/<ordinal>-<id>.json`; the id must match the assignment id pattern before it names a path.
- Archive files are read uncapped with the nonblocking regular-file check, so an archived assignment is never unreadable for size; an unreadable or malformed archived or live report becomes a `{"assignment_id", "unavailable"}` entry in its ordinal position, and `result collect` raises naming an unreadable or unparseable archive.
Older captains and the pi extension read the live file unchanged; a downgraded captain loses sight of archived assignments, not their data.
Viewer and panel drop their whole-file caps for the same regular-file check, because live state can still grow within one incarnation; messages are not compacted.

### Memory log

`memory.jsonl` holds one fact per line as `{"subject", "relation", "object"}` of label strings, written with one append; node ids come from `node_id(label)`, the link `key` is the relation and `confidence` is `1.0`, all derived on read.
New session and project facts append to `memory.jsonl` beside the existing `graph.lock`.
Legacy `graph.json` files stay in place and are never converted or renamed.

### Memory append and reads

Private `memory._append` runs under the caller's lock and refuses a line over `LINE_LIMIT`, raising `CaptainError` naming the path and writing nothing.
It opens with `O_NONBLOCK | O_NOFOLLOW` and checks with `fstat` that the target is a regular file before truncating or appending, so a FIFO `memory.jsonl` fails naming the path without blocking.
It repairs only a torn final line, then writes once with `O_APPEND | O_NOFOLLOW` at mode 0600 and keeps the durability level of `store.write_json`.
Private `memory._newest(path)` yields complete records newest first by reading 64 KiB blocks back from the end without taking the graph lock.
It opens like `store.read_json` and skips malformed or over-limit complete lines without raising.
`LINE_LIMIT` is 4 MiB, so B-4 bounds each log line instead of the whole file.
`memory.rows(path)` yields deduplicated log link rows newest first, then legacy `graph.json` links newest first.
A bounded reader stops before opening `graph.json` when the log already supplied enough rows.
The legacy graph opens only when the log has fewer rows than the read needs, and it is read in place through `store.read_json(path, max_bytes=LEGACY_LIMIT)` with `LEGACY_LIMIT` at 16 MiB.
A rejected legacy source is named in `unavailable` where the caller already reports per-scope failures.
`recovery.session_digest` uses `itertools.islice(memory.rows(path), LIMIT + 1)` for session and project and keeps `omitted.memory_session` and `omitted.memory_project` as lower bounds: zero when no extra row was observed and one when at least one more row exists.
Repo memory keeps the existing uncapped repo reader and only limits its returned rows, so `omitted.memory_repo` is the exact count of older rows.
`memory show` keeps today's project and repo reserves, while `--all` and `query` exhaust `rows`.
`memory query` prints full matched values; the 300-character cut applies to `memory show` only.
`memory show --json` reads the legacy graph in place, then streams the log forward after the same regular-file check, without modifying either source.
`memory add` for session and project appends one fact line; a repeated triple shows once at its newest position.
User add, supersede and forget keep their current whole-file read and rewrite under the lock with no new read bound.
Repo add, init and show remain unchanged.
The 130-assignment session keeps its 7 active records live and archives every other settled one.
An orphan link keeps null labels: `memory show` skips it as today and `--json` still prints it.
The project legacy source remains state `graph.json`, or temp `graph.json` only when the state root has no state graph.
Sessions never resumed keep their legacy files, read through the bounded check, until `memory prune` removes them.
Older captains continue to see the legacy graph and ignore newer log rows.

### Changes by file for latest reads

- coordination/protocol.py:104-115 `checkpoint` numbers missing ordinals and archives settled assignments best-effort with `foundation/store.durable` before the compare.
- coordination/protocol.py:340-357 `begin` sets `ordinal` from `next_ordinal`.
- coordination/protocol.py adds `find(directory, assignment_id)`, which checks live state and looks up the matching archive file with the uncapped regular-file read.
- workspace/viewer.py:146 and workspace/panel_state.py:66 drop the whole-file caps on protocol.json and keep the nonblocking regular-file check.
- lifecycle/recovery.py:93-96 uses one `assignments/` glob to merge live done records and archive files by `ordinal`, with exact `omitted`, turning an unreadable or malformed archived or live report into a `{"assignment_id", "unavailable"}` entry in its ordinal position.
- lifecycle/recovery.py:132-146 applies `itertools.islice` to `memory.rows` for session and project, sends rejected sources to `unavailable`, records the observed extra row as the lower bound in `omitted.memory_session` and `omitted.memory_project`, and keeps the existing uncapped repo reader with only its returned rows limited and `omitted.memory_repo` exact.
- lifecycle/retirement.py:46-48 uses `protocol.find`, raising `CaptainError` naming the id when absent.
- memory.py keeps `add_memory(path, ...)` unchanged at its callers, removes `migrate_graph` and the unused `load_graph`, and appends one fact line per call to `path.with_name("memory.jsonl")` under `path.with_suffix(".lock")`.
- memory.py adds private `_append` and `_newest`, plus `rows(path)`, with `LINE_LIMIT` and `LEGACY_LIMIT` in the same module.
- memory.py changes `read_graph` only to accept `max_bytes` and adds no shape checks.
- memory.py extracts `scope_path(directory, project, name)` and reads legacy session and project graphs through `read_graph` with `LEGACY_LIMIT`; repo and user reads remain unchanged.
- memory.py routes `show_memory`, `--json` and `query` through `rows` and the log lines, printing full matched values in `memory query` while applying the 300-character cut to `memory show` only.
- commands/launch.py:236 catches `CaptainError` and `OSError` around `add_memory` and warns naming the path.
- No change: foundation/sessions.py:239 `Session.graph`, every `add_memory` caller, events.py, crew.py, agents.py, retention.py and pi_captain.py.

## Regression tests

New `tests/test_state_read_errors_name_the_file.py`: an oversized and a non-regular file raise with the path in the message, and one FIFO `session.json` case proves `store.read_json` cannot block enumeration.
New `tests/test_unreadable_checkout_records.py`, each test from a real temp Git repo and registry:
- launch from the main checkout with an oversized foreign record proceeds and warns naming it;
- launch from a linked checkout with an unreadable record fails naming it;
- `--resume NAME` still finds a session when an unrelated record is unreadable;
- `prune_sessions` keeps sessions while a record is unreadable;
- `worktree remove ID` works beside an unreadable record, and `worktree remove BRANCH` refuses naming it;
- `--worktree NAME` creates beside an unreadable record, and with `--worktree-path` refuses.
New `tests/test_captain_checkout_records_stay_bounded.py`:
- removal blocked by 26 ignored top-level files writes a record with 25 entries and `removal_ignored_omitted`;
- one ignored file inside `.venv/` lists as the one entry `.venv/`;
- a 10 KB `failure_reason` is stored clipped;
- a legacy 763 KB record covers size, reading compacted and writing under 64 KiB on the next `update()`.
Existing `tests/test_captain_worktree_removal.py:169`: update for the new `removal_ignored` shape if the sample rule changes it.
Existing `tests/test_captain_worktree_resume.py`: resume clears `removal_ignored`.
Existing `tests/test_launch_plan.py`: an unreadable pi-session.json gives `resume-unavailable`.
New `tests/test_launch_survives_unreadable_memory.py`: `CaptainError` and `OSError` from `add_memory` each warn naming the path and let launch continue.
New `tests/test_settled_assignments_archive.py`:
- a settled assignment moves to `assignments/<ordinal>-<id>.json` and leaves live state, and handoff still inherits paths and actions;
- a done assignment that is unacknowledged, named by `active` or held by a live incarnation stays live, and `stalled()`, doorbell retries and crew-gone answer as before;
- an unfinished assignment of a replaced incarnation stays live and still blocks overlapping owned paths;
- a legacy `protocol.json` with 130 settled assignments archives on one checkpoint, and live plus archive equal the original records;
- a crash between the archive write and the live rewrite leaves one visible copy per id and an exact count, and the next checkpoint rewrites the same file;
- an unwritable `assignments/` directory keeps every settled record live, warns naming the path, and still saves the caller's changes;
- `result collect` finds an archived assignment with a 5 MiB report and refuses an id that is not an assignment id.
New `tests/test_memory_appends_rows.py`:
- `add_memory` leaves legacy `graph.json` unchanged and appends to `memory.jsonl` except when repairing a torn final line;
- a repeated triple shows once at its newest position;
- `_newest` yields newest-first order, skips malformed or over-limit complete lines, and `_append` repairs a torn final line;
- one FIFO `memory.jsonl` case proves the append open fails naming the path without blocking or truncating;
- log rows rank ahead of legacy links, and a bounded read does not open `graph.json` when the log already fills the limit;
- a legacy graph with path-keyed ids, `key` unequal to `relation`, extra fields, `confidence` 0.5, an isolated node and an orphan link stays in place and remains visible to `show`, `--all`, `--json` and `query`;
- an old session graph stays readable without being written.
Existing `tests/test_short_labels.py`: remove the `load_graph` and `migrate_graph` cases with those deleted helpers.
Existing `tests/test_memory_roots.py`: remove the converted-project-graph case and keep the remaining root-selection coverage.
New `tests/test_recovery_reads_latest_entries.py`:
- `reports` and each memory scope give the newest 25, `reports` and `omitted.memory_repo` count older entries exactly, and `omitted.memory_session` and `omitted.memory_project` are lower bounds observed with `LIMIT + 1` rows;
- an assignment created first and settled last ranks by creation in `reports`.
Existing `tests/test_repo_memory.py`: passes unchanged, proving repo bytes are untouched.
Existing `tests/test_memory.py`, `tests/test_memory_show_bound.py`, `tests/test_memory_roots.py`, `tests/test_child_memory_roots.py`, `tests/test_recovery_digest.py`: tests that open `graph.json` or `protocol.json` directly read through `memory.rows` or `protocol.find` instead.

## Docs impact

docs/captain.md:97-99: the ignored-files error groups wholly ignored directories into one entry and shows the count and the first 25 entries.
docs/captain.md resume section near line 264: start and resume skip unreadable checkout records with a warning naming each path.
docs/cli.md:113: `worktree list` gains the `unreadable` key.
docs/cli.md:119 is unchanged: `--confirm-ignored` stays a boolean.
docs/memory.md:15-27: the layout gains `memory.jsonl` and the `assignments/` directory, and says legacy graphs stay in place while new session and project facts append to the log.
docs/memory.md:167-176: `reports` and memory sections hold the newest 25, `reports` and `omitted.memory_repo` count older ones exactly, session and project memory `omitted` values are lower bounds, and settled assignments are in `assignments/<ordinal>-<id>.json` for `inspect state session`.
docs/memory.md:178-211: a repeated session or project fact shows once at its newest position, and the `--json` schema is unchanged.
docs/settings.md and docs/cli.md need no change for latest reads.

## Implementation order

Each slice owns its files; slices in one wave share none.
Wave 1, in parallel:
- A: foundation/store.py and tests/test_state_read_errors_name_the_file.py.
- B: checkout/captain_worktrees.py, lifecycle/captain_removal.py, workspace/worktree_resume.py, lifecycle/retention.py, cli.py, tests/test_captain_checkout_records_stay_bounded.py, the non-launch cases of tests/test_unreadable_checkout_records.py, tests/test_captain_worktree_removal.py, tests/test_captain_worktree_resume.py, docs/captain.md and docs/cli.md.
Wave 2, in parallel, after A:
- D: coordination/protocol.py, workspace/viewer.py, workspace/panel_state.py, lifecycle/retirement.py and tests/test_settled_assignments_archive.py.
- E: memory.py, tests/test_memory_appends_rows.py, tests/test_short_labels.py, tests/test_memory.py, tests/test_memory_show_bound.py, tests/test_memory_roots.py and tests/test_child_memory_roots.py.
Wave 3, after A, B, D and E:
- F: commands/launch.py lines 236, 279, 399 and 415, lifecycle/recovery.py, the launch cases of tests/test_unreadable_checkout_records.py, tests/test_launch_plan.py, tests/test_launch_survives_unreadable_memory.py, tests/test_recovery_reads_latest_entries.py, tests/test_recovery_digest.py and docs/memory.md.
Run the full gate once after wave 3.

## Decisions

1. Legacy oversized checkout records heal by reading up to 4 MiB once and compacting on the next write.
Legacy memory graphs are read in place and never converted.
2. `--confirm-ignored` stays a plain boolean, and ignored entries are grouped by top-level entry with `ls-files --directory`.
3. Launch from a linked checkout fails when any checkout record is unreadable.
4. An explicit `--worktree-path` fails when any checkout record is unreadable.
5. There is no assignment log, history log, notice compaction or message compaction.
Only settled assignments leave `protocol.json`, one file each.
6. B-4 adds no whole-file cap to start or resume reads.
Each memory log line is bounded at 4 MiB, each legacy graph read is bounded at 16 MiB, and rejected sources are named.
Archive files, viewer reads and panel reads have no size cap beyond the nonblocking regular-file check.
User memory keeps its current read behaviour because its write cap already bounds the file.
7. `worktree list` JSON gains an `unreadable` key.
8. Viewer and panel protocol reads drop their whole-file caps and keep the nonblocking regular-file check.
9. Archive files use a zero-padded ordinal followed by the assignment id, for example `00000042-ID.json`.
Recover uses one `assignments/` glob to count every archive and read the newest 25 files.
