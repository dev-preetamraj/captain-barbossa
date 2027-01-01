# Software factory spike

Status: design spike, no code. 2026-12-22.
Revised 2026-12-22 after the captain ran probes 1, 2 and 5 and a risk-tier probe on local records (see Probes).
Inputs: the user's practice note, a measured baseline and two gap maps (reliability, throughput).
Every claim is tagged: **measured** (baseline or probe numbers), **read** (confirmed in code, `file:symbol`), or **inferred**.

## Short answer

Build the gates now. Treat the run runner as the target design, and build it only if a probe shows it pays.

1. **Gates first (PRs 1 to 3).** Verify a clean checkout of the exact change in a sanitized environment. Report which existing tests the change breaks or deletes (changed expectations). Link an independent review to that exact tree. The captain model still drives, but it sees evidence it can trust.
2. **Blocking, then the run ledger and owner (PRs 4 to 7), only if earned.** Blocking comes after clean receipts show their failures are real. The runner (`captain run`: one ticket, one worktree, one branch, one PR, driven by a detached per-run owner like `coordination/background.py`) comes only if elapsed time per change shows captain turns are a bottleneck. Probe 1 leans that way (57% of captain turns are crew traffic) but does not prove it.
3. **GitHub does the merge (PR 8).** Required checks, rulesets and merge queue enforce the gate on GitHub's side. Captain auto-merge is last, low tier only, off by default.

## What the user types and sees

```text
$ captain run gh:142
Brief for #142 "Rate limit /api/login" (edit, then confirm):
  goal        5 requests per minute per IP, 429 after
  constraints no schema change; use existing Redis
  acceptance  make test; new test covers the 6th request
  copy        src/api/throttle.py
Run r7 started: branch captain/r7 from main@3f2a1c0, author codex, reviewer pi.

$ captain runs
r7  #142 rate limit login  review round 1/2  normal risk   9m  $0.84
r6  #139 docs typo         pr #51 checks green  low risk  22m  $0.12
r5  #137 approval change   STOPPED: high risk (src/.../approval.py), needs you
```

When a run stops, the captain's `wait` delivers one line and the user decides:

```text
r7 ready: draft PR #52, make test passed clean on tree 9be41d, changed expectations:
   test_login_limit_default (brief asked for it, per review), review pass (pi, other provider),
   2 rounds, 184 lines, risk normal. Merge is yours.
```

Typing in chat to the captain ("ship #142") does the same: the captain runs `captain run`.

## Gaps that matter

