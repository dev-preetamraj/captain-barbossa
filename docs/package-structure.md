# Package structure

Status: spike on branch `spike/package-structure`, not released.

## Layout

The flat `src/captain_barbossa/` package is split into subpackages.
Each subpackage is one dependency layer, listed below from lowest to highest.

| Layer | Package | Modules |
| --- | --- | --- |
| 0 | `foundation/` | config, processes, runtime, safe_read, sessions, store |
| 1 | `transport/` | claude_protocol, codex_protocol, pi_protocol, protocol_state, websocket_transport |
| 2 | `native/` | approval, eventlog, history_manifest, instructions, models, native_history, pane, pi_captain, pi_history, usage |
| 2 | `checkout/` | execution, results, worktrees |
| 2 | root | lifetime, protocol_view |
| 3 | `coordination/` | background, background_state, crew, events, protocol, protocol_owner |
| 4 | `workspace/` | dashboard, layout, onboarding, placement, prompts |
| 4 | `lifecycle/` | recovery, retention, retirement |
| 4 | root | memory |
| 5 | `commands/` | agents, do, inspection, launch, plugins, profiles, update_check |
| 6 | root | cli |
| 7 | root | `__main__` |

`defaults.toml` stays at the root.
`workspace/` is the Herdr workspace: layout, placement, prompts, dashboard and onboarding.

## Why

The flat package had 51 modules and 261 import edges.
A reader could not see which modules were safe to depend on.
The no-cycle test caught loops but said nothing about direction.

Three shapes were considered.
Domain packages, the chosen one, group modules by subject and order the packages as layers.
Pure depth layers would sort modules by import depth only, so one package would mix unrelated subjects.
A flat package with a layer table in a document would leave the rule unenforced and the directory unchanged.

Domain packages keep AGENTS.md's one-subject-per-module rule readable from the tree.
They also let one test enforce the order.

## Layer rule

A module imports its own layer or lower, never higher.
`tests/test_modules_import_without_cycles.py` enforces the order and also rejects import cycles.
A new module joins the package that owns its subject.
Adding a package or changing the order is the user's decision.

`__main__.py`, `cli.py` and `defaults.toml` stay at the root.
The command strings must stay byte-stable, because Codex trust hashes them.
`lifetime.py`, `memory.py` and `protocol_view.py` stay at the root for persisted import and `-m` paths.
Those are the `crew-<name>.sh` launchers and pre-0.30 hooks.

Every subpackage has an empty `__init__.py`.
Moved names get no re-export shim.
Every caller, test, `mock.patch` target and `-m` module string moves in the same commit.

## Before release

1. Correctness review of the move: every import, patch target, package-data path and persisted string.
2. Over-engineering review: check that no package, `__init__.py` or layer exists without a reason.
3. Upgrade check for sessions that run across the upgrade.
   Only `captain_barbossa.coordination.background` and `captain_barbossa.coordination.protocol_owner` changed their launch strings, and live protocol owners must be drained before an upgrade (`captain update` refuses while owners are live; a direct installer upgrade bypasses that).
   Start a session on the old version, upgrade, then confirm that live owners, `crew-<name>.sh` launchers, hooks and Codex trust still work.
4. Linux CI: run the full gate on Linux, because the spike has run only on the local macOS machine.
5. Version bump: bump `version` in `pyproject.toml`, because every push to `main` needs one.
