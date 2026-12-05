---
title: Quickstart
description: Start a captain, recruit a reviewer, acknowledge its report, and dismiss it.
section: Getting started
order: 3
---
This walkthrough takes you from a terminal captain to one completed crew assignment. Sign in to Codex and run the walkthrough in your project inside an interactive Herdr workspace.

## Install Captain Barbossa

```sh
curl -LsSf https://captainbarbossa.com/install.sh | sh
```

If the installer configures your PATH, open a new terminal before continuing. See [Install](install.md) for requirements.

## Start a captain

```sh
captain --agent codex
```

The current tab becomes **Captain Barbossa** and the native CLI starts with captain instructions. Its input, login, and conversation remain native. An omitted agent follows `[captain] agent`; the shipped empty setting asks you to choose.

Want to follow along from one tab? [Enable the side panel](captain.md#side-panel)
before launching to see crew, reports, and changed files beside the captain.

## Recruit a reviewer

Ask the captain:

```text
Recruit crew to review the current changes.
```

The captain's instructions default delegated read-only work to background crew. To issue the same request explicitly from a shell attached to the session:

```sh
captain crew --background --agent codex --task "Review the current changes"
```

The first available name is normally Jack. Background crew use Codex or pi and run one read-only turn. A direct `captain crew` command without `--background` or a background profile instead opens a foreground pane. Ask for a foreground reviewer if you want a native terminal; writable assignments normally use one.

## Wait and acknowledge

```sh
captain wait Jack --json
captain wait Jack --ack <delivery-id> --timeout 0
```

Use the delivery ID returned by the first command. A notification repeats until acknowledged; an acknowledgement can return the next notification, which also needs attention. A timeout is not completion. A successful background result produces a `done` report; failure produces an `error` delivery.

A pi captain supervises unresolved assignments automatically. Other captains keep a native background wait running. A crew's native CLI becoming idle never proves assignment completion.

## Finish the review

```sh
captain status
captain dismiss Jack
```

After acknowledging the outcome, dismiss the crew to free its name. Dismissal does not commit work. Background crew cannot receive `tell` or another assignment; recruit a new reviewer for a follow-up. Foreground crew support follow-ups and explicit handoffs as described in assignments and mail.

From a second shell, use `captain --session <session-id> ...`; `captain session` inside the captain environment prints the ID.

## See also

- [Assignments and mail](assignments.md)
- [Crew](crew.md)
- [Ownership and guardrails](ownership.md)
- [Dashboard](dashboard.md)
