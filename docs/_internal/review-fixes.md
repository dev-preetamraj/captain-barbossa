# Review fixes

All source paths below are relative to `src/captain_barbossa/`.
Confirmations are from code inspection, not executed reproductions; write the regression tests before each implementation.

## Round A: safety and bugs

### A1: protect claimed files from Git discard

Problem: confirmed at `native/approval.py:842-850`, where checkout and restore pathspecs set `writes` but not `overwrites`, bypassing loss checks for auto-claimed dirty files.
Trace: `coordination/events.py:424-485` auto-claims native edits, then `permission_decision` at `:250-272` passes those claims through `judged` at `:334-342`, but `native/approval.py:1185-1205` invokes recoverability checks only for deletes or overwrites.
Fix: classify both pathspec forms as whole-file overwrites as well as writes, reusing `_judge_deletes` and `events.judged` while preserving explicitly assigned-path semantics and exact-command grants.
Regression: in `tests/test_permission_effects.py`, auto-claim a tracked file with user changes through an in-place native edit, then assert checkout and restore are denied without a grant, clean recoverable paths remain allowed, and an exact grant is consumed once.
Size: 2 points.

### A2: fail closed on uncertain Make recipes

Problem: confirmed at `native/approval.py:1326-1378`, where unreadable Makefiles become empty recipes and include or other unsupported directives can hide executable recipes.
Trace: `_classify` at `:644-647` grants the test action to `make test`, and `_judge_one` at `:1252-1257` accepts the empty result from `recipe_flag`, so an included-only test target can pass the native hook gate.
Qualification: `coordination/protocol.py:534-540` rejects an included-only verification target at assignment creation, but a locally declared `test` with included prerequisites or later Makefile changes still reaches the vulnerable verification gate at `:559-577`.
Fix: return `None` on read failure, includes, unsupported execution-affecting directives or expansions, and unresolved requested goals, retaining only the explicitly understood static recipe subset rather than implementing Make evaluation.
Regression: in `tests/test_permission_effects.py`, deny included-only `make test`, optional includes, unsupported directives and read failures while allowing a simple static test recipe; in `tests/test_verified_done.py`, record NOT RUN for a declared test whose included prerequisite hides a flagged command.
Size: 3 points.

### A3: tolerate non-UTF-8 command output

Problem: confirmed at `foundation/processes.py:58-77`, where strict text decoding can escape `coordination/protocol.py:585-589` and prevent a verification receipt.
Fix: pass `errors="replace"` only in text mode so `capture(text=False)` still returns bytes, leaving timeout and process-group cleanup unchanged.
Regression: in `tests/test_verified_done.py`, run a local verification recipe emitting invalid bytes on both streams and assert done records its exit and replacement text; cover the same output through do run in `tests/test_do.py` and retain binary output coverage.
Size: 1 point.

### A4: serialize launch-record updates

Problem: confirmed at `transport/protocol_state.py:124-125`, where concurrent read-modify-write updates can erase `owner_stop=True` from `coordination/protocol_owner.py:132-137`.
Fix: add a dedicated launch-record update lock to `paths` and hold it across the read, merge and write, never using `launch_lock`, which recruitment holds while waiting for listening at `coordination/protocol_owner.py:200-225`.
Regression: in `tests/test_protocol_owner_lifetime.py`, synchronize concurrent stop and owner updates and assert both fields survive, then verify startup can publish listening while the recruiter holds `launch_lock`.
Size: 2 points.

### A5: preserve mail when owner state is unreadable

Problem: confirmed at `coordination/protocol.py:1183-1194`, where unreadable owner evidence produces empty command states and bounces queued mail.
Fix: return immediately when `owner_gone` returns `unreadable`, without locking or modifying mail, receipts or attempts.
Regression: in `tests/test_protocol_crew_mail.py`, make owner evidence temporarily unreadable, assert queued mail is byte-identical, then restore evidence and verify consumed mail is receipted normally.
Size: 1 point.

### A6: stop waiting for a lost Codex owner

Problem: confirmed at `protocol_view.py:29-36`, where the attachment loop only reads persisted terminal states and misses an owner that vanished before `tui_ready`.
Fix: use `protocol_state.status()` and its terminal-state tuple plus `lost` inside the wait loop, preserving normal attachment and sanitized diagnostics.
Regression: in `tests/test_codex_tui_attaches_at_first_turn.py`, remove owner liveness before readiness and assert pane returns without exec or further polling, while a live owner still attaches after readiness.
Size: 1 point.

### A7: reap timed-out subprocess groups

