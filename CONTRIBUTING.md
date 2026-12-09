# Contributing to Captain Barbossa

Bug reports, documentation fixes, and focused pull requests are welcome. For a
larger change, open an issue first so we can agree on the intended behavior.
Be respectful, explain tradeoffs, and review the code rather than the person.

## Set up a checkout

Use macOS or Linux, Python 3.11 or newer, Git, and [uv](https://docs.astral.sh/uv/getting-started/installation/).
Fork the repository on GitHub, then clone your fork:

```sh
git clone git@github.com:YOUR_USERNAME/captain-barbossa.git
cd captain-barbossa
git remote add upstream git@github.com:dev-preetamraj/captain-barbossa.git
uv sync --locked
uv run --locked pre-commit install
git switch -c fix/describe-the-change
```

`pre-commit install` installs **pre-commit, commit-msg, and pre-push hooks** in
this checkout. Repeat it after each fresh clone. The development tools are pinned
in `uv.lock`; they are not runtime dependencies of the installed `captain` tool.

To install `captain` itself from source rather than from PyPI, use `make tool`
(this checkout) or point uv at the repository:

```sh
uv tool install git+https://github.com/dev-preetamraj/captain-barbossa.git
```

Herdr and agent authentication are not required for the core tests.
Live CLI checks need an interactive Herdr workspace and a signed-in agent.

## Check your changes

```sh
# Apply formatting and fix supported lint issues.
uv run --locked ruff check --fix .
uv run --locked ruff format .

# Run the same complete gate used before every push.
uv run --locked pre-commit run --all-files --hook-stage pre-push
```

The gate checks formatting, lint, and the entire unittest suite. It fails the
push if any check fails; it does not silently rewrite files during a push.
Fix the problem, stage the corrected files, commit, and push again.

For a shorter feedback loop:

```sh
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked python -m unittest discover -s tests -v
uv run --locked python -m captain_barbossa --help
```

The `Makefile` wraps these: `make help` lists every target, `make install`,
`make test`, `make lint`, `make format`, `make gate`, `make build`, `make
clean`, `make tool` (install this checkout as a uv tool), `make version`,
`make bump VERSION=x.y.z`, `make uat`, `make release`, and `make status`
(latest versions on PyPI and TestPyPI). The commands above stay the source of
truth; the targets are shorthand.

Ruff owns Python formatting and import order; the line-length target is 100.
Add a focused regression test for changed behavior. Use temporary directories
outside the checkout for test state. Native Herdr mutations and model sessions
are mocked; the suite also exercises actual terminal input. Memory queries use
local literal search and require no external tool.

CI (`.github/workflows/ci.yml`) repeats lint and format checks, validates commit
messages and PR titles, and runs tests on Linux and macOS with Python 3.11 and
3.14. It also builds the package and checks that the wheel's CLI works outside
the checkout. CI runs for pull requests and pushes to `main`; local hooks must be
installed to guard your pushes.

## Writing docs

`docs/*.md` is the website's content source. Keep design notes and plans in
`docs/_internal/`, not in the published page set. Check behavior against `src/`,
`defaults.toml`, and CLI help before documenting it.

Each page starts with YAML frontmatter:

```yaml
---
title: Settings
description: Configure Captain Barbossa with layered settings and explicit overrides.
section: Guides
order: 14
---
```

Use the site navigation's group name and global page order (currently 1 through
19). Follow with one or two sentences explaining the page and its audience, then
reader-ordered sections. Use only `##` and `###` headings in sentence case; no H1,
since the site renders the title. Put flags, keys, and defaults in `## Reference`
when needed, and end with `## See also` containing two to five relative links
such as `settings.md`. Write plain Markdown, not HTML or MDX; give every fenced
code block a language and avoid em-dashes. The description is also the meta description.

## Write a useful commit message

Use [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/):

```text
type(optional-scope): concise description
```

Examples:

```text
fix(crew): wait for native agent readiness
feat(memory): add a session export command
docs: clarify contributor setup
ci: test supported Python versions
```

Use `feat`, `fix`, `docs`, `style`, `refactor`, `perf`, `test`, `build`, `ci`,
`chore`, or `revert`. Keep the first line at most 72 characters. Use a body to
explain why a change is needed. Mark incompatible changes with `!`, such as
`feat(cli)!: change the session argument`, and explain the migration in the body.

The commit-msg hook validates messages with Commitizen. `uv run --locked cz commit`
provides an interactive helper. Git-generated merge/revert messages and temporary
fixup/squash commits use Commitizen's standard exceptions. Use a conventional PR
title too, so a squash merge produces a useful commit message. The original
initial commit predates this policy and does not need rewriting.

## Open a pull request

Keep the change focused, describe the problem and resulting behavior, and include
the commands you ran with their results. Update documentation when behavior or
setup changes. For terminal changes, state which agent, Herdr version, and OS you
tested; distinguish native checks from mocks. The PR template provides a short
checklist. Maintainers should merge only after the CI checks pass.

Keep runtime state outside the repository, preserve native agent permissions,
and ask the user for missing agent and pane/tab choices. Follow the current
[plan](docs/_internal/plan.md).

When changing dependencies, use `uv add` (or `uv add --dev`) and commit both
`pyproject.toml` and `uv.lock`. Validate packaging changes with `uv build`.
Do not commit virtual environments, caches, credentials, or private transcripts.

## Branches and releases

Cut feature branches from `main`.

- Merge a feature branch into `uat` to publish a dev build to TestPyPI. The
  release workflow sets the version to `X.Y.Z.dev<run number>` for that build,
  so `uat` needs no version bump. `uat` is disposable and may be reset to
  `main` at any time.
- When it looks good, merge the feature branch into `main` with a version bump
  in `pyproject.toml` (and `uv.lock`), move the Unreleased entries in `CHANGELOG.md`
  under a new `## [X.Y.Z] - YYYY-MM-DD` heading in that commit, then tag the merge
  commit `vX.Y.Z` and push the tag to publish to PyPI. The workflow refuses a tag that does not
  match the version in `pyproject.toml`.

A version in `CHANGELOG.md` may carry one optional line `Summary: <one sentence>`
directly below its version heading, before the category headings. The docs site
shows it as that version's preview (else the first bullet), and it is not counted
as a change. Mark a breaking change with a bullet starting `**Breaking:**`.

Both paths run through `.github/workflows/release.yml`, which builds, runs the
tests, and then publishes from the GitHub environment chosen by the ref:
`testpypi` for `uat`, `pypi` for `v*` tags. Publishing uses PyPI trusted
publishing, so there are no API tokens to hold or rotate.

## License

Captain Barbossa is licensed under [MIT](LICENSE). Contributions are made under
the same license. Only contribute material you have the right to share, and
preserve applicable third-party notices.