| # | Gap | Evidence | Tag |
|---|---|---|---|
| 1 | Failed verification is still `done`. | `protocol.verified` docstring: "its failure is recorded, never a refusal"; `protocol.change` sets `state="done"` whatever the receipt. 18 of 103 receipts failed (17%). These are failed receipts, not proven defects: at least 8 of the 18 reports say the suite passed in a clean or sanitized run, or blame other crew or the environment. | read, measured |
| 1b | Verify runs in a dirty, inherited environment. | Shared crew verify in the captain checkout with every other crew's uncommitted edits. `verified` calls `processes.capture` with no `env`, so the run inherits the crew's environment, `CAPTAIN_*` included (`capture`: "a given env is the complete environment"; none is given). Two failures hit the same 18 tests that pass sanitized. | read, measured |
| 2 | No other code reads the receipt. | `verification` appears only in `coordination/protocol.py`; `agents.dismiss_blocker`, `do._dispatch` (commit, push) and `results.apply` never look at it. | read |
| 3 | The receipt is not bound to code. | `verified` returns `target, exit, seconds, output, tail`: no HEAD, tree or Makefile hash. After `done`, `check_action` still allows `edit` on owned paths. | read |
| 4 | Only `make test` can be a verify target. | `approval._classify`: `make` with args `["test"]` is allowed, anything else `unknown-command`, so the receipt says NOT RUN. | read |
| 5 | The author can edit its own oracle. | `PROTECTED_NAMES` covers `makefile`, `agents.md`, `.pre-commit-config.yaml`, agent config; `protected` adds `.github/workflows`. `tests/`, `pyproject.toml`, `uv.lock` are auto-claimable by `check_action` on first edit. | read |
| 6 | Review is prose, not data. | The `protocol.begin` assignment dict has no review field; `label` is free text. Profiles hold only `revision`, `use_when`, `body`. | read |
| 7 | Isolation is off by default. | `defaults.toml` `[crew] isolation_enabled = false`, so `agents.choose_checkout` returns shared ("isolation disabled") before any contention rule. 4 of 831 writable assignments ran in a worktree. | read, measured |
| 8 | Crew worktrees are detached and single-assignment. | `worktrees.create` runs `git worktree add --detach`; `protocol.begin` raises `[worktree-handoff]` on any handoff. A fix round cannot reuse the worktree. | read |
| 9 | Results land unstaged by hand. | `results.apply` writes postimages unstaged under `result-transfer.lock` and refuses on staged or unresolved paths. No branch or commit per task. | read |
| 10 | No PR, CI or merge verb. | `do._dispatch` verbs: commit, branch, switch, fetch, pull `--ff-only`, push, run, quiet. Crew `gh` writes are `flagged-outward` (`approval._gh`); `gh pr checks`/`view` are reads (`GH_READ`). | read |
| 11 | Every transition costs a captain turn. | recruit, wait, `--ack`, answer, dismiss, collect, apply, commit, push are separate verbs. Follow-ups or answers per writable assignment: 0: 496, 1: 195, 2: 69, 3: 38, 4: 10, 5+: 24. Crew notifications start more captain turns than the user does (670 against 503, probe 1). Whether that limits output is not proven. | read, measured |
| 12 | The only unattended worker is read-only. | `background.refuse_flags` refuses `--owns` and any action beyond read, search; `SUPPORTED = ("codex", "pi")`. | read |
| 13 | No timestamps for lead time. | `protocol.notice` stores status and summary only; `begin` sets no creation time. | read |
| 14 | Permission questions dominate. | About 70% of 424 crew questions look like permission, grant or ownership (rough keyword match). | measured, rough |

What already fits (read): `background.start` spawns a `start_new_session` owner that holds a flock and writes exactly one outcome; `background.prepare` hands any argv to `lifetime.prepare`; `results._snapshot` hashes base, head and inventory; `do.record` appends to `events/captain.jsonl`; `captain_worktrees.create` already makes branch-based worktrees for captains.

## Alternatives

**A. Full stage runner (the direction under test).** `captain run` plus a per-run detached owner that runs every stage in code. Biggest win on turns per change. Biggest build: about 7 PRs, a new record, a new owner, fix-round handoff in worktrees.

**B. Gates only (much smaller).** Three PRs: clean sanitized verify bound to a tree, a changed-expectations report with a narrow risk tier, and linked review. No ledger, no owner, no blocking yet. Reliability evidence improves a lot; throughput barely, because the captain model still makes every transition.

**C. GitHub as the factory.** Captain stops at "push a branch, open a draft PR". GitHub Actions runs checks and an AI review action as required checks; CODEOWNERS and rulesets hold risky paths; merge queue merges. Gates live server-side, out of the author's reach. But feedback is minutes per CI round trip, Actions minutes cost money, and every red check still needs a captain turn to route back to the author.

**Recommendation: build B now; keep A as the target and build it only if elapsed-time data supports it; take C's pieces for the merge.** B is needed by every option: A without trustworthy receipts would automate a gate that blames the wrong crew. Gap 11 is real in code, but its cost is not proven: 60% of writable assignments needed no follow-up, and 72 of 831 (9%) needed three or more. C alone keeps the fix loop manual.

## Design

### Run record

`<session>/runs/<run-id>.json`, written atomically under a run lock; mirrored as a `run` edge in session memory.

