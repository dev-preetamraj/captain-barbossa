---
title: Placement
description: Configure declared tab shapes and understand crew fill order, resizing, overflow, and repacking.
section: Guides
order: 11
---

Declare tab shapes to control where foreground crew appear. This guide covers automatic placement, explicit splits, and what changes after dismissal.

## Herdr desktop app

App sessions use an explicit local space. They do not create a named TUI server or
apply tab shapes. Recruitment rejects a concrete split direction or pane ID. Where
the crew lands depends on the [desktop side panel](captain.md#desktop-side-panel):

- **Panel on.** Each foreground crew is a pane-less Core terminal that opens inline
  in the panel. Recruitment reports `Herdr app panel` as the placement source.
- **Panel off.** Each foreground crew is a new tab created with `tab.new` and
  `focus:false`. `--placement pane` falls back to a tab when `--direction` and
  `--split-pane` are omitted or `auto`. Recruitment reports `Herdr app tabs`.

Relayout and the TUI panel's embedded viewer are unavailable. Use
`captain focus NAME` or the desktop side panel to focus a crew's existing tab, or to
open a pane-less crew inline. If you move a tab, Captain uses its new placement
only after verifying the saved terminal incarnation and matching one local app
pane to the Core placement labels. Ambiguous or mismatched placement blocks input
and closure. See [app session limits](captain.md#start-in-the-herdr-desktop-app).

## Side panel crew server

In Herdr TUI, a captain launch with the [side panel](captain.md#tui-side-panel) starts or reuses a
named Herdr server owned by the Captain session. It runs headless with your
normal Herdr configuration and is listed by `herdr session list`. Each new
foreground crew gets its own detached tab there, not a tab in your visible
workspace. The layout shapes below and `--placement` do not choose its location.
Omit `--direction` and `--split-pane`: recruitment rejects split flags in this
mode. Background crew still have no pane.

Routing follows the current launch, not edits to settings. If you relaunch
without the panel, new foreground crew use normal placement in your workspace,
even if the session still has a crew server or a retained panel. Existing crew
keep their recorded server. See [Focusing crew](crew.md#focusing-crew) for how
`captain focus` handles crew on either server.

### Resume a session with the panel

Captain reuses a running server and creates a new crew workspace on it if the
recorded one was closed. If Herdr confirms the server is stopped, or the old
server never became ready, Captain cleans up the old session before creating a
new named server. An unclear status such as a timeout refuses the launch and
keeps the ownership record. Captain does not fall back to visible tabs if the
server cannot start.

A successful relaunch with the panel replaces the old panel only after the new
one starts; an older exit watcher leaves the new launch's resources alone. A
relaunch without the panel keeps an old panel if its crew server still needs it.
See [what captain exit frees](#what-the-captains-exit-frees) for retained crew
and server cleanup.

## Choose a shape

In Herdr TUI, automatic slots follow the declared grid rather than a minimum
pane size.

```toml
[placement]
captain_tab = [1, 2, 2]
crew_tab = [2, 2, 3]
```

Recruitment resolves all choices once under the crew metadata lock. In Herdr TUI,
flags override settings and split flags imply pane placement. With no placement setting, omitted
placement, direction and split target select the next automatic slot without a
picker. Agent comes from `[crew] agent` or `captain.json`; model comes from
`[crew] model`. The command prints these sources and rejects an invalid model
before any layout change. Explicit `--placement tab` rejects split flags.

## Reading a shape

An array is one tab, read left to right as columns. Each number is how many panes that
column holds, stacked top to bottom.

`captain_tab = [1, 2, 2]` is three columns holding one, two and two panes:

```text
+-----------+-----------+-----------+
|           |  crew 1   |  crew 2   |
|  captain  |           |           |
|           +-----------+-----------+
|           |  crew 3   |  crew 4   |
+-----------+           |           |
| dashboard |           |           |
+-----------+-----------+-----------+
```

- `captain_tab` shapes the tab the captain launched in. Column 1 is the captain alone,
  so its first number must be 1.
- `crew_tab` shapes every other tab.
- Crew a tab holds is the sum of its columns, minus the captain: `[1,2,2]` holds four,
  `[2,2,3]` holds seven.
- The dashboard is not a slot. It nests under the captain inside column 1 and is
  invisible to the grid.

### Column 1 of the captain's tab is the captain alone

`captain_tab[0]` must be 1. Automatic placement never stacks crew under the captain, so `[2, 2, 2]` is refused rather than clamped.

The reason is Herdr's: **it splits a pane, never a layout node.** `herdr pane split`
takes `--pane <ID>` with `--direction right|down` and has no whole-row form, and
`pane move --split right --target-pane <ID>` is pane-targeted the same way. While
column 1 is only the captain, the captain's pane *is* the row, so opening column 2 by
splitting it gives a full height column. Put one crew under the captain and no pane
spans the row any more: the next column opens beside part of column 1 instead of beside
all of it, and that crew still spans the full tab width beneath it. The declared shape
becomes unreachable rather than merely tight.

The dashboard is the one other pane in column 1, and it is not a slot: it nests inside
the captain's own share, so it costs the captain height and nothing else height or
position. That is why it stays while a stacked crew does not.

The default `captain_tab = [1, 2]` puts two crew beside the captain; `crew_tab = [2, 2]` holds four crew per additional tab. Set `captain_tab = [1]` to keep automatic crew out of the captain's tab. There are no `min_width`, `min_height`, or `[layout]` settings.

## Fill order

Breadth first: a new column opens before anything stacks. Walk rows top to bottom, and
within a row walk columns left to right, skipping any column that has no such row and
skipping the captain's own slot.

**`captain_tab = [1, 2, 2]`, four crew:**

| Crew | Slot | Split |
| --- | --- | --- |
| 1 | column 2, row 1 | captain's pane, right |
| 2 | column 3, row 1 | crew 1's pane, right |
| 3 | column 2, row 2 | crew 1's pane, down |
| 4 | column 3, row 2 | crew 2's pane, down |
| 5 | tab is full | overflow to another tab |

**`crew_tab = [2, 2, 3]`, seven crew:**

| Crew | Slot | Split |
| --- | --- | --- |
| 1 | column 1, row 1 | none: it takes the new tab's root pane |
| 2 | column 2, row 1 | crew 1's pane, right |
| 3 | column 3, row 1 | crew 2's pane, right |
| 4 | column 1, row 2 | crew 1's pane, down |
| 5 | column 2, row 2 | crew 2's pane, down |
| 6 | column 3, row 2 | crew 3's pane, down |
| 7 | column 3, row 3 | crew 6's pane, down |

## Slot to split mapping

Two rules cover every slot:

- **Opening a column.** Split the **top pane of the nearest open column to its left**,
  to the right. For column 2 that is the captain, or crew 1 in a crew tab.
- **Stacking in a column.** Split that column's **bottom pane**, down.

Top and bottom panes follow the recorded row order within each column. Repacking updates those rows, so recruitment order alone is not a permanent pane position.

### Ratios, so a declared shape looks declared

Herdr halves a pane unless told otherwise. Halving alone makes `[1, 2, 2]` come out
1/2, 1/4, 1/4 rather than in thirds, so the new pane's own split is only part of the
job: a split resizes the two panes it touches and never a sibling already on screen, so
the rest of the chain has to be resized after it.

Evening happens in two places, and resolving a recruit is not one of them.
Resolution reads workspace state without changing the layout, so a refused recruit leaves
the tab as it was. It only records the chain to even in the `Spot`. `agents.create_crew`
splits at the default ratio, then calls `Placement.even_new_pane` with the new pane.

The chain is the whole column for a down split, and the row of every open column's top
pane for a right split, with the new pane inserted right after the one it split. It is
read from the roster, so a tab that filled, emptied and refilled is evened as it
actually stands: a crew reopening a column a dismissal emptied lands in the middle of
the row.

Herdr rounds every nested split to whole cells, so a ratio computed from the pane count
drifts by a cell or two (a 234 column tab with three panes landed 77/79/78). The
evening reads sizes instead (`Placement.even_chain`):

1. **Read the live layout** (`pane layout`) for the chain's total width or height, and
   split it with `layout.even_shares`: whole cells that differ by at most one, the
   remainder going to the first panes. 234 columns over three panes is 78/78/78.
2. **Walk the chain left to right** (top to bottom for a column). For each pane but the
   last, re-read the layout, and if it is short of or over its share, resize its
   trailing edge by that many cells as a fraction of the cells from it to the chain's
   end. The target is aimed a quarter cell past the share, so Herdr's floor or round
   both land on it.

The dashboard never appears in a chain: it is nested inside the captain's slot, so the
captain's own right edge is still the column boundary, and column 1 has no second slot
for it to sit above.

**Herdr clamps a split ratio to 0.1-0.9.** A chain of 11 or more panes has no reachable
even share, and a resize Herdr declines cannot be retried. Neither costs the crew: the
pane already exists, and
the tab is left uneven with the reason on stderr.

```text
captain: tab not evened: Herdr cannot size 11 panes evenly in one tab: the smallest
share is outside its resizable range 0.10-0.90.
```

A forced direction that differs from the grid's implied direction carries no evening chain. If it matches the implied direction, the grid can still even the chain.

## Track occupied slots

Automatic placement reads the roster and Herdr's workspace pane listing, filtering out vanished panes before choosing a slot. It does not choose slots by measuring their dimensions; live dimensions are used later to even the new split. Tabs with legacy unmapped crew are skipped.

Each crew record gains its slot:

```json
{"pane": "w1:p7", "tab": "w1:t1", "column": 2, "row": 1}
```

To place a crew:

1. Pick the tab using overflow order and read its shape.
2. Count active crew per column in that tab.
3. Walk the fill order and take the first column whose count is below its capacity.
4. Derive the split from the column's recorded pane order.

Occupancy is a **count per column**, not a set of row numbers. Rows are a way to read
the shape, not an identity a crew keeps.

### What a dismissal frees

A dismissed crew frees a place and Herdr collapses its split. Repacking can then move a surplus pane into the gap, so the next recruit need not occupy the dismissed crew's old position.

For `[1, 2, 2]` filled with crew 1 and 3 in column 2 and crew 2 and 4 in column 3, dismissing crew 3 lets crew 4 move into column 2. The next recruit then takes column 3, row 2. Dismissing crew 1 instead renumbers crew 3 to row 1 before crew 4 fills the gap.

### Repacking after a dismissal

After any dismissal in a live workspace, the remaining auto-placed foreground crew are repacked into `captain_tab` first, then crew tabs in recruitment order using `crew_tab`.
Run `captain relayout` (Herdr TUI only) to repack manually, including after changing layout settings.
In a mixed roster, only default-server crew are repacked; crew with a recorded server endpoint stay put.
With the side panel on, repacking skips the captain's tab and uses crew tabs only.
Retained or deleted crew-server records do not disable repacking.
Each gap takes the last surplus pane from the last mapped tab; already packed panes stay put.
Herdr closes emptied trailing tabs automatically.

Collapsed columns are relabeled leftwards and surviving rows are renumbered without moving panes.
A same-tab move goes through a temporary tab because Herdr otherwise ignores it.
Moved panes keep their identities, both affected tabs are re-evened, and the dashboard stays under the captain.
Tabs containing hand-placed, background or non-crew panes are skipped entirely: neither filled nor drained.
The captain and dashboard never move as crew, and a failed move skips that crew without blocking dismissal.
A missing captain record or dead workspace prevents repacking without preventing dismissal.

### Evening out after a dismissal

Herdr hands a closed pane's space to the panes *after* it in its chain, which land
exactly on their new share; only the panes before it are left short. A dismissal is
therefore a recruit run backwards (`placement.even_after_close`): the plan is read while
the crew still holds its slot, applied once Herdr has closed the pane, and grows each
pane before it by the step `re_even` would have shrunk it by.

The chain is the crew's own column when the column outlives it, and the row of column
tops when its pane was the column's last, since Herdr then hands the whole column to a
sibling. A crew placed by hand holds no slot, so nothing in the grid moved and nothing
is resized.

Geometry is cosmetic and the dismissal is not: a plan that cannot be computed, or cannot
be applied, is noted on stderr and the crew is dismissed anyway. A pane Herdr reports as
`pane_not_found` skips the evening entirely, because Herdr rebalanced the tab when that
pane went.

### What the captain's exit frees

The captain's own pane is the user's terminal, so it stays. The exit watcher attempts to retire the session's crew and close its dashboard. Crew with unlanded owned work are retained rather than silently closed; managed writers whose shutdown is unconfirmed remain `cleanup_pending`.

Once a crew is confirmed stopped, unread mail is marked `bounced`, unfinished work is closed with the report `Crew stopped at captain exit.`, and the crew is marked `dismissed`. Isolated checkout results are collected before retirement. This cleanup is not a successful task report.

At exit, Captain stops and deletes the [owned crew server](#side-panel-crew-server)
when no crew remain on it. If unlanded work or failed retirement keeps crew on
that server, the exit message names them and the panel stays open so you can
reach them. After exit, dismissing the last retained crew lets Captain delete
the server and close the panel. If deletion cannot be confirmed, Captain retains
the server record for later safe cleanup. A session Herdr reports as already
removed counts as deleted.

A crew server that Herdr explicitly reports as not running confirms pane closure only after managed-writer shutdown is verified.
An unreachable or unclear server status does not authorize cleanup.
Server cleanup failures are recorded separately from lifetime, history and checkout results, so those results survive dismissal.
Crew-server panes and viewers still close through their recorded server when the captain's workspace is gone.
A dead crew server alone does not block session pruning; unresolved assignments, lifetimes, results and history still do.

`captain` execs the native CLI over itself, so there is no exit hook to hang this on. It
forks a watcher first (`launch.close_panes_on_exit`), which polls `getppid()` once a
second and runs the teardown once it has been reparented away from the CLI. Polling
rather than waiting on an inherited pipe is deliberate: a pipe is held open by every
descendant the CLI forks, so one backgrounded job would mean no teardown at all. The
watcher takes its own session (`setsid`), so closing the captain's pane cannot take the
teardown with it, and it only ever closes pane ids this session's own records name. A
pane already gone is not news, and Herdr closes a tab whose last pane goes with it.

It is best effort at both ends: a watcher that cannot be forked is reported and the
captain launches regardless (with the side panel on, the launch stops and closes the
panel instead), and a Herdr call that fails during teardown does not stop
the remaining panes from closing.

### Editing the shape mid-session

The new shape applies to the next placement. Crew already placed keep their panes. A
shape edited to be smaller than what a tab already holds simply reads as full until repacking. Run `captain relayout` (Herdr TUI only) to apply the shape to eligible existing crew.

## Tab overflow

In order, and the order is the roster's, not the screen's:

1. The captain's tab, if `captain_tab` has a free place.
2. Existing crew tabs, in recruitment order, first one with a free place.
3. A new tab, shaped by `crew_tab`, with the crew in column 1 row 1.

A new tab is created exactly as today, labelled with the crew's name, and its root pane
is the first slot rather than something to split.

## Override automatic placement

Precedence is unchanged, stated once:

```text
CLI flag  >  <project>/.captain/settings.toml  >  ~/.captain/settings.toml  >  shipped defaults.toml
```

- `--placement tab` opens a new `crew_tab` immediately, skipping steps 1 and 2 of
  overflow.
- `--placement pane` with `--split-pane <id>` and `--direction` splits exactly that
  pane that way, as now, with no reference to the grid.
- `--direction` alone, with an auto pane, overrides the direction the slot implies.
  The crew lands in the pane the grid chose, split the way the flag says.

An explicit split target or `--placement tab` leaves `column` and `row` unset, outside automatic slot accounting. `--placement pane` alone and a direction override without a named target still use the grid's slot.

## Herdr constraints

- **`pane move` inside one tab silently does nothing.** Re-nesting the dashboard
  and repacking within a tab therefore go out to a scratch tab and back, causing a visible flicker.
- **Splits are binary, one way, and pane-scoped.** `pane split` takes `right` or `down`,
  and the new pane always takes the far half of the *pane* named, never of its row or
  column. There is no insert before, no three way split, and no whole-row split, so a
  shape is only reachable as a sequence of splits. That is why fill order is fixed
  rather than chosen, and why column 1 of the captain's tab holds the captain alone
  as described above.
- **Panes can disappear between reads.** Automatic placement filters vanished panes from the workspace listing, but a later split can still fail if its target closes.

Automatic split targets come from crew records or the captain's pane, not arbitrary editor panes. Repacking additionally skips mixed or unverified tabs.

## Validation

Both keys must be a list of one or more whole numbers, each 1 or more, and
`captain_tab`'s first number must be 1: column 1 holds the captain alone.

A malformed array **fails the command** rather than falling back to the default. This
is a deliberate exception to the settings rule that a wrong-typed value is ignored: a
layout that silently ignores what you wrote is the bug people spend an afternoon on.
The error names the file it came from and the value it found.

```text
captain: [placement] captain_tab must be a list of whole numbers, each 1 or more,
like [1, 2, 2]. Got [1, 0, 2] from /Users/me/.captain/settings.toml: column 2 is 0.
```

```text
captain: [placement] crew_tab must be a list of whole numbers, each 1 or more,
like [1, 2, 2]. Got 'wide' from /Users/me/.captain/settings.toml: it is not a list.
```

```text
captain: [placement] captain_tab column 1 must be 1: it holds the captain alone, and
the captain's pane is never split in two. Got [2, 2] from
/Users/me/.captain/settings.toml. Put those crew in a later column, like [1, 2].
```

`config.lookup("placement", key)` returns the configured value; `layout.shape` then
checks that it is a non-empty list of positive integers, and that `captain_tab` leaves
column 1 to the captain, before using it.

## Reference

| `[placement]` key | Type | Default |
| --- | --- | --- |
| `captain_tab` | Non-empty list of positive integers, first entry `1` | `[1, 2]` |
| `crew_tab` | Non-empty list of positive integers | `[2, 2]` |

| Command or flag | Meaning |
| --- | --- |
| `captain relayout` | Herdr TUI only. Repack eligible foreground crew into current shapes |
| `crew --placement auto\|pane\|tab` | Automatic slot, pane placement, or a new tab |
| `crew --split-pane ID` | Explicit split target in this workspace |
| `crew --direction auto\|vertical\|horizontal` | Grid direction, right split, or down split |

Explicit flags override settings defaults.

## See also

- [Settings](settings.md)
- [Crew](crew.md)
- [Dashboard](dashboard.md)
