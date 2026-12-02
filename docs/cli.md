---
title: CLI reference
description: Find Captain Barbossa commands, arguments, and options for sessions, crew, work, and memory.
section: Reference
order: 17
---
Use this reference when scripting Captain or issuing commands from a second shell. Crew names are case-insensitive; crew lookup also accepts IDs and registered Herdr agent names.

## Read the command notation

Commands below begin with `captain`. Brackets mark optional arguments, `...` marks a repeatable list, and alternatives are separated by a pipe. Replace placeholder IDs with values from the session, assignment, or delivery.

```sh
captain --help
captain crew --help
captain --session <session-id> status
```

Global flags precede the subcommand. Captain-only operations remain unavailable to crew even when run from a shell. See the linked guides for lifecycle and authorization requirements.

## Reference

### Session and setup

| Command or option | Purpose |
| --- | --- |
| `captain [--agent claude\|codex\|pi\|grok] [--prompt TEXT] [--session ID] [--no-dashboard] [--no-plugins]` | Start a terminal captain |
| `--session ID` | Select session state for a launch or command |
| `--rename NAME [--if-unnamed]` | Name the selected session, optionally only if unnamed |
| `--resume [NAME_OR_ID]` | Pick, list, or resume a project session; no subcommand |
| `--version` | Print installed version |
| `session` | Print current session ID |
| `recover` | Read the stored recovery digest without polling or acknowledging |
| `launch-plan --agent pi [--model MODEL] [--effort LEVEL] [--session ID]` | Print a pane-free pi RPC launch plan; new sessions need a model choice |
| `init [--global]` | Create a project or home settings template without overwriting |
| `update` | Upgrade the uv tool; refuses while protocol owners run |

Omitted terminal agent/model choices use `[captain]` settings. An empty agent setting prompts; an empty model keeps the native default. `--no-plugins` disables launch plugin context and crew denials; `--no-dashboard` skips an enabled dashboard.

### Deterministic work

| Command | Purpose |
| --- | --- |
| `do commit --message TEXT [PATH ...]` | Stage named paths and commit the verified index, or commit the existing index |
| `do push` | Push current branch, setting upstream when needed |
| `do branch NAME` | Create and switch to a new branch |
| `do switch NAME` | Switch to an existing branch |
| `do fetch` | Fetch remote refs |
| `do pull` | Fast-forward only |
| `do run TARGET` | Run a literal target declared in the root Makefile |
| `inspect files [PATH]` | Enumerate files |
| `inspect read PATH` | Read one regular UTF-8 file |
| `inspect search TEXT [PATH]` | Literal case-sensitive search |
| `inspect state session\|project\|repo [PATH]` | Read stored state; crew are restricted to repo scope |
| `inspect git status\|log\|current-branch\|root\|diff\|branches\|ls-files\|grep [--staged] [--text TEXT]` | Fixed, hardened Git queries |

`--staged` selects index diff; `--text` supplies the literal grep pattern. File inspection accepts absolute external paths but does not let crew inspect captain state. Git writes require the user's authorization for the stated scope; declaring a Makefile target grants no permission by itself.

Git inspection accepts literal `branch.<name>.<key>` settings and a small allowlist of other Git settings.
When Git config validation refuses a setting, the error gives its name and line when available.

### Quiet turns

| Command or option | Purpose |
| --- | --- |
| `quiet --task TEXT` | Run one complete headless model task |
| `--diff worktree\|staged` | Append a bounded diff |
| `--write PATH` | Repeatable allowed edit file; read-only if absent |
| `--read DIR` | Repeatable extra read directory; incompatible with writes |
| `--model MODEL` | Tier, model, or alias; otherwise crew model setting |
| `--timeout SECONDS` | Default `900` seconds |

Quiet has no assignment or wait delivery. Delegated read-only work defaults to background crew, not synchronous quiet, unless the user requests otherwise.

### Recruitment

| Command or option | Purpose |
| --- | --- |
| `crew [NAME] --task TEXT` | Recruit a named or automatically named crew |
| `--agent claude\|codex\|pi\|grok` | Override `[crew] agent` or the captain's CLI |
| `--model MODEL` | Tier, model ID, or alias; default crew tier `cheap` |
| `--profile NAME` | Apply an explicit settings preset |
| `--dry-run [--json]` | Print the agent, model, checkout and placement a recruit would use, then exit; a real recruit resolves again |
| `--checkout auto\|shared\|worktree` | Choose checkout mode; isolation ships disabled |
| `--owns PATH` | Repeatable ownership declaration |
| `--allow ACTION` | Repeatable work grant |
| `--handoff ASSIGNMENT_ID` | Carry a completed assignment forward |
| `--verify TARGET` | Gate-checked Makefile completion receipt; requires test permission |
| `--background` | One read-only turn without a pane; Codex or pi |
| `--foreground` | Override background profile execution; exclusive with `--background` |
| `--placement pane\|tab\|auto`, `--p pane\|tab\|auto` | Override automatic placement |
| `--direction vertical\|horizontal\|auto` | Split direction, automatic by default |
| `--split-pane ID_OR_AUTO` | Split target, automatic by default |