| Field | Meaning |
|---|---|
| `id`, `created_at`, `ticket` | Run id; `{source, ref, title, body_hash}`; source is `gh` or `text` |
| `brief` | `goal`, `constraints[]`, `acceptance[]`, `copy_from`, confirmed by the user before build |
| `base` | `{branch, oid}` at start; `branch` = `captain/<run-id>` |
| `worktree_id` | One crew worktree for the whole run |
| `policy` | `{source, hash}` of the standing policy in force (see Security) |
| `author`, `reviewer` | `{crew, provider, model, assignment_ids[]}` |
| `stages[]` | `{name, state, started_at, ended_at, attempt, receipt}` |
| `commits[]` | `{oid, tree_oid, lines, files}` per round |
| `verify` | Receipts keyed by `tree_oid`; `{target, exit, seconds, log, clean, env_hash}` |
| `expectations` | `{tree_oid, broken[], deleted[]}`: base tests that fail on the new source or no longer exist |
| `tier` | `{level, reasons[], gate_changes[], lines}`; level low, normal or high, computed by code |
| `review` | `{tree_oid, verdict, findings_path}`; verdict pass or fail |
| `rounds` | `{used, max}`; default max 2 |
| `pr`, `ci` | `{number, url, head_oid}`; `{state, checks[], head_oid, checked_at}` |
| `cost` | Tokens and list-price estimate from `native/usage.py` per crew |
| `outcome` | `{state, reason, at}`; state ready, stopped, failed, cancelled or lost |

### Stages

Deterministic checks run before any model judgment in every stage.

1. **Brief.** The captain model drafts from the ticket (`gh issue view`, a read). Code refuses an empty goal or no acceptance line. The user confirms. This is the one planned human turn.
2. **Build.** A normal crew (any provider) in the run worktree on branch `captain/<run-id>`, owning `.` inside it. Owning `.` removes ownership questions; protected names stay unclaimable (`approval.protected`).
3. **Commit.** On the author's `done`, the owner commits the result to the run branch (code, not the crew) and records `tree_oid` and changed lines. Over 1,000 lines is flagged, not refused: 17 of 70 recent commits on main were that large (measured).
4. **Verify.** The owner runs each policy target (`make test`, `make lint`) in a clean detached worktree at that commit, never in a live tree, with a sanitized environment: an allowlist (`PATH`, `HOME`, `LANG`, `TERM`), a fresh `TMPDIR`, and no `CAPTAIN_*` or `GIT_*`. Receipt keyed by `tree_oid` and `env_hash`.
5. **Changed expectations.** In a second clean worktree at the commit, restore the configured test paths from the base commit and run the same target. Base tests that now fail, plus base tests the change deleted, are `expectations.broken` and `.deleted`. Per-test names come from the runner's verbose or JUnit output (inferred: needs one parser per runner; `unittest -v` here). The list goes to the reviewer and the user. It does not force a tier by itself: 66 of 70 recent src commits modify a test and 47 remove test lines (measured), so most changes legitimately change expectations.
6. **Tier.** Code only. High: a policy high path or a gate config file (Makefile, CI workflows, hooks, pre-commit, `pyproject.toml` tool sections, lockfile); 4 of 70 recent commits (measured). Low: docs only, or no broken or deleted expectations, no high path and under the size flag. Everything else normal. Changed expectations and size only block low.
7. **Review.** A background crew on a different provider or model gets the brief, `git diff base..commit` and the changed-expectations list, and must say for each broken test whether the brief asked for that behaviour change. Its report must start `VERDICT: pass` or `VERDICT: fail`; code parses it. A review never overrides a failed clean verify.
8. **Fix loop.** On verify or review failure the owner hands the failing tail or findings to the author as a new assignment in the same worktree. At most `rounds.max`, then stop for the user.
9. **Publish.** Push the run branch and `gh pr create --draft` with a body rendered from the record. Only under policy.
10. **CI watch.** Poll `gh pr checks` with backoff until a deadline (default 30 minutes). Red sends one more fix round if rounds remain, else stop.
11. **Risk gate and merge.** Label the PR with the tier and the changed-expectations list. High always waits for the user. Auto-merge (`gh pr merge --auto`) only for low tier, only when policy turns it on; GitHub's required checks and merge queue do the final gate.

### Failure and resume

