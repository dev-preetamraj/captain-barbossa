---
title: Plugins
description: Register organization plugins that supply launch context and crew command denials, or implement the plugin protocol.
section: Guides
order: 15
---

Plugins are executables that supply organization context and crew command denials without a Captain fork. This guide covers registration for users and the protocol for plugin authors.

## Using a plugin

Register an executable once:

```sh
captain plugin add example /usr/local/bin/example
```

`add` runs the plugin's `hello`, refuses with one line when captain and the plugin share no version, appends a table to `~/.captain/settings.toml`, then runs a first sync.
A failed first sync does not undo registration. Pass `--required` to block launch when negotiation records a plugin incompatibility; it is not a guarantee that fresh, unexpired context will always be available.

```toml
[plugins.example]
command = "/usr/local/bin/example"
required = false
# context_max_bytes = 30_720
```

Plugin names match `[a-z][a-z0-9-]{0,31}`. Only this home file registers plugins.
A repository's `.captain/settings.toml` `[plugins]` table is ignored whole, so cloning a repo can never activate one.
An `options` table under `[plugins.example]` is passed to the plugin unchanged.
Set `context_max_bytes` in the plugin's home registration to approve a per-role allowance from 1 through 30,720 bytes (30 KiB).
The default is 16,384 bytes (16 KiB).
Captain ignores registrations with an invalid name or a missing or non-string `command`.
A non-boolean `required` counts as `false`.
Sync reports `invalid_context_budget` if the configured allowance is outside the range or has the wrong type.
A file that is not valid TOML still fails every command, as described in [settings.md](settings.md#malformed-files).

Launch never waits on a plugin.
It injects what the last successful sync published and starts a detached `captain plugin sync` when that sync is older than the plugin's refresh interval (900 seconds unless the plugin says otherwise).
For a guaranteed interval, schedule `captain plugin sync` with launchd, systemd or cron.
`captain recover` reads the mirror and never syncs.

## What a launch receives

The captain gets each active plugin's files marked for the `captain` role; foreground and background crew get those marked `crew`; `captain quiet` gets none.
Sections come after the launch state, outside its 32,000-character cut, in registration order:

```text
## Plugin context: example
Synced 2026-11-23T10:00:00Z (fresh).

### context/captain.md
<file text>
```

The freshness line says `(stale)` once the generation is over 24 hours old.
At or after the snapshot's `expires_at`, nothing from it is injected.
A crew pins the generation it was recruited with, so a later sync never changes what a running crew was told.

## Byte budget

A plugin uses this rule to admit its own content:

- Measure the exact section appended at launch in UTF-8 bytes, including the leading newline, headings and freshness line, before any provider escaping.
- Each role's section defaults to at most 16 KiB (`16,384` bytes) per plugin, or the user-approved `[plugins.NAME] context_max_bytes` in `~/.captain/settings.toml` (`1` through `30,720` bytes, 30 KiB).
- All plugin sections in one launch share at most 32 KiB (`32,768` bytes), counting each section's leading separator so two default-size 16 KiB entries fit.
- File text may contain no control character other than LF and TAB.

A plugin can advertise its preferred allowance as a positive integer in `points.context.requested_context_bytes` in its `hello` reply.
`captain plugin status` reports the request and the configured allowance.
Captain sends the effective allowance as top-level `context_max_bytes` in every `sync` request.
A section over its allowance fails sync with `context_too_large`.
A section with a forbidden character fails with `invalid_context`.
Both failures preserve the previous snapshot.
Launch omits whole sections that exceed their current allowance or the remaining shared budget.
Captain adds an omission notice when there is room.
On Linux, if Codex's encoded startup argument would exceed the kernel limit, Captain shortens the recovery digest and keeps the plugin sections intact.
`captain recover` returns the full recovery digest.

## Crew command denial

A plugin may declare commands crew must never run, such as `["example", "proposals", "approve"]`.
A crew's shell request is refused when a declared program name appears in it, by basename, ignoring case, quoting and any extension, or as a glob such as `exampl?` that matches it, followed later by the rest of that command's words in order.
That covers full paths, `env`, `uv run`, `uvx`, `xargs`, `sh -c`, quoting, pipes, `$(...)` and `python -m module` when the module is declared as its own command.
It over-refuses on purpose, for example `echo "example proposals approve"`, and it cannot see commands built from variables or encoded text, or run from a script file; the plugin's server stays the authority.

| Launch path | claude | codex | pi | grok |
| --- | --- | --- | --- | --- |
| Foreground crew | PreToolUse hook denies | refused | crew extension blocks | refused |
| Background crew | not offered | refused | no shell tool | not offered |
| `quiet` | no shell tool | refused | no shell tool, extensions off | shell denied |

Codex's hooks run only after the user trusts them, which captain never does on their behalf, so a denial there could silently not apply.
While any denial is active, captain refuses those paths with one line rather than launching crew it cannot hold to it.
The captain itself is never denied. Denials are checked before assignment grants, so a grant does not lift plugin policy. Existing crew keep their pinned policy even if a later captain launch uses `--no-plugins`.

## Diagnose missing context

Run `captain plugin status [NAME]` to inspect expiry, negotiated versions, the last failure, configured allowance, and requested bytes. Run `captain plugin sync [NAME]` to refresh a mirror. Expired snapshots, invalid content, and whole-section budget omissions can explain missing context.

A version mismatch skips an optional plugin or blocks launch for a required one. Upgrade the incompatible side, unregister it, or explicitly opt out for a new session with `--no-plugins`; retained crew denials still apply where recorded.

## Writing a plugin

Captain runs the executable with no arguments, writes one JSON request to stdin and reads one JSON response from stdout.
`hello` has 10 seconds and `sync` 120; past that the process group is killed.
Stdout over 4 MiB, a nonzero exit or non-JSON output is a failure.
The exact envelopes are in [plugin-protocol/](https://github.com/dev-preetamraj/captain-barbossa/tree/main/docs/plugin-protocol), and captain's tests check its own requests and parsing against those files.

Every success reply includes `"ok": true`. The `hello` name must match the registered name; it lists transport versions and, per extension point, supported versions and whether that point is required. Crew denials appear in `points.crew_denials.commands`; optional `refresh_interval` replaces the 900-second refresh default.

Captain picks the highest common version of each point.
A required point or a transport with no common version skips the plugin with one line, or blocks launch when the user registered it with `--required`; its denials still apply either way.

`sync` returns the whole snapshot inline, with a required `server_id` of 1 through 256 UTF-8 bytes and an `expires_at` timestamp with an explicit offset. File paths must be unique and relative, with no `..` components or forbidden control characters.
Captain validates it, writes it as a new generation and swaps one pointer, so a reader sees one complete snapshot or the previous one.
Return `files: []` to wipe what captain holds; that is a success, and it becomes current.
`server_id` is yours and opaque: captain stores it, shows it, and sends the last one back on the next `sync`.
Return a different one for each data boundary you serve.

Answer any request you do not support with the error envelope, for example code `unsupported_call`.
Error codes match `[a-z_]{1,64}`; captain records the code in `status` and never puts your message into a prompt.
Never call captain from inside a protocol call.

## Reference

| Command | What it does |
| --- | --- |
| `captain plugin add NAME COMMAND [--required]` | Negotiate, register in home settings, then sync |
| `captain plugin list [NAME]` | Show registrations and negotiated versions |
| `captain plugin sync [NAME]` | Refresh one or all mirrors; one sync per plugin at a time |
| `captain plugin status [NAME]` | JSON status, freshness, budgets, requested bytes, and denials |
| `captain plugin remove NAME` | Unregister; running crew keep pinned state |
| `captain --no-plugins` | Disable context and plugin denials for a new captain session |

| Point | Version | Meaning |
| --- | --- | --- |
| `context` | `1` | Snapshot files, roles, and expiry |
| `crew_denials` | `1` | Command word lists starting with a program name |

| Limit | Value |
| --- | --- |
| Default per-plugin, per-role section | 16,384 bytes |
| Home-registration `context_max_bytes` | Integer from 1 through 30,720 |
| Combined launch context | 32,768 bytes |
| `hello` / `sync` timeout | 10 / 120 seconds |
| Maximum stdout | 4 MiB |
| Default refresh interval | 900 seconds |
| Stale annotation | After 24 hours |

## See also

- [Settings](settings.md)
- [Context and cost](context-cost.md)
- [Quiet turns](quiet.md)
- [Troubleshooting](troubleshooting.md)