When neither `[crew] agent` nor the captain's CLI provides an agent, a terminal prompt asks for one.

### Crew controls and results

| Command | Purpose |
| --- | --- |
| `status [NAME] [--all] [--json]` | Show evidence-based crew state; `--json` adds assignment ids, owned paths and pending question ids |
| `report --assignment ID [--offset N]` | Read a finished background crew's stored report, 64 KiB per call, with the next offset when more remains |
| `focus NAME` | Focus a foreground crew's pane and tab |
| `interrupt NAME [--reason TEXT]` | Stop a foreground turn or cancel a background run |
| `model NAME MODEL` | Switch a running foreground crew's model with confirmation |
| `models [--agent claude\|codex\|pi\|grok]` | List model IDs, aliases, and tier resolutions |
| `dismiss NAME [--confirm-unlanded] [--force]` | Retire crew subject to shutdown and result safety |
| `relayout` | Repack auto-placed crew |
| `result collect WORKTREE_ID` | Collect an isolated result |
| `result show RESULT_ID` | Review an isolated result |
| `result apply RESULT_ID` | Apply owned-path results unstaged |
| `result discard RESULT_ID --reason TEXT` | Discard a result with an explicit reason |
| `worktree list` | List retained isolated checkouts |
| `worktree cleanup WORKTREE_ID` | Clean up a retained checkout subject to safety checks |

`--confirm-unlanded` records the user's acceptance of Git-reported unlanded work. `--force` is for explicitly authorized dismissal without a report: it skips report, acknowledgement, and unlanded checks, not managed shutdown or isolated-result safety.

### Assignments and mail

| Command | Purpose |
| --- | --- |
| `wait NAME \| --all [--json] [--timeout SECONDS]` | Read one crew's notification or pending fleet deliveries |
| `wait NAME --ack DELIVERY_ID [--json] [--timeout SECONDS]` | Acknowledge a crew notification |
| `tell NAME MESSAGE --assignment ID` | Append a follow-up |
| `inbox NAME` | Re-read queued mail and write receipts |
| `assign NAME --task TEXT --handoff ID [--owns PATH] [--allow ACTION] [--verify TARGET]` | Start a replacement assignment after acknowledged completion |
| `ask NAME QUESTION [--assignment ID] [--incarnation ID]` | Record one pending question |
| `answer NAME QUESTION_ID MESSAGE --assignment ID [--incarnation ID]` | Answer a pending question |
| `done NAME --report TEXT [--assignment ID] [--incarnation ID]` | Record explicit completion |
| `check NAME ACTION [PATH ...] [--assignment ID] [--incarnation ID]` | Validate permission without executing work |
| `grant NAME --command TEXT --assignment ID` | Captain-only one-shot exact-command grant |

Actions are `read`, `search`, `edit`, `test`, `build`, `format`, `commit`, `version`, and `delete`. Crew can use launch-bound IDs for `ask`, `done`, and `check`; replacements require their new assignment ID. `wait` defaults to `[crew] wait_timeout`, shipped as `86400` seconds. Zero polls once. A timeout is not completion; notifications repeat until acknowledged.

### Dashboard

| Command or option | Purpose |
| --- | --- |
| `dashboard [--interval SECONDS] [--once] [--refresh-prices]` | Print or refresh the usage table |
| `--interval SECONDS` | Override `[dashboard] interval`, shipped as `2.0` |
| `--once` | Print one frame and exit, including outside Herdr |
| `--refresh-prices` | Explicitly refresh the price cache in the background |

### Plugins

| Command | Purpose |
| --- | --- |
| `plugin add NAME EXECUTABLE [--required]` | Register in home settings and sync; required plugins block launch on version mismatch |
| `plugin remove NAME` | Unregister and drop cached context |
| `plugin list [NAME]` | Show registrations and negotiation state |
| `plugin sync [NAME]` | Refresh one or all plugin mirrors |
| `plugin status [NAME]` | Print freshness, expiry, and failure state |

### Memory

| Command | Purpose |
| --- | --- |
| `memory add SUBJECT RELATION TARGET [--scope session\|project\|repo\|user] [--because TEXT] [--supersede]` | Save a fact; default scope is session |
| `memory forget SUBJECT RELATION --scope user` | Remove a cross-project preference |
| `memory init [--from PATH] [--apply]` | Preview or seed repo memory from AGENTS.md, then CLAUDE.md as fallback |
| `memory query QUESTION` | Case-insensitive literal search across accessible scopes |
| `memory show [--scope session\|project\|repo\|user] [--json] [--all]` | Show facts; `--all` removes the recent-25 display limit |
| `memory path [--scope session\|project\|repo\|user]` | Print scope directory; default session |
| `memory prune [--older-than DAYS]` | Prune eligible inactive sessions; default seven days |

Repo writes require `--because` and a relation from `convention`, `decided`, or `method`. `--supersede` replaces an existing repo fact or user preference. Crew memory reads are restricted to repo scope; crew may add session memory, not user preferences.

## See also

- [The captain](captain.md)
- [Crew](crew.md)
- [Assignments and mail](assignments.md)
- [When to recruit](when-to-recruit.md)
- [Memory](memory.md)
