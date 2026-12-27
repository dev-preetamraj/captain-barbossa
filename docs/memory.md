---
title: Memory
description: Store session notes, project facts, team decisions, and cross-project preferences in the appropriate memory scope.
section: Guides
order: 12
---

Captain stores graph relationships in four scopes so users can separate temporary work from durable decisions and preferences. Session metadata and assignment state live alongside, but separately from, graph memory.

## Storage and scopes

Session and project memory live outside the repository in the durable state root. Repo memory is committed with the code; user memory holds preferences across projects.

```text
<project>/.captain/graph.json     # curated --scope repo facts, committed

~/.local/state/captain-barbossa/user/graph.json  # --scope user preferences, all projects

~/.local/state/captain-barbossa/<hash of project path>/
  memory.jsonl                    # explicit --scope project facts, appended
  graph.json                      # legacy --scope project facts, read in place
  sessions/<session-id>/
    session.json                  # workspace and crew references
    checkpoint.json               # private working-state note and metadata
    checkpoint-reader.json        # chat waiting for a summary
    checkpoint-offer.json         # pi brief awaiting native acceptance, no chat text
    checkpoint-transcript.json    # previous chat's transcript path, not its text
    memory.jsonl                  # this session's memory only, appended
    graph.json                    # legacy session memory, read in place
    protocol.json                 # assignments, questions, delivery acknowledgements
    assignments/                  # settled assignments
    events/<crew>-<incarnation>.jsonl  # native events
    lifetimes/<incarnation>.*          # authoritative managed-writer ownership/exit receipts
    native-history/<crew>-<incarnation>.json # crew-only native identity/cleanup journal
    background/<crew>-<incarnation>.*  # background run record, lock, bounded output, report

```

New session and project facts append to `memory.jsonl`.
Legacy session and project `graph.json` files stay and are read in place.
Captain records the captain provider in session memory at launch. If that write fails, it prints `captain: skipped memory PATH: REASON` on stderr and the launch continues.

Sessions created by an older captain live under
`<OS temp>/captain-barbossa-<uid>/<hash of project path>/sessions/` and are opened
there in place, never moved; one session id has exactly one directory, and an id
found in both roots is refused as `[duplicate-session]`. Background crew need a
durable session.

## Repo scope

`--scope repo` writes `.captain/graph.json` inside the checkout, beside
`.captain/settings.toml`, so a decision recorded once reaches every teammate
through version control. It is curated, not a dump: architectural decisions,
methods, conventions, and their rationale, nothing else.

You choose the content; the code fixes the shape. Explicit `memory add --scope repo` writes facts, and `memory init --apply` can seed them from rulebook bullets using a fixed parser. Neither path uses model inference. Session facts are not automatically promoted, and nothing is auto-committed. Keep reports, lifecycle events, timestamps, and machine paths out of this curated graph.

```sh
captain memory add "placement" decided "declared tab shapes" \
  --scope repo --because "even ratios must survive a dismissal"
captain memory show --scope repo
```

The relation comes from one closed vocabulary (`memory.REPO_RELATIONS`, the
only place it is defined); anything else is refused with the allowed set:

| Relation | Records |
| --- | --- |
| `decided` | an architectural decision |
| `method` | how the team does something |
| `convention` | a rule the code follows |

`--because` is required and carries the rationale onto the link. Every field
is capped at 300 characters and refused rather than spilled to a note file,
because a value that long is a transcript, not a fact.

The file is deterministic. Node ids hash the label alone, nodes and links are
sorted, and nothing timestamped, random, or machine-specific is stored, so
the same facts always produce byte-identical bytes regardless of the order
they were written in. Re-adding a fact is an idempotent no-op, not a second
row.

Changing a recorded fact is an explicit supersede, never newest-wins. A `decided` relation allows one object per subject; changing it requires `--supersede`. `method` and `convention` allow multiple objects, but changing an existing fact's rationale also requires `--supersede`. Replacement removes orphaned nodes and preserves deterministic bytes:

```sh
captain memory add "placement" decided "free-form splits" \
  --scope repo --because "the shape got in the way" --supersede
```

Reads leave the committed file untouched: it is never migrated or rewritten
in place, so pulling a teammate's graph cannot rewrite your checkout. Its
lock lives in the state root, so no lock file is ever committed. A
`.captain/graph.json` that is not a graph fails loudly with the path to fix.