- Liveness is the owner flock, never a PID or clock, as in `background.run`.
- Each stage is idempotent and keyed by `tree_oid`: a rerun of verify on the same tree reuses the receipt.
- A lost owner marks the run `lost`. Nothing restarts it by itself. `captain run resume r7` starts a new owner from the last completed stage.
- Stops are explicit: `question` (author asked), `rounds-exhausted`, `high-risk`, `ci-timeout`, `base-conflict` (no auto-rebase in v1), `budget`, `policy-missing`.
- `captain run cancel r7` uses the cancel-file pattern; the worktree and branch stay until the user discards them.

### Security limits

- **Standing policy grants outward actions.** Policy lives in `~/.captain/settings.toml` `[factory]`, beside plugin registrations, which crew cannot write (`protocol.protected_paths` fences `~/.captain`). Example: `push = "run-branches"`, `pr = "draft"`, `merge = "off"`, `verify = ["test", "lint"]`, `high_paths = [...]`, `max_rounds = 2`, `budget_usd = 5`. Typing `captain run` is the concrete request; the policy is its stated scope; the record stores the policy hash so every push is traceable to a scope the user wrote. A missing policy stops the run before publish.
- **The author never gets outward power.** The owner pushes and calls `gh`, never the crew. The refspec is composed by code as `captain/<run-id>`; the owner refuses any other ref.
- **The author can neither edit nor grade its gate.** Gate config changes are detected in the committed diff by code, so a bypass through test code still shows up as `high`. Edited tests cannot hide a behaviour change, because the base tests run against the new source and every break is listed. Verify runs from the commit in a clean tree and a sanitized environment. Grading is code (exit codes, a parsed verdict), and the reviewer is another crew. For GitHub-side enforcement, a ruleset should require the CI workflow from the default branch, so a PR cannot weaken its own checks (inferred; see probe 6).
- **Not a sandbox.** Test code runs with the user's privileges; worktrees share ports, databases and caches (inferred from `worktrees.create` doing only `git worktree add`). Grok authors have no hook gate, so policy should refuse grok as author. A diff can carry prompt injection aimed at the reviewer; that is why a review cannot pass a failed verify or lower a tier.

## How each goal improves, and the proof

| Goal | Mechanism | Metric | Baseline |
|---|---|---|---|
| Faster | Owner makes transitions; one brief turn per run | Captain turns per merged change; ticket-to-ready minutes | Turns per change not measured. Follow-ups per writable assignment: 0: 496, 1: 195, 2: 69, 3+: 72 (measured). |
| Faster | Fewer permission stops (own `.` in the worktree, policy grants) | Crew questions per run | About 70% of 424 questions are permission-like (measured, rough) |
| More | Isolated runs in parallel, no `owned-path-conflict` refusals | Runs in flight; merged PRs per week | 4 of 831 in a worktree; 6 merged PRs in this repo, most work merged without a PR (measured) |
| Reliable | Clean, sanitized, tree-bound verify | Failed receipts the report blames on environment or other crew | At least 8 of 18 failed receipts (measured); target 0 |
| Reliable | Blocking on clean receipts only (PR 4) | Clean-receipt failures accepted as done | 18 of 103 receipts failed (17%), none from a clean run (measured); target 0 |
| Reliable | Changed-expectations report | Merged changes whose broken base tests no reviewer addressed | Not measured; 47 of 70 recent src commits removed test lines (measured) |
| Reliable | Verify on every run | Writable changes with a passing bound receipt | 104 of 831 used `--verify` (measured) |
| Reliable | Linked independent review | Runs with a parsed verdict on the merged tree | 0 linked; about 209 reviews by keyword (measured) |
| Reliable | Escapes after merge | Reverts and fix-forward commits within 14 days per merged run; 10% sampled audit | Not measured; record from PR 8 |
| Cost | Ledger cost field | Dollars per merged change | Not derivable today (no PR identity) |

## Rollout

Each PR is 200 to 400 lines with tests and its `docs/*.md` page, and is useful without the next.

