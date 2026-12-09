---
title: Skill profiles
description: Add a curated rule set to a crew worker with --profile, and write your own profiles in TOML.
section: Guides
order: 15
---

A skill profile is a short set of rules that Captain appends to a worker's instructions. Use one when the work has a known craft, such as writing prose, and you want the worker to follow the same checks every time. A profile changes what the worker is told. It never changes the agent, model, checkout, placement or grants.

## Choose a profile

```sh
captain profile list
captain profile show writing
captain crew --profile writing --task "Rewrite the install section of the README"
captain crew --background --profile writing --task "Review docs/crew.md for prose problems"
captain quiet --profile writing --task "Draft a commit message" --diff staged
```

`--profile NAME` works on `crew`, `crew --background` and `quiet`. Without it, no profile applies. There is no default profile.

The captain sees the same list as `captain profile list` in its instructions, one line per profile with its `use_when` text. It picks a profile whose `use_when` fits the assignment, always uses one you name, and omits `--profile` when none fits. Name a profile in your request to force the choice.

Run `captain profile list` to discover built-in and personal profiles. Run `captain profile show NAME` to see the exact section a worker receives. It fails if the named profile is unknown or invalid.

The `writing` profile adapts rules from pstack by Lauren Tan, which is MIT licensed. [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md) carries the copyright and license text.

## Write a personal profile

Put one TOML file per profile in `~/.captain/profiles/`. The file name without `.toml` is the profile name. It starts with a lowercase letter or digit and can also contain `-` and `_`.

For example, save this as `migrations.toml`:

```toml
revision = 1
use_when = "The crew writes or reviews a schema migration."
body = '''
Check each migration before reporting.

- Make every migration reversible, or say why it cannot be.
- Never rename a column in the same release that drops its old name.
- Run the migration against a copy of the schema and report the result.
'''
```

Personal profiles are listed and selectable like built-in ones. Captain reads them from the home directory only, so a project cannot ship a profile that changes a worker's instructions. A personal profile cannot reuse a built-in name.

## Reference

| Field | Meaning |
| --- | --- |
| `revision` | Integer. Shown in the worker's section heading. |
| `use_when` | One nonempty line of printable text, at most 256 UTF-8 bytes. The captain reads it to choose a profile. |
| `body` | Nonempty string. The rules the worker receives. |
| `sources` | Optional attribution metadata, ignored by the loader. |

Unknown fields are an error.

### Size cap

The rendered section, including its heading, must fit in `[profiles] max_bytes`, shipped as 4096 UTF-8 bytes. A larger profile is rejected with its size and the limit. Captain never truncates a profile. Raise the limit in settings if you need more room:

```toml
[profiles]
max_bytes = 8192
```

Every byte of a profile costs context in each worker that uses it, so keep rules short.

### Validation

Captain validates a profile when it loads it. If the selected file cannot be read, is not valid TOML, breaks the schema or exceeds the size cap, `--profile NAME` and `profile show NAME` fail with the file path and reason. `--profile` validates before Captain allocates a crew name or opens a pane.

`captain profile list` and the captain's instructions share a 4096-byte index limit. Built-ins get space first. Invalid personal files and personal profiles that would exceed the limit are skipped with a warning on stderr. A valid profile skipped for lack of space is still selectable by name. If a built-in profile is invalid or the built-ins exceed the limit, listing and launching the captain fail. If a personal file reuses a built-in name, the list shows the built-in profile, but selecting that name fails until you rename or remove the personal file.

### Removed recruitment presets

Earlier versions read `[profiles.NAME]` tables in settings to preset agent, model, execution, checkout and placement. Those presets are gone. A `--profile NAME` that matches an old `[profiles.NAME]` table fails with a message that says so. Pass `--agent`, `--model`, `--background`, `--foreground`, `--checkout` and `--placement` directly, or set the defaults in `[crew]` and `[placement]`.

## See also

- [Crew](crew.md)
- [Quiet turns](quiet.md)
- [Settings](settings.md)
- [Models and tiers](models.md)
- [CLI reference](cli.md)
