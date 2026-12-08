# Captain worktrees

Status: approved plan, 2026-12-07. Reviews: Orca study, planner report, strong review.

## Workflow
1. `captain --worktree NAME` starts a captain in a new worktree on a new branch. There is no way to create a worktree from inside a running captain.
2. The captain runs in the worktree, in its own Herdr workspace, so the Herdr sidebar shows the worktree's branch.
3. The side panel, crew, `inspect`, `do` and `quiet` act on the worktree.
4. "Remove worktree" removes it safely, including when said to the captain running inside it.

Per-crew worktrees are out of scope; the design must not block adding them later.

## Today (verified)
- `foundation/store.py:21` `project_root()` stops at the first `.git`; in a linked worktree `.git` is a file, so a worktree launch gets a new project hash and empty project memory.
- `commands/launch.py:448` execs the native CLI in the launcher cwd.
- `workspace/panel_state.py:281` (summary) and `:152` (opened diff) read `session.meta["project"]`.
- `commands/agents.py:685` sets shared crew `execution_root` to project; `checkout/execution.py:12` returns project for shared crew.
- `commands/launch.py:132` exit cleanup runs `protocol.unlanded(project, ...)`: in a worktree a clean main could hide dirty crew work.
- `cli.py:425` `--resume` chdirs to the saved project.
- `foundation/config.py:49,67` project settings come from `project_root()` and are cached once; `memory.py:140,212` repo memory reads and writes the project dir.
- Herdr 0.7.5 shows a workspace's branch from the first tab's root pane cwd. `herdr workspace create` has `--cwd`, `--label`, `--focus`.
- Existing `captain worktree` commands and `checkout/worktrees.py` records are crew-only (detached HEAD, incarnation and assignment ids, session-relative path).

## Concepts
- **project**: canonical main checkout. Keys project/session memory, session storage and coordination locks. Hash unchanged from today.
- **checkout**: the folder work happens in (main checkout or a captain worktree). Recorded once per session as an immutable binding (path plus validated identity). Absent field means legacy: checkout = project.
- Checkout content: `.captain/settings.toml`, `.captain/graph.json` (repo memory) and rulebook inputs are read from and written to the checkout.

## Design
### Identity
- Resolve a validated linked worktree back to its main checkout (git common dir) so the project hash is unchanged. Support ordinary repos and their linked worktrees only; reject bare, separate-git-dir and submodule layouts for creation. Shared primitives live in `foundation/` (config cannot import upward).
- `CAPTAIN_PROJECT` keeps priority. Detect existing worktree-local namespaces and report them; never merge or orphan silently.
- Discovery is not ownership: a hand-made linked worktree shares project identity but is never removable by captain.

### Checkout binding consumers
Panel summary and diff, shared crew `execution_root` and ownership checks, approvals, `done` verification, dismissal, exit cleanup (`unlanded`), `inspect`, `do`, `quiet`, launch-plan cwd (pi RPC), settings and repo memory. Coordination locks stay keyed by project. No blanket replace of every `project` argument.

Isolated crew (`[crew] checkout` isolation) are refused while the session checkout is a captain worktree, so results cannot be applied to main by mistake.

### Creation: `captain --worktree NAME [--base REF]`
- Always a new branch `NAME`. Refuse an existing branch, an occupied path or a pending removal. No `-B`, no reuse.
- Base defaults to local `main`; if missing, fail with a message naming `--base`. No fetch, no fallback. Resolve and record the base OID before any mutation.
- A dirty source checkout is allowed; nothing is copied (tracked changes, index, untracked, ignored).
- Folder: `<parent of main checkout>/<repo>.worktrees/<readable-label>-<id>/`, id opaque so `feature/x` never nests. Validate it is outside the repo; reject collisions and symlink surprises; if the parent is unwritable, fail and require an explicit location.
- Registry: small project-level captain-checkout registry under the canonical state namespace (not the crew worktree schema): id, branch, base ref and OID, path, creator session, Herdr workspace/endpoint/root terminal ids, launch generation, phase (reserved, created, launched, failed, removing, removed). Shares narrow Git validation helpers with `checkout/worktrees.py`, not record schemas.
- Launch: reuse the onboarding pattern (`workspace/onboarding.py`) with a unique per-launch artifact, full flag forwarding and a re-entry marker so the inner launch never creates another worktree. `herdr workspace create --cwd <dir> --label <repo>:<NAME> --focus`, captain as its first root pane, via `runtime.herdr` only. Verify workspace and root terminal identity. Works from inside and outside Herdr.
- If launch fails after Git creation, keep the checkout, record the failure; a retry never repeats `-b`.
- Git policy stated explicitly (hooks, filters, user config) for the create call.

### Resume, recover, list, retention
- `--resume` resolves and validates the saved checkout and launches there; reuse its workspace or rebind a dead one under the existing generation and lock rules. Missing or replaced checkout: refuse, never fall back to main.
- `recover` stays read-only and works after removal; shows retained, removing, removed and failed states.
- `captain worktree list` shows captain checkouts (separate from crew cleanup).
- Retention never prunes sessions referenced by a retained checkout or a pending removal.

### Removal: `captain worktree remove NAME`
- Refuse: main checkout, checkouts not in the registry, identity mismatch, Git-locked worktrees.
- Refuse while anything may use it: any session bound to it with a live captain, managed crew lifetimes, background owners, panel crew-server crew, cwd holders (`lifetime.py:336` sweep). Unknown liveness means keep.
- Refuse with staged, unstaged or untracked changes. List ignored content that will be deleted and require explicit confirmation for it.
- Remove with targeted `git worktree remove <exact path>` without `--force`; never `git worktree prune`. Always keep the branch. Journal the request and its outcome; failures stay recoverable and retryable.
- Self-removal (said to the captain inside the worktree): write a durable removal request bound to checkout id and launch generation. After the captain exits, the existing exit watcher (`launch.py:185`) runs removal from outside the checkout, rechecking every condition above. A resumed launch invalidates an older request. Blockers are persisted and shown by `recover` and retried by `worktree remove`. Ordinary exit never implies removal.
- Workspace: close only an unchanged, owned workspace whose remaining terminals are verified safe; keep it when other panes exist or the panel crew server is retained. Report partial completion.

### Providers and hooks
Bind checkout identity through session state and environment, never per-worktree hook command strings. Codex hook strings stay byte-identical. Launch stays exec-based. Cover claude, codex, pi, grok native launch, plus pi RPC.

## Deferred
`.worktreeinclude` copying, setup command, `checkout.workers`, `branch.<name>.base` config, `--delete-branch`, trash-rename, warm-checkout pool, per-crew worktrees.

## Phases
1. Identity and checkout binding: project canonicalization, binding in session meta, all consumers above, settings and repo memory, isolated-crew refusal. Legacy sessions unchanged.
2. Creation and launch: registry, `--worktree`, Herdr workspace launch, failure handling.
3. Resume, recover, list, retention.
4. Removal of an inactive worktree.
5. Queued self-removal through the exit watcher.
6. Acceptance: four providers, byte-identical Codex hooks, divergent main/worktree content in the panel, old-watcher races, missing checkout, interruption at each lifecycle boundary, real PTY and Herdr check, full gate. User docs updated in the same change as each user-facing behavior.