1. **Clean, sanitized, tree-bound verify (advisory).** `verified` builds the exact change in a temporary detached worktree: the crew's commit for isolated crew; for shared crew, HEAD plus only its owned paths, so other crew's edits are excluded. It runs with a sanitized `env` (reuse `processes.capture(env=...)`). Receipt gains `tree_oid`, `env_hash` and `clean: true`. A shared crew whose change needs another crew's uncommitted files gets a failing clean receipt that names that dependency, and still an advisory one. Assignments and notices gain timestamps, so elapsed time per change can be measured. `wait` marks a receipt `stale` when the owned tree changed after `done`. Accept: a test that leaks `CAPTAIN_ROLE` passes clean; another crew's broken file does not fail this crew; stale after edit; nothing refuses `done`.
2. **Changed expectations and narrow tier.** New pure module `checkout/risk.py` classifies a diff (high: policy paths and gate config; low as defined above) and a runner that runs base tests against the new source in a clean worktree and lists broken and deleted tests. Shown in `done_summary`, `result show` and `do commit`. Accept: a modified test alone is not high; a renamed Makefile is high; an intended behaviour change lists exactly the broken test; replayed on the 70 recent commits, high stays near the measured 4.
3. **Linked review.** `crew --background --review-of ASSIGNMENT` records `review_of`, the author's `tree_oid`, both providers and models, and the parsed `VERDICT` line on the author's assignment; the reviewer task includes the changed-expectations list. Refuses the same provider and model unless forced. Accept: verdict parsed, missing verdict is `unparsed`, tree drift marks the review stale.
4. **Opt-in blocking on clean receipts.** `--verify-required` makes `done` refuse with `[verify-failed]` only on a failed clean receipt; a NOT RUN or non-clean receipt never blocks, it is reported. Default keeps today's behavior. Build after two weeks of PR 1 receipts show clean failures are real. Accept: clean fail refuses, a failure in a shared or unsanitized run does not, default unchanged.
5. **Run record and `captain run` (no owner yet).** Brief check, policy read, run worktree on branch `captain/<run-id>` (reuse `captain_worktrees` branch creation logic), author recruited owning `.`, `captain runs` listing, timestamps. The captain still steps it with `captain run next r7`. Accept: record round-trip, brief refusal, policy hash stored.
6. **Run owner and fix loop.** Detached owner on the `background.py` pattern runs commit, verify (clean tree), tier, review and up to `max_rounds` handoffs. Lifts `[worktree-handoff]` only for successive assignments of the same run. Accept: lost-owner test, resume from last stage, round cap, idempotent verify by `tree_oid`.
7. **Publish and CI watch.** `do pr` (push run branch, `gh pr create --draft`, recorded through `do.record`), and the owner's CI stage polling `gh pr checks` to a deadline. Accept: refspec refusal for non-run refs, `policy-missing` stop, mocked `gh` red and green paths.
8. **Merge by tier, off by default.** Labels, `gh pr merge --auto` for low tier when policy allows, a 10% sample flag, a doc page on the GitHub ruleset to pair with it. Accept: high never auto-merges, default off, sample recorded.

PRs 5 to 7 wait on decision 2. PR 8 waits on probe 6.

## What not to build

- A standing daemon, queue drainer or `/loop` babysitter. A user who wants polling schedules `captain run tick` with launchd or cron, as `docs/plugins.md` already advises for sync.
- A ticket tracker or Jira/Linear intake. `gh issue view` and free text first; a plugin point later if asked.
- Our own CI, merge queue, code owners or branch protection. GitHub has them.
- Containers or VMs per run. Document the shared-ports limit instead.
- Automatic rebase with conflict resolution. Stop on conflict.
- Auto-merge of anything that touches a gate file or a high path, ever.
- Model-judged risk tiers or model-graded verify. Code decides both.
- A tier rule that treats any edited or removed test as high. Measured, it would stop about 94% of changes.
- Blocking on a receipt from a shared or unsanitized run.
- Mutation testing, screenshot or video evidence stages in v1.

## Riskiest assumptions and cheapest probes