Problem: confirmed at `commands/agents.py:807-814`, `native/native_history.py:449-456` and `checkout/worktrees.py:40-59`, where subprocess.run timeouts can leave descendants running.
Fix: route these calls through `processes.capture`, adding an optional complete environment argument that preserves its current default but does not merge inherited variables into the sanitized worktree environment.
Preserve each caller's timeout, cwd, binary-output contract, error prefix and cleanup outcome, including the pending native-delete timeout classification through a structured timeout cause.
Regression: in `tests/test_protocol_crew_recruit.py`, `tests/test_native_history_cleanup.py` and `tests/test_worktree_lifecycle.py`, use local children that spawn a TERM-ignoring descendant and verify both processes disappear after timeout, environment isolation remains intact and cleanup stays retryable.
Size: 5 points.

### A8: refuse unsupported plugin registration layout cleanly

Problem: confirmed at `commands/plugins.py:647-654`, where a valid inline-table registration has no matching section header and raises StopIteration.
Fix: give `next` a default and raise CaptainError directing manual editing before any settings or plugin artifacts change, reusing the existing safe-edit error style.
Regression: in `tests/test_plugin_mirror_publication.py`, remove an inline-table registration and assert a controlled error with unchanged settings and artifacts, retaining ordinary section-header removal coverage.
Size: 1 point.

### A9: let owners outwait brief liveness probes

Problem: confirmed at `coordination/protocol_owner.py:264`, `coordination/background.py:288` and `lifetime.py:786`, where nonblocking owner acquisition can lose to a probe in `transport/protocol_state.py:210-220`, `coordination/background_state.py:39-79` or `lifetime.py:847-855`.
Fix: use a short bounded `store.lock` wait for owner acquisition only, preserving nonblocking probes, duplicate-owner rejection and the existing intent or claim checks.
Regression: in `tests/test_protocol_owner_lifetime.py`, `tests/test_background_crew.py` and `tests/test_interactive_lifetime.py`, hold each probe lock briefly across startup and verify the owner claims after release, while a real competing owner still prevents a second claim within the bound.
Size: 3 points.

### A10: always clear an enabled Linux subreaper

Problem: confirmed at `lifetime.py:561-566`, `:668-675` and `:711-716`, where baseline failure or a missing guard bypasses subreaper reset; `claim` at `:800-805` also skips shutdown without a guard.
Fix: track successful subreaper enablement independently of the baseline and route missing-guard and failed-start cleanup through the same shutdown finally block, including claim cleanup when only the subreaper was enabled.
Regression: in `tests/test_interactive_lifetime.py`, exercise baseline failure, guard spawn failure, successful shutdown and repeated cleanup, asserting each successful enable is cleared once and uncertain shutdown never creates a success receipt.
Size: 3 points.

## Round B: hot paths

### B1: resolve configuration provenance only when needed

Problem: confirmed at `foundation/config.py:148-156`, where each successful numeric lookup rereads settings through `source`, including lifetime poll sleeps at `lifetime.py:823`, `:1003` and `:1110`.
Fix: validate the cached lookup first and call `source` only when constructing its range error, reusing `in_range`; in `commands/profiles.py:29`, move provenance lookup into invalid-field branches but retain `:43` for effective-profile source output.
Regression: in `tests/test_config.py`, assert repeated valid numeric lookups cause no settings rereads and invalid values still identify the source; in `tests/test_recruitment_profiles.py`, preserve effective source output and invalid-profile diagnostics without redundant validation reads.
Size: 2 points.

### B2: bypass CLI imports for module-entry hooks

Problem: confirmed at `__main__.py:3`, which imports the full CLI before the existing fast dispatch at `cli.py:520-525`; the supplied timing comparison was not remeasured.
Fix: recognize only an initial `hook` argument before importing cli, call `events.append_event` with the same remaining arguments and exit zero, preserving the existing CLI path for all other invocations and leaving every generated hook command byte-stable.
Regression: in `tests/test_startup.py`, exercise the module entry point in a fresh interpreter for stdin and argument JSON, assert hook dispatch does not import cli and retains error behavior, and verify ordinary invocation still dispatches normally.
Size: 2 points.

### B4: write history manifests only on change

Problem: confirmed at `native/native_history.py:249-264`, where ignored or duplicate events still rewrite the manifest.
Fix: take a deep snapshot of the loaded record before validation and observation under the existing lock, then write only if nested identity or failure evidence changed.
Regression: in `tests/test_native_history_cleanup.py`, assert ignored and repeated SessionStart events do not replace the manifest, while new identities, transcript changes and newly detected ambiguity are persisted.
Size: 1 point.

### B5: avoid unchanged protocol checkpoints

