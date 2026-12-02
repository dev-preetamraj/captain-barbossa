---
title: Assignments and mail
description: Follow the assignment lifecycle from questions and durable mail to verified reports and acknowledgements.
section: Concepts
order: 6
---
An assignment is a task with ownership, action grants, at most one pending question, and an explicit completion report. Captains and crew use this protocol rather than treating native inactivity as completion.

## Create an assignment

```sh
captain crew Jack --task "Fix the parser" --owns src/parser.py \
  --allow edit --allow test --verify test
```

Each recruit receives separate incarnation, assignment, and message IDs. Active overlapping ownership in the same checkout is refused. With isolation enabled, automatic checkout selection can put overlapping writers in separate worktrees.

## Questions and completion

These commands run in the crew environment:

```sh
captain check Jack edit src/parser.py
captain ask Jack "Which behavior is intended?"
```

After asking, the crew stops and waits. Only one question may be pending. The captain answers the exact question and assignment:

```sh
captain answer Jack <question-id> "Keep existing behavior" --assignment <assignment-id>
```

The crew records completion with a required report:

```sh
captain done Jack --report "Changed src/parser.py; focused checks pass; no remaining work"
```

`done` refuses an unanswered question or mail body not yet served. It receipts already landed mail. A report is completion evidence; a provider's idle or turn-complete event is not.

New crew use launch-bound `CAPTAIN_ASSIGNMENT` and `CAPTAIN_INCARNATION` for implicit IDs on `ask`, `done`, and `check`. Stale names, assignments, incarnations, and question IDs fail. Replacement assignments require their new explicit `--assignment ID`.

### Verified completion

`--verify TARGET` on `crew` or `assign` records a root Makefile target and requires test permission. At completion, the current recipe must pass the crew gate for `make TARGET`; today `make test` is the supported target. Otherwise the receipt says `NOT RUN` with its reason.

Verification runs in the crew checkout and records exit code, duration, output tail, and a full session log. Failure is recorded rather than refusing completion. The receipt leads the wait delivery, and report lines beginning `[verify]` are quoted to distinguish them from receipts. Background crew cannot use verification targets.

## Wait and acknowledge

```sh
captain wait Jack --json
captain wait Jack --json --ack <delivery-id> --timeout 0
captain wait --all --json --timeout 0
```

Notifications carry `status`, `delivery_id`, `crew`, `assignment_id`, and a summary. Each pending notification repeats with the same ID until acknowledged. Acknowledging can surface the next queued notice, so inspect the response too.

Acknowledging final `done` returns `idle` with the text equivalent “done acknowledged; dismiss or hand off”. Waiting again on a fully acknowledged completed assignment fails. A timeout has no delivery ID and says nothing about completion.

`wait --all` scans the fleet and returns a `deliveries` array in JSON. It never acknowledges; use a named wait for each ID. A crew whose pane cannot be read is an `error` delivery with an ID like any other; once acknowledged it is not reported again until a pane read succeeds. A fleet timeout returns an empty array. `--timeout 0` polls once.

### Blocked and dead crew

Pane transport can emit `needs_attention` with a sampled screen when Herdr reports a blocked agent or landed mail has not started a turn within 60 seconds. Repeated evidence of the same block does not produce repeated notices. Inspect the pane rather than typing approval keys into it.

A pane confirmed gone after work started produces `[crew-gone]`; an unreadable status is not proof it is gone. Protocol transport uses owner and native protocol evidence instead of treating the viewer pane as the writer. Background failures, timeouts, cancellation, and lost owners produce error outcomes, not successful reports; so do a recruitment that fails before launch (`failed`) and a crew stopped at captain exit (`cancelled`), and `recover` lists each with its outcome.

### Automatic watches in a pi captain

A pi captain owns one watch per unresolved assignment, foreground or background. It reconciles on startup/reload, after tool results, and every five seconds. Expiry renews silently; acknowledgement or dismissal retires coverage. Replacement assignments cancel their predecessor's watch.

`captain_wait` is optional for retrying a failed watcher or pausing coverage with `cancel:true`. A pause lasts until manual rearm or session restart. Watch failures report degraded supervision instead of silently losing coverage. Delivery is acknowledged only after pi history proves ingestion; uncertain ingestion is not automatically resent.

