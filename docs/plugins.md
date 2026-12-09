---
title: Plugins
description: Register organization plugins that supply launch context and crew command denials, or implement the plugin protocol.
section: Guides
order: 16
---

Plugins are executables that supply organization context and crew command denials without a Captain fork. This guide covers registration for users and the protocol for plugin authors.

## Using a plugin

Register an executable once:

```sh
captain plugin add example /usr/local/bin/example
```

`add` runs the plugin's `hello` with empty options and refuses to register it if negotiation fails. Otherwise it saves the resolved executable path in `~/.captain/settings.toml`, then runs a first sync.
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

- Measure the exact section appended at launch in UTF-8 bytes, before provider escaping. Start with `\n## Plugin context: NAME\nSynced YYYY-MM-DDTHH:MM:SSZ (fresh).\n`, then append `\n### PATH\nTEXT` for each file for that role, in response order. Text is appended as-is, with no automatic trailing newline. A role with no files uses zero bytes.
- Each role's section defaults to at most 16 KiB (`16,384` bytes) per plugin, or the user-approved `[plugins.NAME] context_max_bytes` in `~/.captain/settings.toml` (`1` through `30,720` bytes, 30 KiB).
- All plugin sections in one launch share at most 32 KiB (`32,768` bytes), counting each section's leading separator so two default-size 16 KiB entries fit.
- File text may contain LF and TAB, but no other ASCII control characters, including CR and DEL.

A plugin can advertise its preferred allowance as a positive integer in `points.context.requested_context_bytes` in its `hello` reply.
`captain plugin status` reports the request and the configured allowance.
Captain sends the effective allowance as top-level `context_max_bytes` in every `sync` request.
A section over its allowance fails sync with `context_too_large`.
A file with a forbidden text character fails with `invalid_context`, even if it is not shown to either role.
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

A version mismatch skips an optional plugin or blocks launch for a required one. Upgrade the incompatible side, unregister it, or explicitly opt out for a new session with `--no-plugins`; retained crew denials still apply where recorded. A required plugin with no cached `hello` also blocks launch; run `captain plugin sync NAME`.

## Writing a plugin

### Process framing

Captain starts a fresh process for each call, running the registered executable directly with no arguments. It writes one UTF-8 JSON object to stdin, without a trailing newline, then closes stdin. Read to EOF rather than waiting for a line delimiter. Write one UTF-8 JSON object to stdout and exit with status zero, even for a protocol error reply. Captain reads stdout to EOF and waits for exit. Keep logs off stdout; stderr is discarded.

The deadline is 10 seconds for `hello` and 120 for `sync`. Captain kills the process group on timeout or if stdout exceeds 4 MiB. Never call captain from inside a protocol call.

