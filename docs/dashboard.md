---
title: Dashboard
description: Read current context, cumulative tokens, and estimated cost for the captain and crew.
section: Guides
order: 13
---

`captain dashboard` shows a plain-text usage table for users monitoring a session's captain and crew. It refreshes every 2 seconds by default.

## Open the dashboard

Run `captain dashboard` in a Herdr TUI or desktop app terminal. Use
`--interval SECONDS` to change the refresh cadence or `--once` to print one frame
and exit.

```sh
captain dashboard
captain dashboard --interval 5
captain dashboard --once
captain dashboard --refresh-prices
```

Set `[dashboard] enabled = true` in `.captain/settings.toml` to open
**Dashboard** at launch. Herdr TUI splits a pane below the captain. The Herdr
desktop app opens a separate tab without selecting it. Automatic launch is off
by default. `captain --no-dashboard` skips the dashboard for one launch.
On either host, a launch that opens the [side panel](captain.md#side-panel)
skips the automatic dashboard. You can still run `captain dashboard` manually.
See [settings](settings.md) for configuration.

```text
NAME    AGENT               STATUS   CTX NOW    CUM TOK  CUM $ $/h 10m
CAPTAIN claude/opus-5       idle     .....   7%   2.70M  $2.66   $1.84
Jack    codex/gpt-5.6-terra idle     #....  11%    130k  $0.07   $0.05
Will    claude/haiku-4-5    idle     ##...  31%    366k  $0.09   $0.00
TOTAL   -                   -        -            6.30M  $3.38   $1.89
TOTAL includes retired(1): 3.10M tok/$0.56; USD list est; rounded
```

## Rows and columns

A `CAPTAIN` row leads the table, followed by one row per crew in recruitment
order. Captain usage appears when the dashboard can read native usage data.
The dashboard reads the roster each frame, so new recruits appear on the next
refresh. Unavailable values show `-`.

- `AGENT` is `provider/model`, with a trailing `-YYYYMMDD` and the provider's
  own prefix dropped (`claude-opus-5` reads `claude/opus-5`). The model comes from usage evidence when available, otherwise the launch record.
- In Herdr TUI, the dashboard reads native `STATUS` from one agent list per frame. In app
  sessions, the dashboard reads status for the captain and pane-transport crew
  from their saved terminals. An unavailable terminal shows `-`. Background
  and protocol crew use their own execution state.
- `CTX NOW` is the context the last API call actually carried, as a percent of
  the model's window, with a five-cell bar rounded to the nearest fifth. Small
  usage stays visibly small: `.....   7%` is 7%, not an empty reading. It is a
  live reading and falls back to near nothing after `/clear`.
- `CUM TOK` is session-cumulative, all four token kinds summed over every API
  call so far, in `k`/`M`/`B` at three significant digits. It survives `/clear`:
  a crew that starts a new transcript keeps the spend from its earlier one.
- `CUM $` is cumulative USD, estimated from price data or reported by the native provider.
- `$/h 10m` is a rate, not a total: the turns in the trailing 10 minutes,
  extrapolated to an hour. The header names the window because the number alone
  does not, and a rate that never said which minutes it covered would be
  unreadable.

`$0.00` under `$/h 10m` is correct, not a broken column. It means that crew has
spent nothing in the last 10 minutes; it is not burning. That is exactly what
Will's row above shows: `$0.09` cumulative from work it already did, and a zero
rate because it has been quiet longer than the window. Cumulative usage remains while the rate falls as timestamped turns leave the window. Price updates or model changes can revise cost estimates.

Zero is not a placeholder for unavailable usage: `-` means
the value is unknown (no readable usage or no timestamped turns),
and `$?` means the price could not be resolved. So `$0.00` says "nothing", `-`
says "cannot tell", and the two are never interchanged.

## Cumulative usage and live context

`CUM` and `NOW` measure different things. One reply can require many API calls, repeatedly sending much of the same conversation, including cached input. Cumulative tokens can therefore exceed the context window without indicating a fault; current context can rise or fall as the conversation changes.

Dismissed crew get no row of their own. Their tokens and cost stay inside
`TOTAL` and are disclosed by the annotation under it;
with nobody retired it reads `TOTAL is session-cumulative; USD list est;
rounded`. So the cumulative `TOTAL` columns never shrink when someone is
dismissed, while `TOTAL $/h 10m` counts only the current roster and falls:
retired crew are not burning anything. A total built from partly unknown parts
keeps the known subtotal and marks it: it renders `$3.38+?` and ends its footer
with `+? incomplete`, rather than passing the subtotal off as the whole.

`CUM $` is not a bill. List-price estimates on a Claude or ChatGPT subscription describe what API usage would cost, not the amount charged to your subscription. Pi can supply its own native cost value instead of a LiteLLM estimate.

## Prices and context windows

Prices come from LiteLLM's `model_prices_and_context_window.json`, cached at
`~/.local/state/captain-barbossa/prices.json` (or the configured state root).
Passive usage reads use this cache without network calls, directory creation,
or cache writes, even when stale. `captain dashboard --refresh-prices` explicitly
opts into one background refresh attempt when the cache is missing or older than
a day; frames keep using existing data while it runs. Without cached prices,
money columns read `$?` rather than a confident `$0.00`.
Point `[dashboard] prices_file` at a JSON file of the same shape to override
it, for a negotiated rate or a model LiteLLM does not carry.

Context windows prefer the same LiteLLM data and fall back to a small bundled
table of the Claude models Captain launches, so `CTX NOW` still works on a cold
cache or offline. `[dashboard] context_limit` beats both, for a model neither
knows or to measure against a smaller ceiling than the model's own:

```toml
[dashboard]
prices_file = "~/prices.json"
context_limit = 225000
```

### Provider coverage

Claude usage comes from readable native transcripts. Codex pane-mode usage comes from rollout logs; protocol crew use their owner's cumulative snapshots. Pi usage is readable from recorded native sessions or protocol snapshots, so it is not inherently unavailable.

Pi transcript usage supplies cumulative tokens and native-reported cost, but not current context or a trailing rate. Pi protocol snapshots update after each completed turn, even while the run is still active, and can also supply context occupancy. Protocol snapshots currently provide no timestamped spend series, so their rate is unknown. Grok usage is not supported and remains `-`.

Protocol Codex cost prices cumulative totals at the current model, so a mid-session model change can skew that estimate. Context limits use a configured override first, then the native limit where supplied; Claude can use cached price data or the bundled fallback.

## Background jobs in a pi captain

A pi captain also shows its unfinished background crew in a list above the
editor, with no extra pane or process. The background-watch sweep that
already runs every 5 seconds refreshes it:

```text
 ⚓ Background crew
 ├─ working (1)
 │  └ ⠹ Jack  Find the slow path in the session prune loop
 └─ done (1)
    └ ✓ Will  Summarise the open review comments on the dashboard
```

Jobs are grouped by state as a tree, working first, then asked, done, failed,
cancelled and lost. A job whose watch stopped sits in its own
`working · watch stopped` group. Each group header carries its count; each row
shows a mark, the crew name and its task, cut with `…` to fit the terminal
width. Lines are cut to the terminal width, never wrapped.

| Mark | State | Color |
|---|---|---|
| spinner | `working` | accent |
| `?` | `asked` | warning |
| `✓` | `done` (finished, not yet delivered to you) | success |
| `✗` | `failed`, `cancelled` or `lost` | error |
| `!` | `working · watch stopped` group: the watch stopped on an error | warning |

The spinner only means a job is running with a live watch. It does not show
progress. Every other mark stays still, and the spinner timer runs only while
some job is working. Each frame is drawn from memory, so the job files are
still read only once per sweep. Colors come from the active pi theme.

A job leaves the list once its result is delivered and acknowledged. The list
and its timer go away when no jobs are left or the session shuts down. It
shows at most 8 jobs, working first, followed by `└─ +N more`. RPC clients get the same rows as
plain text, with a static `●` for working jobs and the task cut at 60
characters. In print and JSON modes, which have no UI, no list is shown and
watches still run.

## Pane layout

The frame fits the pane rather than wrapping. Short panes keep the column
labels, `TOTAL` and its annotation, and fold the crew that do not fit into one
`MORE(N)` row that sums exactly them; make the pane taller to see them
individually. Narrow panes drop the optional header line first, then shorten
model names, then the bar, then the `AGENT` column. The numbers go last.

In Herdr TUI, when a crew pane splits into the captain's own tab, the dashboard is re-nested
directly under the captain; otherwise splitting the captain sideways leaves
the dashboard stretched under both panes. Herdr can only reparent a pane by
way of another tab, so the pane leaves and comes straight back and the tab
flickers once. The dashboard pane is itself never chosen
as a split target for new crew.

## Herdr app Captain panel

With the [side panel](captain.md#side-panel) enabled, Huddle expands the captain
cards in the active space and collapses the others. Use a card's chevron to
expand or collapse it until you switch spaces.

If the Captain layout is already active, installing the panel reloads the running
mods by switching to the main layout and back. Captain then restores focus to the
previously focused pane.

The **Captain** tab appears only in a local space bound to a live captain.
Switching to a space without one hides the tab and its contents. Switching back
restores the space’s saved panel choice. When the captain exits to a shell, the
terminal tab shows the shell name instead of **Captain Barbossa**.

Click a crew avatar in Huddle to open its pane-less terminal or, for background
crew, its report. The inline terminal takes its frame styling from the main
terminal. While an inline terminal is open, the panel tab shows the crew name and
the header shows `Crew name | Captain title`. Reports render as Markdown, with raw HTML shown as
literal text. **Find in report** highlights a match; **Next** cycles through matches.
Click the same avatar again to restore the previous panel view without stopping
the crew. Dismissing the crew while its terminal or report is open returns to the Captain overview.

With no crew member selected, the **Captain** tab shows the active space, its captain,
and each crew member's status and task. Click a row to open the same terminal or
report as its Huddle avatar. The overview refreshes only while visible and marks
old data as stale. When release information is available, expand **What’s new in
Captain** to read the installed version's notes at the bottom of the tab. Long
notes scroll separately from the crew list, keeping the heading in view so you
can collapse them. The Captain tab stays available when the captain has no
crew. Its empty overview shows an engineering concept or Captain tip. Snapshot
failures remain distinct from an empty roster. Reopening refreshes the snapshot
before showing crew rows. Live terminal labels invalidate departed or replaced
native crew immediately.

### Generated empty-state notes

`captain --session ID panel-data note` serves a project-local pool of generated
plain-text tips without waiting for a model. The overview starts with a bundled
note. A click on **Next tip** takes one generated note if available. The overview
keeps the current note visible and ignores further clicks while the request is
pending. If the request fails or returns no new note, the overview shows a
bundled note different from the one on screen, if available. Rendering, polling
and reopening the overview consume no notes. Generated notes render as plain
text, never Markdown or links.

`[panel] generated_notes` defaults to `true`. Each refill uses one headless turn
on the captain provider's `cheap` tier, requesting 12 notes, at least nine about
general engineering concepts. Captain tips concern using Captain, not generic
advice. Invalid entries are dropped individually; valid concepts are retained,
with at most one Captain tip per three concepts. A refill starts when at most
three notes remain, with only
one turn running per project and at least five minutes between attempts. Sessions
and worktrees share the pool under the project state root, outside the checkout.
Unsupported providers, offline failures and invalid output retain the fallback.

Refills spend model tokens: typically hundreds to roughly 1,500 output tokens,
plus the prompt and up to 96 recent notes as input (potentially several thousand
tokens). Actual cost depends on the provider, model and retries; this is not a
hard token budget. No model turn runs for ordinary snapshot polling. To disable
refills and always use bundled notes, add this to your settings:

```toml
[panel]
generated_notes = false
```

## Reference

| Flag or `[dashboard]` key | Default | Meaning |
| --- | --- | --- |
| `--once` | Off | Print one frame without a refresh loop |
| `--interval SECONDS` / `interval` | `2.0` | Refresh cadence; restart the dashboard process to reread the setting |
| `--refresh-prices` | Off | Request a background price-cache refresh in the running dashboard |
| `enabled` | `false` | Open a dashboard pane (TUI) or tab (desktop app) at captain launch |
| `--no-dashboard` | Off | Skip the automatic dashboard for this launch |
| `ratio` | `0.8` | Share of the TUI split kept by the captain |
| `context_limit` | `0` | Context-window override; zero derives a limit |
| `prices_file` | Empty | Optional LiteLLM-shaped JSON price file; expands `~` |

`--once` takes the read-only frame path and does not perform `--refresh-prices`. Failure to open an automatic dashboard is reported without preventing captain launch.

## See also

- [Settings](settings.md)
- [Context and cost](context-cost.md)
- [Placement](placement.md)