Problem: confirmed at `coordination/protocol.py:95-101`, where every successful checkpoint writes protocol.json, including polling at `:1551`.
Fix: compare a deep snapshot of the loaded state after yielding and write only on change, preserving initialization when the file is absent, locking and no write on exceptions.
Regression: in `tests/test_protocol.py`, assert unchanged checkpoints preserve file identity, nested changes persist, missing-state initialization still occurs and exceptions leave disk unchanged; retain poll behavior coverage in `tests/test_wait_tail.py`.
Size: 2 points.

### B6: bound hook-log reads under the event lock

Problem: confirmed at `coordination/events.py:640-660`, where every hook parses the complete event log for sequence allocation and grant reuse.
Fix: read backward in bounded byte chunks from the locked descriptor for the latest valid incarnation sequence, scanning a bounded suffix for PermissionRequest matching through the existing `pretool_decision` rules at `:486-516`.
Preserve monotonic sequence checks, complete-line handling, malformed-line tolerance and consumed-grant matching; if the sequence cannot be established within the bound, fail closed, and never reuse a grant whose matching evidence is outside the suffix.
Regression: in `tests/test_native_event_log.py`, cover large logs, malformed or partial tails, concurrent appenders and replay rejection; in `tests/test_crew_grants.py`, cover interleaved calls, Codex turn matching, consumed grants and matches beyond the scan bound.
Size: 5 points.

## Pi crews

### P1: nudge pi crews to file done

Problem: confirmed at `native/pi_history.py:51-69`, where the crew extension forwards only PreToolUse, so a pi crew can end its turn without `done` and the captain receives nothing; `coordination/events.py:720` already blocks Stop for Codex and protocol crews.
Fix: on pi's `agent_before_settle`, send a Stop event to the existing hook through the `HOOK_BLOCK` spawnSync call, with `stop_hook_active` true after the first nudge; on a `block` reply return the reason as a `custom_message` with `continue: true`, reset the guard in `before_agent_start`, and let the turn settle on any hook failure.
Add `pi` to the Stop condition at `coordination/events.py:720` so pane-transport pi crews get a decision, not a mail receipt.
In `native/instructions.py:145`, tell crew to run done before printing the same report.
Update the "pi cannot block" lines in `docs/assignments.md:91`, `docs/crew.md:257` and `README.md:265`.
Regression: in `tests/test_stop_hook.py`, cover a pi protocol crew Stop block, `stop_hook_active` returning `{}`, a pi pane crew getting a decision with no mail receipted, and the generated extension under node continuing once, then settling, and settling when the hook fails.
Size: 2 points.

## Deferred

### B3: shorten the graceful-stop wait

Problem: the full wait is confirmed at `lifetime.py:679-684`, but `_guard` at `:1067-1148` deliberately survives TERM and native exit until final group KILL.
Decision: retain the existing timeout because `_children` at `:229` is Linux-only and `_DescendantScan` at `:400` is a Darwin escape detector, not an existing cross-platform proof that only the guard remains.
No new enumeration code or implementation is planned; any future optimization must prove native exit and guard-only membership before early KILL while preserving kill-before-reap ordering.
Future regression: extend `tests/test_interactive_lifetime.py` to distinguish guard-only shutdown from a live descendant before reconsidering this change.
Size: 0 points in this plan.

## Work order and commits

Keep Round A ahead of Round B, with A3 before A7 and A9 before A10; each line below is one logical commit including its focused regression tests.
Update the existing user-facing docs page in that same commit whenever a fix changes documented approval behavior, command output or errors.

1. A1: `fix: guard claimed files against git discard`.
2. A2: `fix: reject uncertain make recipes`.
3. A3: `fix: replace invalid bytes in captured command output`.
4. A4: `fix: serialize protocol launch updates`.
5. A5: `fix: retain mail when owner evidence is unreadable`.
6. A6: `fix: stop codex attachment waits after owner loss`.
7. A7: `fix: reap timed-out native and worktree process groups`.
8. A8: `fix: report unsupported plugin registration layouts`.
9. A9: `fix: retry owner locks held by liveness probes`.
10. A10: `fix: clear subreaper state after failed managed launches`.
11. B1: `refactor: defer configuration provenance reads`.
12. B2: `refactor: dispatch module hooks before importing the cli`.
13. B4: `refactor: skip unchanged native history manifests`.
14. B5: `refactor: skip unchanged protocol checkpoints`.
15. B6: `refactor: bound hook event log reads`.
16. P1: `fix: nudge pi crews to file done before settling`.

## Done check

Run focused regressions after each change, then run `uv run --locked pre-commit run --all-files --hook-stage pre-push` after the complete implementation.
Confirmed: A1-A10, B1-B6 and P1, with B3 deferred rather than implemented and no findings dropped.
Planned total: 36 points, comprising 22 points for Round A, 12 points for Round B and 2 points for P1, excluding B3.
