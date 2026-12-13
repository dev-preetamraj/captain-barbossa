# Desktop panel installation and terminal navigation

## Installation

`workspace/app_panel.py` is the app presentation strategy. With `[panel] enabled`,
it clones `layouts/main.json` and the complete `mods/sheet-tabs/` directory from
`HERDR_APP_HOME` (default `~/.config/herdr-app`) into personal Captain assets.
It never edits shipped originals or Herdr's `layouts/.state/` files.

The personal layout replaces the left sidebar's Agents block with
`captain-side`, retaining its props. The sidebar top, Spaces and footer still
use `sheet-side`. Huddle cards nest crew under their captain and retain
non-Captain agents in the upstream list. On the right, Files is unchanged,
Changes uses `captain-changes`, and the `captain` stack child contains `crew-detail`
for the Captain overview and background reports, plus a hidden `crew-live` column.
The `crew-detail` ID remains, but there is no crew details screen. `crew-live`
contains `crew-live-head` and the native `crew-agent` block (`{agent: "focused"}`).
The `captain-tabs` patch adds Captain, including its responsive
width budget and icon, without changing the shared Files/Changes preference.
Existing per-space panel selection and toggle behavior comes from the upstream
clone.

`captain-panel.json` in appHome records the Herdr `--version` output and SHA-256
hashes of installed files. Every launch builds the desired assets from current
upstream sources and bundled patches, so Herdr upgrades and Captain asset updates
both refresh untouched generated files. Every upstream anchor must match exactly
once. Unknown upstream layouts/anchors, symlinks, unowned destination files, and
modified installed files cause a warning and no layout switch. All conflict checks
precede destination writes. Disk failure can leave partially written files, which
are conservatively treated as edited on the next launch; there is no automatic
rollback or destructive repair. Obsolete generated files are retained.

When `captain` is already active, installation cycles through `main` and back to
reload running mods, then restores the saved pane focus.
Successful installation switches to `captain`, selects Captain and shows the sidebar
through the saved app socket after checking the captain terminal identity. A real
app panel suppresses the dashboard just like a TUI panel. Failed installation
leaves the current layout selected and falls back to normal no-panel dashboard
behavior. The returned `app_panel` launch record has no TUI pane identity.

Bundled mods are installed from `workspace/herdr_app_mods/`.

## Session discovery contract

The mod reads `appHome()/data/captain-crew/sessions.json`, an object keyed by space
ID. Each entry contains:

```json
{
  "project": "/absolute/checkout",
  "session": "session-id",
  "argv": ["/exact/python3", "-P", "-m", "captain_barbossa"],
  "ended": false,
  "generation": "unique-panel-launch-token"
}
```

The launcher writes it under the same app-home lock as installation. The current
space selects the binding. The mod must stop polling ended entries and re-read the
registry when the active space changes. Invoke the recorded executable and argument
array with `exec`, using `cwd: binding.project`, and append
`["--session", binding.session, "panel-data", operation, ...arguments]`.
There is no `--project` flag. See the [panel-data contract](herdr-app-panel.md)
for operations and responses.

For session-less Changes and diff requests, the installer also writes
`appHome()/data/captain-crew/captain.json` with
`{"argv": ["/exact/python3", "-P", "-m", "captain_barbossa"]}`. Run the
session-less operation with that argv and the selected space's local checkout as
cwd. This generated file is covered by the asset manifest; `sessions.json` is
managed separately and is not hashed.

`commands/launch.py` persists the binding identity in `captain.json`. Its existing
forked exit watcher marks the matching registry entry ended even if crew cleanup
fails. Launch failure also marks it ended. The generation token prevents an older
watcher from ending a resumed session's newer binding. No `atexit` hook is used:
the native CLI replaces the launcher with `exec`. A killed exit watcher can still
leave stale state; the registry is discovery metadata, not terminal authorization.

## Terminal navigation

Background crew use the report view through `shared('captain.selected')`. The
selection identifies the captain, session, space and crew incarnation and saves
the previous panel state. Live crew use `panel-data terminal` for a fresh identity
check. If the terminal already has a pane, the avatar focuses that pane. For a
pane-less terminal, Huddle runs `agent.focus` and only reveals the inline block
once Herdr reports the verified crew as the shown agent. The installer derives
the block's frame from the cloned main pane, including its pane-gap style options.

Clicking the same avatar again or dismissing an open crew view restores the
previous panel view in the same space. Dismissing the selected crew returns to
the Captain overview. The Captain tab remains available with no crew.
Hiding the inline block when its target is no longer verified avoids showing the
captain as the agent block's fallback. Selection is display
state, not authorization; in-flight results are discarded on selection or
session changes. Clicks use layout visibility and selection commands, never
runtime `layout.set`, so installer hashes remain valid.

## Verification

Installer unit tests use temporary `HERDR_APP_HOME` directories and mocked app
sockets. They cover cloning, version refresh, hash preservation, upstream drift,
symlinks, session generation fencing, activation and no-switch failure behavior.
The launch tests cover dashboard suppression without TUI calls.

The optional `HERDR_APP_TEST_SOURCE` test copies upstream assets read-only from
that source home, installs into its temporary `HERDR_APP_HOME`, and runs
`herdr-app check` on all four installed mods. This checks initial native render
construction, not live focus interactions.