Crew are required to read `memory show --scope repo` at startup; the CLI
enforces repo scope for crew. Only the captain reads session and project
memory, which holds other crew's assignments.

`$XDG_STATE_HOME` is honored in place of `~/.local/state` when set. Git
repositories and their validated linked worktrees use the main checkout root as
project identity, preserving its namespace hash; other directories use the launch
directory. Repo memory and rulebook inputs follow the session's bound checkout,
not main. Legacy sessions without a checkout binding keep their saved project root.
Crew inherit their captain's
project and session; only explicitly saved project facts carry into other sessions. Set
`CAPTAIN_MEMORY_ROOT` before starting captain to redirect both roots at once
(used for test isolation and custom retention); it must point outside the
project.

## Seed from the project rulebook

`captain memory init` reads `AGENTS.md`, falling back to `CLAUDE.md`, or the file named by `--from PATH`. It parses top-level bullets under Rules, Key facts, or Conventions sections, including nested sections, into `convention` facts.

```sh
captain memory init
captain memory init --apply
```

The default is a preview. `--apply` adds new facts only; existing conflicts and overlong fields are reported and left alone, never silently truncated or superseded.

## User scope

`--scope user` holds your standing preferences for every project, such as how
commits are written or how terse replies should be. It is stored once, in
`user/graph.json` under the durable state root (the same `CAPTAIN_STATE_ROOT`,
`CAPTAIN_MEMORY_ROOT` and `$XDG_STATE_HOME` overrides apply) with its own lock,
and every captain launch, resume and `recover` loads all of it, so you never
repeat a preference.

```sh
captain memory add "commits" "style" "conventional, no AI attribution" --scope user
captain memory add "commits" "style" "gitmoji" --scope user --supersede
captain memory forget "commits" "style" --scope user
captain memory show --scope user
```

Each subject and relation holds one value: re-adding the same preference is a
no-op, and a different value is refused unless you pass `--supersede`. Values are
capped at 300 characters, and the total, measured as the launch digest serialises
it, at `[memory] user_limit` characters (4000 by default); a write past either cap is
refused rather than cut later.

Preferences lead the digest as its `preferences` key and are read apart from the
other scopes, so a broken session, project or repo graph cannot hide them and the
digest's launch truncation never cuts them. A broken user graph shows as
`"preferences": "unavailable: ..."` while the rest of the digest still loads. A
project that should not get them sets `[memory] user_enabled = false` in its
`.captain/settings.toml`; `show --scope user` still lists them there.

The captain follows a preference unless the current request or the repo's rules
say otherwise, and a preference never grants permission. Crew can neither read nor
write user scope: their `show` is pinned to repo scope and every other user-scope
command is refused.

## Captain checkpoints

Captain stores `checkpoint.json` outside the checkout with mode `0600` and
replaces the file under `checkpoint.lock`. The note holds up to 1,000 characters
including labels. Saved Git metadata lists up to 50 changed file names, each capped
at 256 characters.

The secret check looks for long `sk-` and `ghp_` tokens, `AKIA` access key IDs,
PEM headers and `password=` assignments. The check does not catch all credentials.

Captain scans at most 4 MiB of transcript. With no earlier checkpoint, only chat
after this captain launch is saved. Captain sends the previous note, up to 12,000
characters of chat text, the branch name and the changed-file count to the captain
provider's cheap model. The chat text goes on standard input, never in command
arguments or environment variables, and Captain keeps no transcript copy.

Your text can also appear in these places:

- A fallback note quotes your last message and the last reply, cut to fit the
  1,000-character note.
- A Claude captain's private hook log, `events/captain.jsonl`, keeps each prompt
  you submit.
- Resuming passes the saved note and session memory to the native CLI as command
  arguments. On a shared Linux machine, other users may be able to read them.

Session pruning removes all checkpoint files.

