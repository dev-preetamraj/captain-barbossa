---
title: Settings
description: Configure captain and crew defaults with layered settings files and explicit overrides.
section: Guides
order: 14
---

Use optional settings files to share project defaults or set your own preferences across projects. No configuration file is required; missing files fall back to shipped defaults.

## Herdr desktop app behavior

Host detection needs no new Captain setting. In app sessions, foreground crew ignore
`[crew] placement` and TUI layout shapes. Concrete split requests fail. `[panel] enabled`
installs and selects the [desktop side panel](captain.md#desktop-side-panel)
at launch. With that panel on, crew are pane-less terminals that open inline in the
panel. Without it, crew open in unfocused tabs. The manual `panel` command is for
Herdr TUI only. If no panel opens,
`[dashboard] enabled` opens an unfocused Dashboard tab instead of splitting the
captain's pane. The app does not use `[dashboard] ratio`.

All provider, model, permission and checkout settings otherwise keep their normal
layering, except `[crew] transport`: in the app only pi crew use protocol transport,
and Codex crew use the pane transport. `HERDR_APP_HOME` selects the app control socket; the terminal's
`HC_TERMINAL_SOCKET` independently selects Core, and their placement labels must
agree. Do not fabricate either terminal identity.

## Where the files live

| File | Scope |
| --- | --- |
| `<project>/.captain/settings.toml` | This project only. Commit it to share the settings with the repo, or ignore it to keep them yours. |
| `~/.captain/settings.toml` | Every project on this machine. |
| `captain_barbossa/defaults.toml` | The shipped defaults, inside the installed package. The bottom layer, not meant to be edited. |

`defaults.toml` holds the shipped defaults and is their single source: the tier
table the code resolves against is read from it, and `captain init`
writes it back out with the values commented, so the defaults, the code, and the
template cannot drift apart. Editing the installed copy is not the way to change a
setting (an upgrade replaces it): write the key in one of the two files above.

The project root is the stable identity the rest of the CLI uses: `$CAPTAIN_PROJECT`
when a captain set it, otherwise the enclosing Git repository's main checkout,
otherwise the current directory. Validated linked worktrees share the main checkout's
project memory, session namespace and coordination locks. Existing worktree-local
state is reported rather than silently migrated. Submodules and separate-git-dir
checkouts keep their own checkout-local project identity; they are not canonicalized
to another checkout.

New sessions bind their execution checkout once. Project settings, repo memory and
rulebook inputs come from that checkout, even when a command runs from main. Shared
crew use it too; isolated crew are refused in a linked captain checkout. Missing or
replaced bound checkouts are refused, never redirected to main. Captain compares saved checkout identities by inode and ignores the device number, so a reboot that renumbers the volume does not make a checkout look replaced. Sessions predating
this binding continue to use their saved project root. Discovery does not make a
hand-made worktree owned or removable by captain.

`captain plugin add` writes `[plugins.NAME]` registrations to `~/.captain/settings.toml`.
Captain reads registrations and plugin context allowances from that file only.
Set `context_max_bytes` in the registration to approve an integer from 1 through 30,720 bytes per role.
The default is 16,384 bytes per role and all plugins share 32,768 bytes per launch.
See [plugins.md](plugins.md).

## Precedence

Settings resolve **per key**, not per file or per table:

```text
project key  >  global key  >  defaults.toml
```

A file that sets one key overrides only that key. Everything it leaves out keeps
falling back, so these two files:

```toml
# ~/.captain/settings.toml
[captain]
model = "strong"

[models.claude]
cheap = "sonnet"
```

```toml
# <project>/.captain/settings.toml
[models.claude]
cheap = "fable"
```

resolve to `[captain] model = "strong"` (only the global file sets it),
`[models.claude] cheap = "claude-fable-5-1"` (the project file wins), and
`mid`/`strong` still on their built-in defaults (neither file mentions them).

## Create a settings file

```sh
captain init            # writes <project>/.captain/settings.toml
captain init --global   # writes ~/.captain/settings.toml
```

`init` writes a template with every setting commented out at its current default, so
a freshly written file changes nothing until you uncomment a line. It creates the
`.captain` directory if needed and prints the path it wrote.

**Existing files are never modified.** If the file already exists, `init` leaves
it byte for byte untouched and says so. New defaults apply through settings layering;
add overrides manually when needed.

`init` needs no Herdr pane, so it works from any shell.

## What can be configured

The commented list of shipped keys and defaults is in
[`defaults.toml`](https://github.com/dev-preetamraj/captain-barbossa/blob/main/src/captain_barbossa/defaults.toml)
and is exactly what `captain init` writes. The tables cover:

- `[captain]`: the captain's CLI and optional starting model.
- `[crew]`: crew agent, placement, model, timeouts, checkout isolation, and
  `transport`: `"protocol"` (shipped) runs Codex through a captain-owned app-server
  with a native remote TUI pane, and pi through an authenticated extension socket
  alongside its native TUI. `"pane"` falls back to pane-driven Codex/pi.
  Claude, grok and background crew ignore it. In the Herdr desktop app only pi uses
  protocol transport. See [crew](crew.md).
- `[memory]`: whether `--scope user` preferences auto-load (`user_enabled`, which a
  project can set false) and their total size cap (`user_limit`, refused at 16000 or
  more so the 32000-character launch digest cut never reaches them). See
  [memory](memory.md#user-scope).
- `[profiles]`: `max_bytes`, the size cap on a rendered [skill profile](profiles.md).
  Recruitment presets in `[profiles.NAME]` tables were removed; pass flags instead.
- `[lifetime]`: managed-writer startup, termination and shutdown timeouts, plus polling interval.
- `[panel]`: automatic launch and display settings for the
  [captain side panel](captain.md#side-panel). See [side panel settings](#side-panel-settings).
- `[dashboard]`: automatic launch, refresh interval, pane ratio, context limit,
  and price-file override. See
  [dashboard](dashboard.md).
- `[placement]`: the captain-tab and crew-tab shapes. See
  [placement](placement.md).
- `[models.<provider>]`: the model behind each provider-neutral tier. See
  [models](models.md)
  for the full ID and alias reference, and `captain models` for what is installed now.

`[crew] isolation_enabled = false` is shipped, so every checkout is shared and an
explicit `worktree` request is refused. When enabled, `[crew] checkout = "auto"`
uses a detached Git worktree for writable recruits with no owned paths or ownership
overlap, and otherwise shares the captain checkout. `shared` and `worktree` force
the choice; isolation requires an ordinary Git checkout and cannot cover owned
paths outside it. `--checkout` overrides the setting.

CLI flags still win over settings for one invocation. An empty `[captain] model`
passes no model flag, leaving the choice to the native CLI. A tier resolves through
the matching `[models.<provider>]` table, including overrides. `pi` has no fixed
catalog: tiers use a recognized complete provider family or Gemini variants from `pi --list-models`, not a ranking of arbitrary authenticated models. Overrides use the `provider/model` IDs pi prints.

Dashboard `prices_file` expands `~`. Changing `interval` requires restarting the dashboard process, not the captain, because it reads the setting when its loop starts. A failure to open an enabled
dashboard prints a warning but does not stop the captain.

## Unknown and invalid values

| Situation | What happens |
| --- | --- |
| A tier value in `[models.<provider>]` that matches no known model | Kept literally and passed to that CLI as written, so a model newer than this release still works. |
| `[captain] model` that matches no known model | The launch fails, naming the options: `No claude model matches 'gigantic'. Tiers: cheap, mid, strong. Options: claude-haiku-5-5, claude-sonnet-5-5, claude-opus-5-5, claude-fable-5-1.` |
| `[captain] agent` outside `claude`, `codex`, `pi`, `grok` | The launch fails naming them, rather than trying to run it. |
| A value of the wrong type (`model = 123`, `enabled = "true"`, `interval = "5"`) | Ignored, and the setting falls back to the shipped default. Malformed `[placement]` shapes fail loudly. Nothing is coerced across types: a string is never read as a boolean or a number. The one latitude is an int where a float is wanted, so `interval = 5` works. |
| An unknown table or key | Ignored. A `[profiles.NAME]` table is a removed recruitment preset: it is ignored until `--profile NAME` selects it, and then fails. |

The difference between the first two rows is deliberate: a `[models.*]` tier is a
pass-through to the CLI, while `[captain] model` is resolved up front so a typo
fails loudly at launch instead of silently starting the wrong model.

## Malformed files

A file that is not valid TOML is an error naming the file, and no command runs with
half-read settings:

```text
captain: Could not read settings from /path/to/.captain/settings.toml: Expected ']'
at the end of a table declaration (at line 1, column 9)
```

An unreadable file (permissions, a directory in its place) reports the same way. A
file that simply does not exist is not an error: that is the normal case.

## Reference

| Table and key | Shipped default | Meaning |
| --- | --- | --- |
| `captain.agent` | Empty | Ask which native CLI to launch |
| `captain.model` | Empty | Leave the model to the native CLI |
| `crew.agent` | Empty | Follow the captain's provider |
| `crew.model` | `cheap` | Default recruitment tier |
| `crew.placement` | `auto` | Next available declared slot |
| `crew.transport` | `protocol` | Owned transport for foreground Codex and pi (pi only in the Herdr desktop app) |
| `crew.isolation_enabled` | `false` | Enable optional isolated checkouts |
| `crew.checkout` | `auto` | Checkout selection when isolation is enabled |
| `crew.wait_timeout` | `86400` | Default wait timeout in seconds |
| `crew.background_timeout` | `1800` | Background turn timeout in seconds |
| `profiles.max_bytes` | `4096` | Size cap in UTF-8 bytes for one rendered skill profile |
| `memory.user_enabled` | `true` | Load user preferences automatically |
| `memory.user_limit` | `4000` | User-preference digest character limit, below 16000 |
| `lifetime.startup_timeout` | `5.0` | Managed startup timeout in seconds |
| `lifetime.poll_interval` | `0.1` | Lifetime polling interval in seconds |
| `lifetime.terminate_timeout` | `5.0` | Graceful termination timeout in seconds |
| `lifetime.shutdown_timeout` | `5.0` | Shutdown observation timeout in seconds |

Dashboard, placement, model, and plugin defaults are listed on their own pages. `captain init` writes the full commented template without modifying an existing file.

### Side panel settings

| `[panel]` key | Shipped default | Meaning |
| --- | --- | --- |
| `enabled` | `false` | Open the side panel at terminal captain launch |
| `generated_notes` | `true` | Desktop Next tip requests may refill the generated tip pool with a model call; `false` uses bundled notes only |
| `ratio` | `0.7` | Herdr TUI only. Share of the split the captain keeps |
| `interval` | `1.0` | Herdr TUI only. Seconds between panel refreshes and viewer return checks |
| `query_timeout` | `0.5` | Seconds allowed per Git or Herdr snapshot query; not the per-file diff timeout |
| `git_recheck` | `60.0` | Seconds before repeating Git metadata and executable safety checks, including previously refused checks |

`enabled` and `ratio` apply on the next captain launch. `generated_notes` is read
on each note request and refill; see [generated notes](dashboard.md#generated-empty-state-notes)
for token costs. Herdr TUI reads its remaining settings when the panel starts,
so restart the TUI panel to apply changes. The desktop
mods set their own refresh intervals. Desktop Git reads still use `query_timeout`
and `git_recheck`. The ratio must be above 0 and below 1, and all three time values
must be positive.

## See also

- [Models and tiers](models.md)
- [Placement](placement.md)
- [Dashboard](dashboard.md)
- [Skill profiles](profiles.md)
- [Plugins](plugins.md)
- [Memory](memory.md)
