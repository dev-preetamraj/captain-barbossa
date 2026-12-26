---
title: Install
description: Install and update Captain Barbossa and prepare its native agent and Herdr dependencies.
section: Getting started
order: 2
---
Install Captain Barbossa before starting a captain in your project. You need your own authenticated native agent CLI; Captain does not manage provider logins.

## Requirements

- macOS or Linux and Python 3.11 or newer.
- `curl` for the installer, or [uv](https://docs.astral.sh/uv/getting-started/installation/) for manual installation.
- The [Herdr desktop app](https://herdr.dev/download/), recommended, running with its Core server. Herdr for Mac needs Apple silicon.
- Or the [Herdr TUI](https://herdr.dev/docs/cli-reference/) as a terminal workspace.
- Claude Code, Codex, pi, or Grok, installed and signed in.

Either Herdr host runs terminal captains and foreground crew. The Herdr app path
starts inside an existing local app terminal. It does not install, start or stop
Core, and does not bootstrap the app from an ordinary shell. The desktop panel also
needs the `herdr-app` command to run, because Captain reads `herdr-app --version`
when it installs its layout. See
[Start in the Herdr desktop app](captain.md#start-in-the-herdr-desktop-app) for the
app's current limits.

A separate desktop host using a pi RPC launch plan needs no Herdr to prepare its captain launch.

## Install the tool

```sh
curl -LsSf https://captainbarbossa.com/install.sh | sh
```

The script uses Astral's official installer if uv is missing, then installs or upgrades Captain Barbossa from PyPI. It does not use `sudo`. If the installer configures your PATH, open a new terminal before running `captain --version`.

### Install manually with uv

```sh
uv tool install captain-barbossa
```

If your shell cannot find `captain`, run `uv tool update-shell` and open a new terminal. To replace an older Git-based installation with the PyPI package, use `uv tool install --force captain-barbossa`.

## Create optional settings

```sh
captain init
```

This writes a commented `.captain/settings.toml` template without requiring a Herdr pane. If the file exists, it prints `Settings already exist, leaving them alone` and changes nothing. Use `captain init --global` for `~/.captain/settings.toml`. The desktop panel is off by default; set `[panel] enabled = true` to use it, as the [quickstart](quickstart.md) shows.

## Start outside Herdr

An interactive terminal launch outside Herdr offers to bootstrap a Herdr TUI workspace. If the Herdr CLI is missing, Captain asks before running its installer. It then opens the project workspace, starts the captain with the requested launch choices, and attaches the terminal. It never bootstraps from a Herdr app terminal, so to use the app, run `captain` in an app terminal.

Declining or running non-interactively retains the original error. Nothing is installed without confirmation.

## Upgrade safely

```sh
captain update
```

This runs `uv tool upgrade captain-barbossa`. It refuses while protocol crew owners are still running, since those owners and their hooks would otherwise use replaced code. Dismiss those crew first, update, and restart the captain with its session ID when you want to recover stored coordination state.

A terminal restart creates a fresh native conversation, not a transcript resume. Do not assume every process in an existing session is insulated from an on-disk upgrade.

## Reference

| Command | Effect |
| --- | --- |
| `captain --version` | Print the installed version |
| `captain init` | Create project settings without overwriting |
| `captain init --global` | Create home settings without overwriting |
| `captain update` | Upgrade the installed uv tool, subject to the owner guard |

## See also

- [Quickstart](quickstart.md)
- [The captain](captain.md)
- [Settings](settings.md)
- [Troubleshooting](troubleshooting.md)