See [working-state checkpoints](captain.md#working-state-checkpoints) for how the
captain saves and reloads the note.

## Add, show, and query

```sh
captain memory add "rate limiter" "uses" "per-user windows"
captain memory add "test command" "is" "python -m unittest" --scope project
captain memory add "placement" decided "declared tab shapes" --scope repo \
  --because "even ratios must survive a dismissal"
captain memory init --apply
captain memory show
captain memory show --scope repo
captain memory query "rate limiter"
captain memory path
captain memory path --scope project
```

Captain launches, `--resume` and `--session` inject this recovery digest into the
captain's system prompt automatically. Claude and pi captains also
[reload it](captain.md#working-state-checkpoints) after compaction; others run `captain recover`. The
captain saves user requests, scope and decisions to session memory unasked, so a
resumed captain knows them. The JSON digest starts with user preferences, then
`checkout`: the recorded path, whether it is available, and any registration,
launch failure, or removal evidence. If the checkout is gone, you can still read
its session from the main checkout with `captain --session ID recover`.

The digest also includes the session title, the checkpoint with its age, completed reports, session, project and repo memory, active assignments and owned paths, pending questions, wait deliveries, queued crew mail, lifetimes, crew worktrees, and result artifacts.
List sections and each non-user memory scope include at most 25 entries with full stored text.
The `reports` and memory sections of `recover` hold the newest 25.
`omitted` counts remaining entries in list sections, and `reports` counts older reports exactly.
Memory `omitted` values are lower bounds.
User preferences are loaded separately in full.
Saved deliveries retain their IDs; queued notices have `delivery_id: null` until `wait` surfaces them.
Recovery reads stored state only, without Herdr, native-event polling, acknowledgements or writes.
Use `wait --all --json --timeout 0` for fresh native notifications and the existing scoped readers for omitted detail.
Settled assignments live in `assignments/` as files named by zero-padded ordinal then assignment ID, for example `00000042-ID.json`.
Those files are visible with `inspect state session`.

`memory show` prints the most recent relationships as `[scope] [subject, relation, object]`; `--all` shows every link, `--json` dumps the raw graph, and `--scope` narrows the output to one scope.
Text output caps each subject, relation, and object at 300 characters, including with `--all`; stored values and explicit `--json` output remain intact.
Recent session rows fill the 25-row default, with 5 rows reserved for project and 5 for repo so durable facts are never crowded off the end; user rows follow in full, since their total is capped when written.
A repeated session or project fact shows once at its newest position.
Default add scope is `session`; use `--scope project` only for facts that should survive into future sessions, `--scope repo` only for team facts worth committing, and `--scope user` only for preferences that hold in every project.
`--because` applies to `--scope repo` alone and `--supersede` to repo and user; both are refused elsewhere.

`show` and `path` are pure reads: no directory creation, chmod, locks, migration,
snapshot, or graph rewrite. `show --scope ... --json` reads only that scope.
When the durable project graph is absent, `show` reads a legacy temp-root project
graph in place; it never copies it. `path --scope session|project|repo|user` prints
the selected directory, defaulting to session. Repo/project/user reads need no session;
session reads require existing matching metadata. Both commands bypass Herdr
pane lookup. Full `--json` and `--all` output remain unbounded; use
`inspect state SCOPE [PATH]` for bounded stored-file
inspection. Crew can inspect only repo state.

Protocol state stays session-local and is separate from graph memory. Questions,
reports, original tasks, and message delivery records survive captain restarts;
legacy crew are not silently adopted into the protocol. See
[assignments and mail](assignments.md) for explicit completion and acknowledgements.

State reads validate existing directories without repairing them. Symlinks, non-directories, directories owned by another user, and group- or world-writable state directories are refused with the affected path. State and lock files must be regular files: a symlink, FIFO or other non-regular file is refused with its path, and the read never blocks.

`memory query TEXT` performs case-insensitive literal substring search over stored
subjects, relations, and objects in session, project, repo, and user memory. It prints
matching rows with scope tags, without a model, external tool, snapshot, or cleanup.
Use `memory query -- '--all'` to search text beginning with a dash. Search covers
stored labels, not the full text spilled into note files.

## Prune old sessions

Session directories accumulate as sessions end. `captain memory prune` removes eligible
session directories in both the durable and legacy temp roots. Every launch also starts
a detached, best-effort cleanup pass just before starting the native captain, without
waiting for it. Both paths share a nonblocking project lock: another automatic pass
exits immediately, and manual pruning reports "cleanup already in progress".
A directory must
be untouched for `--older-than` days (7 by default). In Herdr TUI, the agent list
must show no live session agent. In the Herdr desktop app, each saved Core
endpoint must confirm that the captain and any non-dismissed crew terminals
recorded there are gone. An unreachable endpoint or invalid reply keeps the
session.

Pruning keeps a session at any age if unresolved work remains:
an unfinished assignment or an unacknowledged outcome of a crew that is not
dismissed, protocol state that cannot be read, unresolved artifacts, an
unsettled managed lifetime, or native-history cleanup not recorded `complete`.
Retained captain checkout registrations and pending removal also pin their creator
session and every session bound to their checkout. Unreadable registry evidence
keeps sessions conservatively. After unlocked cleanup and liveness checks, pruning
briefly locks the registry and session to recheck activity and registry changes before
renaming the session out of the listing. Removed checkouts without pending removal no
longer pin otherwise eligible sessions. Opening a session marks it active under the
session lock, so a concurrent prune retains it. If pruning renamed it first, resume
reports that the session is gone rather than recreating it. Deletion runs unlocked;
a later prune finishes any leftover renamed directories.

The last 32 cleanup events are kept in `prune.json` under the project's state directory
(beside `sessions/`). History retries produce one summary per session, with counts by
state and reason, including guardian coverage, rather than one event per incarnation.
This leaves room for pass starts, completions and failures when many histories are
retried. A failed spawn never stops launch; a later launch retries cleanup. No
background daemon runs.

### Crew native-history cleanup

Native cleanup first requires authoritative writer shutdown and freezes usage, then
considers only session identities recorded for that crew incarnation, never captain or
unrelated history. Missing manifests are reported unsupported and cause no deletion;
unproved identity, unknown writers, ambiguous identity and failed deletion leave
non-complete journals that retain the session instead of triggering broad deletion.
Claude's shared prompt-recall lines are retained and listed as residue, but do not block
completion after its UUID-owned files are removed. The current session directory, the
durable project graph, and the committed repo graph are never removed.

Before the unresolved-history check, both manual and automatic pruning retry cleanup
at every age, including the current session. Dismissed/superseded incarnations and
stale current roster entries with proven dead writers are eligible; active writers and
unstarted current launches are not. The age threshold governs directory removal, not
history retries. The first attempt is immediate; unchanged failed records and incomplete
guardian coverage are then retried at most daily. Explicit dismissal always retries
immediately. Changed manifests or lifetime evidence also bypass the delay.
History manifests, retry receipts, lifetime bookkeeping and frozen usage do not count
as session activity or postpone pruning. Real native events/transcripts still count;
concurrent changes after the prune evidence baseline still retain the session.
A concurrent dismissal reports cleanup already in progress instead of waiting for that incarnation's
retry. Cleanup waits up to five seconds for brief shared history-metadata writes,
such as another crew's hook, before reporting pending cleanup. Slow scans and deletes
do not hold that shared lock. Each retry still requires
verified native shutdown and incarnation ownership; it never stops a live writer.
This includes older successful Codex manifests that did not yet cover explicitly
parented guardian reviews. Unresolved root ownership retains the session. An already
observed Codex root can still be deleted when other evidence reads fail. Its manifest
then stays `complete`, with separate `incomplete` guardian coverage that does not
block pruning. Coverage retries do not repeat successful deletions or downgrade
completed manifests. Unusable rollout files are skipped, never inferred as owned. See
[Native-history cleanup](crew.md#native-history-cleanup) for identity recovery and
retrying a dismissed crew directly.

```sh
captain memory prune
captain memory prune --older-than 30
```

## Reference

| Scope or option | Purpose or default |
| --- | --- |
| `session` | Default add scope; working notes for this session |
| `project` | Facts for later sessions on this machine |
| `repo` | Curated team facts in `.captain/graph.json` |
| `user` | Standing preferences across projects; never permissions |
| `--because TEXT` | Required rationale for repo facts only |
| `--supersede` | Explicit replacement for repo and user facts |
| `show --all` / `show --json` | All rows / full graph data |
| `init --from PATH` / `--apply` | Select a rulebook / write the previewed additions |
| `prune --older-than DAYS` | Age threshold, default `7`; unresolved work remains protected |

## See also

- [Assignments and mail](assignments.md)
- [Settings](settings.md)
- [Troubleshooting](troubleshooting.md)