A pi captain uses nonblocking shell polls rather than blocking shell waits. Other captain providers still need native background waits; they have no equivalent continuous automatic captain-side watcher.

## Mail and delivery

`assign`, `tell`, and `answer` first write durable mail. Transport then delivers it:

- Protocol crew receive mail through their managed owner's native bridge and delivery journal.
  The 64 KiB record limit includes command metadata and uses the compact UTF-8 JSON stored on disk.
  The pi bridge counts UTF-8 bytes and rejects an individual command over 64 KiB, including framing, while keeping the crew connected.
  Commands that arrive together each have their own 64 KiB allowance.
  A journal warning identifies an incomplete or malformed line by byte offset.
  Delivery tracking uses the remaining complete records.
- Pane-mode Claude receives bodies through native hooks. Its terminal doorbell carries a fixed wake line, not the message.
- Other pane-mode providers receive the body on the first ring. A landed retry is content-free. `inbox` remains a manual re-read and receipt writer.

```sh
captain inbox Jack
```

Claude crew receive mail through their own hooks; one hook delivery carries the oldest whole messages that fit under Claude Code's context limit (about 9,000 rendered characters), and the rest arrive with the next hook.
Busy panes hold mail until a turn boundary. Pane doorbells respect startup grace, approval prompts, drafts, and unreadable composers. A hold does not authorize typing over a human draft, however old it becomes. Held or bounced delivery is surfaced rather than treated as successful work. Only unread mail bounces: a failed doorbell retry for mail the crew already read keeps its receipt and is reported once as `[crew-gone]`.

Claude Stop hooks, and trusted supported pane-mode Codex hooks, block unfinished assignments with no pending question and unread mail.
Recursive Stop calls and hook errors fail open.
Pi checks the same Stop decision before settling and requests one continuation when blocked.
The second check lets the turn settle, so explicit `done` remains required.

## Follow-ups and handoffs

```sh
captain tell Jack "Also document the edge case" --assignment <assignment-id>
```

`tell` appends to the active assignment without replacing task, ownership, or grants. Repeating the text of an earlier follow-up on the same assignment is refused with `[duplicate-message]`, naming the earlier message and its state; a `tell` interrupted before its mail was written completes on retry. Use `answer` for a question, not `tell`.

After a completed report and all notifications are acknowledged:

```sh
captain assign Jack --task "Document the parser" --handoff <old-assignment-id> \
  --owns docs/parser.md --allow edit
```

Omitted ownership or action lists inherit from the prior assignment. One-shot exact-command grants do not. Rerunning the identical handoff while its successor is unfinished resumes delivery to that successor instead of starting another; a different request is refused with `[handoff-started]` and the live assignment ID. Isolated worktrees require a fresh recruit rather than handoff. Background crew cannot receive follow-up mail or another assignment. Legacy records without incarnations must be dismissed and replaced.

## Reference

| Command or option | Purpose |
| --- | --- |
| `check NAME ACTION [PATH ...]` | Validate work permission without executing it |
| `ask NAME QUESTION` | Record a question and wait for the captain |
| `answer NAME QUESTION_ID MESSAGE --assignment ID` | Answer a pending question |
| `done NAME --report TEXT` | Record explicit completion |
| `tell NAME MESSAGE --assignment ID` | Append a follow-up |
| `assign NAME --task TEXT --handoff ID` | Start a replacement assignment |
| `--verify TARGET` | Gate-checked Makefile completion receipt |
| `wait NAME --ack ID` | Acknowledge one notification |
| `wait --all --json` | Read fleet deliveries without acknowledging |
| `[crew] wait_timeout` | `86400` seconds by default |

Notification statuses include `asked`, `awaiting_approval`, `needs_attention`, `done`, `held`, `bounced`, and `error`. `timeout` and final-acknowledgement `idle` are replies, not new completion deliveries.

## See also

- [Crew](crew.md)
- [Ownership and guardrails](ownership.md)
- [The captain](captain.md)
- [CLI reference](cli.md)