1. **Captain turns, not the user's reading, are the bottleneck.** Partly answered. In 77 saved Claude captain transcripts for this repo, crew notifications started 670 captain turns and user messages 503 (57% against 43%, measured, sorted by message text). So routine crew traffic is the larger share of captain turns, but not by a wide margin, and turn counts say nothing about waiting time. Still open: elapsed time per change, which needs the timestamps in gap 13.
2. **The 17% failed verifies are real failures.** Answered, mostly no. All 18 are in this repo; at least 8 reports say the suite passed in a clean or sanitized run or blame other crew or the environment; two failed the same 18 tests that pass sanitized. Hence PR 1 before any blocking.
2b. **A path-and-test risk rule is selective.** Answered, no. Of 70 src-touching non-merge commits on main since 2026-11-01: 66 modify an existing test file, 47 remove test lines, 4 touch gate config, 17 exceed 1,000 lines. "Modified test means high" stops about 94%. Hence changed expectations. New probe: replay the base-tests-on-new-source runner on those 70 commits and count how many lists are empty, and how many entries are import breaks rather than behaviour (inferred noise source).
3. **A fresh checkout verifies without setup.** Answered for this repo, yes. A fresh local clone of main with only `PATH`, `HOME`, `LANG`, `TERM` and a new `TMPDIR` set passed `make test`: 2,258 tests, 4 skipped, 5 min 16 s including environment setup (measured, one run; a clone, not a `git worktree`). Verify allows 540 s and the median receipt was 191 s, so clean runs cost more but fit. Projects needing `.env`, services or ports are untested.
4. **A second provider's review catches what verify misses.** Probe: replay a background review on this repo's 6 merged PRs plus 5 seeded bugs; count catches and false fails.
5. **Two fix rounds usually converge.** Answered as an upper bound. Follow-ups or answers per writable assignment: 0: 496, 1: 195, 2: 69, 3: 38, 4: 10, 5+: 24 (the buckets sum to 832 against 831 writable; not reconciled). 760 of them (91%) needed two or fewer. Follow-ups include permission answers, so true fix rounds are fewer.
6. **GitHub can hold the gate out of the PR's reach.** Probe: in a scratch repo, create a ruleset requiring a workflow from the default branch, open a PR that edits that workflow, confirm the old one still gates. Thirty minutes; also confirms the plan tier needed.
7. **Lifting `[worktree-handoff]` within a run is safe.** Probe: read why the worktree record pins `assignment_id` (`worktrees.reserve`) and write the failing test for a same-run handoff before PR 6.
8. **The owner can ring pane crew from a detached process.** Inferred from `runtime.herdr` being a plain subprocess. Probe: deliver one `tell` from a detached script to a pane crew.

## Gap-map corrections (read)

- Both maps treat auto isolation as live. `[crew] isolation_enabled = false` ships in `defaults.toml`, so `choose_checkout` returns shared before its overlap and no-`--owns` rules; "make it default to worktree" first needs that flag.
- "A completed assignment keeps edit" is narrower: after `done`, `check_action` allows edits only inside owned paths, with no auto-claim.
- The `created` and `creating` fields exist, but they are claim bookkeeping (`events.py`), not timestamps, so the lead-time gap stands.

## Decisions for the user

Only the ones that change what gets built. Defaults elsewhere (round cap 2, CI deadline 30 minutes, different-model reviewer, TUI first) stand unless you object.

1. **May a clean failing receipt ever refuse `done`?** It reverses the documented "verification never refuses done". Recommended: yes, opt-in per assignment (PR 4), never for shared-tree or unsanitized receipts.
2. **Build the runner (PRs 5 to 7)?** Recommended: decide after PRs 1 to 3. Have PR 1 also timestamp assignments and notices (gap 13), then build the runner if changes spend more elapsed time waiting on captain turns than on crew work or the user.
3. **Standing policy for outward actions.** Recommended: `[factory]` in `~/.captain/settings.toml` scopes push to `captain/<run-id>` branches and draft PRs; `captain run` is the concrete request; merge stays off.
4. **High paths for this repo.** Recommended: `native/approval.py`, `coordination/events.py`, `native/instructions.py`, `commands/do.py`, `.github/`, `Makefile`, `pyproject.toml`. Changed tests are not on the list.
