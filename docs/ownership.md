---
title: Ownership and guardrails
description: Declare crew ownership, check action grants, and handle denied operations without losing shared work.
section: Concepts
order: 7
---
Crew share the captain checkout unless isolation selects a worktree. This page explains the ownership contract and permission checks for captains assigning work and crew performing it.

## Declare paths and actions

```sh
captain crew Gibbs --task "Update parser documentation" \
  --owns docs/parser.md --allow edit
```

Repeat `--owns` and `--allow` as needed. `--allow edit` needs at least one owned path, from `--owns` or inherited through `--handoff`; otherwise the command fails with `[missing-owned-paths]`. Active overlapping paths in the same checkout fail with `[owned-path-conflict]`. With isolation enabled, automatic checkout selection can instead give an overlapping writer a separate worktree.

Owned paths may be absolute and outside the checkout. Such assignments stay shared, not isolated; external paths are excluded from Git's unlanded-work check and passed as additional directories to supported native CLIs. Captain state, `.git`, filesystem root, home, project ancestors, and native CLI configuration homes are not ordinary assignable work paths.

## Check before work

```sh
captain check Gibbs edit docs/parser.md
```

`check` validates an action; it executes nothing and does not claim a file. With an edit grant, the native edit tool can claim an unowned, unprotected checkout path on first edit. Another live crew's paths and protected paths remain refused. Shell writes do not gain that automatic claim behavior. Other mutation actions require ownership covering their paths.

Protocol verbs validate themselves; checks are for filesystem and work actions. Missing grants, revoked managed lifetimes, and paths outside a grant return explicit refusal codes.

## Preserve shared work

- Use your launch checkout and keep simultaneous writers on disjoint files.
- Re-read immediately before editing and preserve unexpected changes.
- Edit in place. Ask the user before replacing existing content or discarding work.
- Stage only your files and hunks, never `git add -A` or repo-wide formatting.
- Finish or record a handoff before another crew edits the same file.
- Commit or bump versions only when the user explicitly asks. Otherwise report the working-tree diff.

Ownership authorizes edits; it does not remove the obligation to preserve others' changes. No file lock makes this contract automatic.

## Native gates

The native gate checks assignment-scoped grants and flags risky effects. Writers can perform unflagged checkout edits, builds, and tests without a human permission prompt. Read-only crew are denied writes.

Claude uses auto permission mode with hooks. Supported pane-mode Codex declares hooks that the user must trust in Codex itself; older or untrusted versions retain native prompt and sandbox limitations. Protocol-mode Codex routes approvals through its managed owner. Pi uses a managed extension and fails closed on a missing hook, timeout, nonzero exit, or malformed output. Grok has no equivalent hook gate.

Native edit tools treat filenames literally, including brackets in a path such as `app/[slug]/page.tsx`. For Git writes, list paths explicitly: `git add`, `git rm`, `git restore` (including `--staged`), `git checkout --`, and path-limited `git commit` flag wildcard and magic pathspecs as `flagged-loss` even when quoted.

A denial is a resolved decision, not an invitation to type `y` into the pane. When a plugin forbids a crew command, that denial is checked before grants.

## When a call is denied: ask, then grant

The crew asks the captain and stops. After obtaining the user's authorization, the captain either performs the action itself or grants the exact command once:

```sh
captain grant Gibbs --command 'git push origin feature' --assignment <assignment-id>
```

The first exact match consumes the grant. A handoff does not inherit it, and a finished assignment cannot receive one. Never substitute a blanket shell or Python grant for a bounded operation.

## Limits of the guardrail

These checks are not a security boundary or a replacement for native sandboxing. Grok lacks hooks; pi extension tools outside the managed tool map can pass; untrusted pane-mode Codex lacks the hook gate. Temporary storage is shared scratch between crew. Reads do not imply authorization to exfiltrate data, and owning a path is not permission to discard unrelated work.

## Reference

| Action | Assignment behavior |
| --- | --- |
| `read`, `search` | Always granted |
| `edit` | Needs at least one owned path. Grants editing, and native claims of further unowned, unprotected checkout files |
| `test`, `build` | Explicit work grants; native writer policy also permits unflagged checkout work |
| `format` | Own files only, not repo-wide formatting |
| `commit`, `version` | Still require the user's explicit request |
| `delete` | Requires ownership and remains subject to loss-of-work checks |

| Refusal | Meaning |
| --- | --- |
| `action-not-granted` | Missing action grant or revoked lifetime |
| `outside-grant` | Path outside the applicable ownership grant |
| `flagged-loss` | Deleting, overwriting, or discarding work the assignment did not create |
| `flagged-history` | History or shared-reference changes |
| `flagged-outward` | Push, publish, deploy, package installation, or other outward effect |
| `flagged-boundary` | Protected paths, privilege escalation, or state/process boundary escape |
| `flagged-crew` | Another live crew's path |
| `gate-failed` | Hook could not safely evaluate the call |

## See also

- [Crew](crew.md)
- [Assignments and mail](assignments.md)
- [When to recruit](when-to-recruit.md)
- [Plugins](plugins.md)