The only calls today are `hello` and `sync`. Ignore unknown fields so new fields can be added without changing the version. The JSON examples below match the [protocol fixtures](https://github.com/dev-preetamraj/captain-barbossa/tree/main/docs/plugin-protocol) used in tests.

### Hello and version negotiation

Captain sends `hello` before registering a plugin and at the start of each sync:

```json
{
  "protocol": 1,
  "call": "hello",
  "captain_version": "0.50.0",
  "options": {},
  "supported": {
    "protocol": [1],
    "points": {"context": [1], "crew_denials": [1]}
  }
}
```

Both calls include the transport envelope `protocol`, the operation name `call`, the installed `captain_version`, and `options` from the home registration (`{}` when absent or not a table). `hello` also advertises Captain's supported transport and extension-point versions.

Reply with `"ok": true`, a `name` that exactly matches the registration, the list of transport versions you support in `protocol`, and any extension points you offer in `points`:

```json
{
  "ok": true,
  "name": "example",
  "protocol": [1],
  "refresh_interval": 900,
  "points": {
    "context": {"versions": [1], "required": true},
    "crew_denials": {
      "versions": [1],
      "required": true,
      "commands": [["example", "proposals", "approve"], ["example_cli", "proposals", "approve"]]
    }
  }
}
```

- Use integer versions. Captain requires a shared transport version and selects the highest shared version for each point. Unknown or incompatible points are ignored unless their `required` field is `true`.
- Set `refresh_interval` to a positive integer in seconds to override the 900-second default. A `context` point can also advertise a positive integer `requested_context_bytes`, which does not change the approved budget.
- For `crew_denials` version 1, `commands` is a list of rules, each a nonempty list of nonempty strings starting with a program name. An empty list declares no denials. Captain reads the rules from `hello`, not from `sync`.

A transport mismatch or unsupported required point makes negotiation fail. So do a wrong `name` or malformed `commands` for a negotiated denial point. `plugin add` refuses to register an incompatible plugin. At launch Captain renegotiates from the cached `hello` without starting the executable: it skips an incompatible optional plugin or blocks for a registration marked `required`. Valid denials from a negotiated `crew_denials` point still apply even if another part of negotiation fails. An error reply to `hello` does not replace the cached `hello`.

### Sync and snapshot files

If `context` negotiates successfully and nothing blocks negotiation, Captain sends `sync` in a separate process. With no negotiated `context` point there is no `sync` call, so a denial-only plugin needs only `hello`.

```json
{
  "protocol": 1,
  "call": "sync",
  "captain_version": "0.50.0",
  "options": {},
  "points": {"context": 1},
  "server_id": "api.example.com",
  "context_max_bytes": 16384
}
```

`points` maps `context` to its negotiated version. `server_id` is the last published snapshot's ID, or `null` if there is no current snapshot. `context_max_bytes` is the effective per-role allowance; use it to size the reply as described in [Byte budget](#byte-budget).

Return a complete snapshot inline, not a diff or a list of files for Captain to fetch:

```json
{
  "ok": true,
  "server_id": "api.example.com",
  "expires_at": "2026-12-23T10:00:00Z",
  "files": [
    {"path": "context/captain.md", "roles": ["captain"], "text": "Team conventions for the captain.\n"},
    {"path": "context/crew.md", "roles": ["crew"], "text": "Team conventions for crew.\n"}
  ]
}
```

- `server_id` is an opaque string of 1 through 256 UTF-8 bytes. Use a distinct ID for each data boundary you serve, such as a different tenant. Captain stores and echoes the ID but does not interpret it.
- `expires_at` is an RFC 3339 timestamp with an explicit offset, such as `Z` or `+00:00`.
- `files` is an array of objects. Each `path` must be a unique, nonempty, relative, `/`-separated path with no empty, `.` or `..` components and no ASCII control characters (including TAB, LF and DEL). No file can also be a parent directory of another entry. Reserve `manifest.json` at the root for Captain.
- `roles` is an array containing `captain`, `crew`, both, or neither. `text` is an inline UTF-8 string subject to the [text and byte limits](#byte-budget).

Captain publishes a valid reply atomically as a new generation, replacing the whole current snapshot without mixing data across server IDs. To wipe current context, return a successful reply with an empty file list:

```json
{
  "ok": true,
  "server_id": "api.example.com",
  "expires_at": "2026-11-23T10:00:00Z",
  "files": []
}
```

The empty generation becomes current and injects nothing. This does not revoke text or denials already delivered to running crew; previous generations may remain while pinned.

### Error replies

Use the same error envelope for either call. For an unsupported call, use `unsupported_call` as the code:

```json
{
  "ok": false,
  "error": {"code": "login_required", "message": "Run example login."}
}
```

Choose a code matching `[a-z_]{1,64}` and a short, human-readable message without secrets. Captain records the sync failure code in `captain plugin status` and can display up to 200 characters of the first line of the message in CLI diagnostics, but does not inject it into a prompt.

A process that cannot start or exits nonzero fails with `plugin_exit`. Invalid JSON, a reply with neither `"ok": true` nor a valid error, or stdout over the limit fails with `bad_response`. A missed deadline fails with `timeout`. Bad snapshot metadata or file entries fail with `invalid_manifest`; text and budget violations have their own codes above. A failed protocol call or rejected snapshot does not publish a replacement. The previous snapshot can still supply context if it has not expired and the plugin remains compatible. Return an empty success, not an error, when old context must stop being served.

## Reference

| Command | What it does |
| --- | --- |
| `captain plugin add NAME COMMAND [--required]` | Negotiate, register in home settings, then sync |
| `captain plugin list [NAME]` | Show registrations and negotiated versions |
| `captain plugin sync [NAME]` | Refresh one or all mirrors; one sync per plugin at a time |
| `captain plugin status [NAME]` | JSON status, freshness, budgets, requested bytes, and denials |
| `captain plugin remove NAME` | Unregister; running crew keep pinned state |
| `captain --no-plugins` | Disable context and plugin denials for a new captain session |

Transport version: `1`.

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
