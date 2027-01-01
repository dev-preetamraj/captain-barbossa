"""Native agent terminal interaction and pane parsing."""

import re
import shlex
import time
from dataclasses import replace
from typing import Protocol

from ..foundation import hosts, runtime
from ..foundation.runtime import HERDR_ERRORS, CaptainError
from ..foundation.sessions import Session
from .capabilities import REGISTRY, UNKNOWN
from .instructions import captain_command
from .models import normalized

POLL_INTERVAL = 0.2
# Consecutive idle polls before a freshly drawn native TUI accepts a submitted prompt.
READY_POLLS = 6
PROMPT_TIMEOUT = 5
TAIL_LINES = 40
MODEL_INTERVAL = 1
MODEL_TIMEOUT = 20
# Each CLI's own line after a switch: "Set model to Sonnet 5 …" / "Model changed to …" /
# Grok's "Switched to …".
MODEL_CONFIRMATIONS = ("set model to", "model changed to", "switched to")
# pi instead echoes "Model: <id>" at line start; its status bar never carries "model:".
PI_MODEL_CONFIRMATION = re.compile(r"^\s*Model:\s")
CODEX_PICKER_HEADER = "Select Model and Effort"
CODEX_PICKER_FOOTER = "enter select · esc back"
# A single space can be part of the label; the description is in a separate column.
CODEX_PICKER_ROW = re.compile(r"^[›»]?\s*([1-9])\.\s+(.+?)(?: \(current\))?(?:\s{2,}|$)")
CODEX_EFFORT_HEADER = "Select Reasoning Level"
# Claude Code says which of its two switches it made, and a retier may only ever be the
# one that left the user's own settings alone.
CLAUDE_SESSION_ONLY = "for this session only"
# Its /model picker, which has no search of its own: a numbered list of display names,
# opened focused on the model in use, and a footer naming the one key that switches
# without also saving. Several versions of a family are listed, so a row is the model
# asked for only when its whole label is, "Opus 5.5" never answering for "Opus 5".
CLAUDE_PICKER_HEADER = "Select model"
CLAUDE_PICKER_SESSION_ONLY = "use this session only"
CLAUDE_PICKER_SESSION_KEY = "s"
# A row, marked "❯" when it is the focused one. The scroll arrow of a truncated list sits
# in the same column and is not focus, and the model in use carries a mark of its own.
CLAUDE_PICKER_ROW = re.compile(
    r"^(?P<mark>❯)?\s*(?:[↓↑]\s*)?(?P<number>\d+)\.\s+(?P<label>.+?)(?:\s{2,}|$)"
)

CLAUDE_PICKER_IN_USE = "✔"
# The confirm modal Claude Code opens when a switch re-reads the conversation: its header,
# the "Yes, switch to <model>" option that names what is switched to, and the option that
# backs out. Yes is answered with Enter, since the digit lands in the composer.
CLAUDE_MODAL_HEADER = "Switch model?"
CLAUDE_MODAL_YES = re.compile(r"^(?P<mark>❯)?\s*1\.\s+Yes, switch to (?P<name>.+?)\s*$")
# What a truncated list keeps out of view ("… +2 models"), which moving down brings in.
CLAUDE_PICKER_MORE = re.compile(r"\+(\d+)\s+models?")
# One keypress' worth of redraw, polled rather than waited out.
CLAUDE_PICKER_STEP = 2
# How long a picker that has just opened may take to paint its focused row.
CLAUDE_PICKER_PAINT = 2
# Input-prompt glyphs of the native TUIs, which also open their status bars.
PROMPT_GLYPHS = ("❯", "›")
# Claude Code's mode footer, the pane's last line. Its trailing hints (" · ← for agents",
# shortcuts) come and go between versions, so only the mode itself identifies it.
CLAUDE_FOOTER = re.compile(r"^(?:⏸|⏵⏵) [a-z ]+ on\b")
# Pane chrome shared by the Claude Code and Codex TUIs: a bare box-drawing rule, an
# empty input prompt (provider placeholders need separate recognition),
# and the bottom status bar, which is always the last line and never starts like
# real transcript content (a bullet, a tree glyph, a spinner).
PANE_RULE = re.compile(r"^[─\-=━]+$")
PANE_EMPTY_PROMPT = re.compile(rf"^[{''.join(PROMPT_GLYPHS)}]\s*(Ask Codex to do anything)?$")
# Grok boxes its composer, so the prompt row is never the pane's last line: the box's
# bottom border is, carrying the model label ("╰── Grok 4.6 (high) ─╯").
GROK_COMPOSER_END = re.compile(r"^╰─+.*╯$")
GROK_COMPOSER_ROW = re.compile(rf"^│\s*[{''.join(PROMPT_GLYPHS)}]\s*(.*?)\s*│$")
PANE_STATUS_BAR_PREFIXES = ("•", "⏺", "└", "│", "✻", "✳", "?", "…", *PROMPT_GLYPHS, "⎿")
# Codex draws rate-limit and approval choices as a numbered list closed by a confirm
# line and keeps reporting the pane idle while one is showing. Enter would accept the
# default (silently switching the model), so a modal is needs-attention, not output.
PANE_MODAL_CONFIRM = re.compile(r"^Press enter to confirm or esc to \w+")
PANE_MODAL_OPTION = re.compile(r"^[›»]?\s*([1-9])\.\s+(\S+)")
PANE_MODAL_LINES = 20
# Codex's footer: a status row (model, directory or context use), up to two wrapped
# continuation rows, then a hint row with an optional "← for agents ·" prefix.
CODEX_STATUS = re.compile(r"^gpt-\S+ .* · (?:[~/]|Context \d+% used(?: ·|$))", re.IGNORECASE)
CODEX_STATUS_WRAP = 3
# Codex startup screens (update, hook trust): a numbered selection under a short header.
STARTUP_OPTION = re.compile(r"^[›»]?\s*(\d)\.\s+(.+?)\s*$")
STARTUP_HEADER_ROWS = 4
# A wrapped tail holds only the status row's own words, numbers and separators.
CODEX_STATUS_TAIL = re.compile(
    r"(?:(?:[\d.]+[KMkm%]?|in|out|used|left|weekly|context|·)(?:\s+|$))+"
)
CODEX_HINT = re.compile(
    r"(?:← for agents · )?\? for shortcuts(?:\s+⚠ \d+ warnings? · f2 to view)?"
    r"|esc again to edit previous message"
)
# A contextual suggestion is drawn dim (SGR 2); a typed draft carries no styling at all.
# Group captures the whole parameter list so a multi-parameter code (a truecolor prefix,
# "38;2;153;153;153") is consumed as one sequence instead of failing to match at all.
ANSI_SGR = re.compile(r"\x1b\[([\d;]*)m")
# A shell startup hook (oh-my-zsh's update check, etc.) asks a yes/no question that
# swallows the first keystroke of anything typed before it is answered. A bare
# trailing "?" is not enough on its own; a normal prompt can end in one too.
SHELL_QUESTION = re.compile(r"(\[[YyNn]/[YyNn]\]|\([YyNn]/[YyNn]\))\s*$")
SHELL_READY_TIMEOUT = 3
# nudge_block's gate for unsubmitted human text, which protocol escalates rather than
# typing over.
DRAFT_GATE = "user draft"
# A composer the screen cannot prove the contents of is its own gate, not a draft: a TUI
# still painting at launch reads exactly like a human mid-sentence, and calling it a draft
# held one crew's whole task behind DRAFT_EXPIRY.
UNREADABLE_GATE = "unreadable composer"
# Hold-age thresholds are diagnostic only; a blocked composer never expires.
DRAFT_EXPIRY = 1800
# Recheck an unreadable composer frequently while a launching TUI paints.
UNREADABLE_EXPIRY = 15
# Composer gates tracked by protocol.
HOLD_EXPIRY = {DRAFT_GATE: DRAFT_EXPIRY, UNREADABLE_GATE: UNREADABLE_EXPIRY}


# A hook-delivered crew's doorbell: one fixed string, safe to repeat and safe to drop,
# because its own hook supplies the body. Dropping it delays a turn, it loses nothing.
WAKE_LINE = "mail from the captain is waiting; keep working"


class MailCrew(Protocol):
    crew_id: str
    record: dict[str, object]
    session: Session


def inbox_line(crew: MailCrew) -> str:
    """The one line every ring ends with. Defined once: nudge types it, and nudge_block has to
    recognise it on screen to tell our own echo from a human's draft."""

    if REGISTRY.get(crew.record.get("provider"), UNKNOWN).hook_mail:
        return WAKE_LINE
    return (
        f"read your mail with `{captain_command(crew.session.directory.name)} inbox {crew.crew_id}`"
    )


def modal_start(lines):
    """Index of a trailing choice modal's first option, or None when there is none."""
    if not lines or not PANE_MODAL_CONFIRM.match(lines[-1]):
        return None
    window = range(max(len(lines) - PANE_MODAL_LINES, 0), len(lines) - 1)
    options = [index for index in window if PANE_MODAL_OPTION.match(lines[index])]
    return options[0] if options else None


def codex_without_footer(lines):
    """Codex's bottom block removed: status row, wrapped continuations, then the hint row.

    Anything unrecognised is left in place, so the composer check fails closed on it.
    """
    end = len(lines)
    hint = end > 0 and CODEX_HINT.fullmatch(lines[-1])
    if hint:
        end -= 1
    # A narrow pane wraps the status row; its continuation rows can never be a composer.
    for start in range(end - 1, max(end - 1 - CODEX_STATUS_WRAP, -1), -1):
        if CODEX_STATUS.match(lines[start]):
            return lines[:start]
        if not CODEX_STATUS_TAIL.fullmatch(lines[start]):
            break
    return lines


def startup_screen_name(lines):
    """Which Codex startup screen is the bottom block of `lines`, or None.

    The header, a contiguous numbered selection and the key hint must be the last rows, so
    a transcript that merely discusses hooks or lists numbered steps never matches.
    """
    if not lines:
        return None
    hint = lines[-1].casefold()
    trust = hint.startswith("enter confirm") and "esc" in hint
    update = hint.startswith("press enter to continue")
    if not (trust or update):
        return None
    end = len(lines) - 1
    start = end
    while start and STARTUP_OPTION.match(lines[start - 1]):
        start -= 1
    options = [STARTUP_OPTION.match(line) for line in lines[start:end]]
    if len(options) < 2 or [int(o.group(1)) for o in options] != list(range(1, len(options) + 1)):
        return None
    first = options[0].group(2).casefold()
    header = " ".join(lines[max(start - STARTUP_HEADER_ROWS, 0) : start]).casefold()
    if trust and first.startswith("review hooks") and "hooks need review" in header:
        return "Codex hook trust prompt"
    if update and first.startswith("update now") and "update available" in header:
        return "Codex update prompt"
    return None


def claude_picker_rows(lines):
    """Claude Code's /model picker rows as (number, label, focused), in listed order.

    A label is what the picker lists the model under, casefolded and without the mark it
    puts on the one in use, and never its description: the recommended row describes
    itself with another model's name.
    """
    rows = []
    for line in lines:
        row = CLAUDE_PICKER_ROW.match(line)
        if row:
            label = row.group("label").replace(CLAUDE_PICKER_IN_USE, "").strip().casefold()
            rows.append((int(row.group("number")), label, bool(row.group("mark"))))
    return rows


def claude_switch_state(lines, label):
    """Where Claude Code's switch to `label` stands: "modal", "applied", or None.

    Read from the bottom up and stopped at the picker's own header, so a confirmation left
    in the tail by an earlier switch can never stand in for this one.
    """
    for line in reversed(lines):
        if CLAUDE_MODAL_HEADER in line:
            return "modal"
        lowered = line.casefold()
        if "set model to" in lowered:
            return "applied" if f"set model to {label} for this session only" in lowered else None
        if CLAUDE_PICKER_HEADER in line:
            return None
    return None


def claude_picker_focused(rows):
    return next((row for row in rows if row[2]), None)


def claude_picker_steps(lines):
    """Twice the list's length, counting the rows a truncated list is holding out of view."""
    hidden = CLAUDE_PICKER_MORE.search(" ".join(lines))
    return 2 * (len(claude_picker_rows(lines)) + (int(hidden.group(1)) if hidden else 0))


def claude_picker_key(rows, label, focused):
    """Which way to move focus: toward the wanted row, or on down to the rows out of view."""
    wanted = next((row for row in rows if row[1] == label), None)
    return "up" if wanted and wanted[0] < focused[0] else "down"


def shell_ready_for_input(pane_id, timeout=SHELL_READY_TIMEOUT, *, endpoint=None):
    """Whether a brand-new shell pane shows no persistent yes/no question.

    Only reports: a shell startup question is left for a human, never answered or
    typed into. Blank, changing, or unreadable panes fail open so launch is not
    blocked by inconclusive observations.
    """
    deadline = time.monotonic() + timeout
    while True:
        try:
            output = runtime.herdr(
                "pane",
                "read",
                pane_id,
                "--lines",
                "5",
                raw=True,
                timeout=10,
                **({"endpoint": endpoint} if endpoint else {}),
            )
        except HERDR_ERRORS:
            return True
        lines = [line.strip() for line in output.splitlines() if line.strip()]
        if not lines or not SHELL_QUESTION.search(lines[-1]):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(POLL_INTERVAL)


class Pane:
    """One named native agent's terminal."""

    def __init__(self, agent_name, endpoint=None, record=None):
        self.agent_name = agent_name
        self.endpoint = endpoint
        self.host, self.terminal = hosts.restore(
            record
            or {
                "agent": agent_name,
                "pane": agent_name,
                "herdr": endpoint,
            }
        )
        self.app = bool(record and record.get("host"))

    def send_text(self, text):
        return self.host.send_text(self.terminal, text)

    def send_keys(self, *keys):
        return self.host.send_keys(self.terminal, keys)

    def close(self, pane_id):
        terminal = self.terminal if self.app else replace(self.terminal, pane=pane_id)
        return self.host.close(terminal)

    def read_screen(self, *, ansi=False, visible=False):
        return self.host.read_screen(self.terminal, lines=TAIL_LINES, ansi=ansi, visible=visible)

    def herdr(self, *args, **kwargs):
        if self.endpoint:
            kwargs["endpoint"] = self.endpoint
        return runtime.herdr(*args, **kwargs)

    @property
    def read_command(self):
        """The Herdr read a user can paste, on this agent's own server."""
        if self.app:
            return (
                f"HC_SOCKET={shlex.quote(self.terminal.endpoint)} "
                f"hc read {shlex.quote(self.terminal.terminal_id)}"
            )
        route = runtime.endpoint_args(self.endpoint)
        return " ".join(["herdr", *route, "agent", "read", self.agent_name])

    def lines(self, keep_status=False, keep_blank=False, source=None):
        """The non-blank tail of the crew's pane, as stripped lines, without the status bar.

        Composer checks retain chrome and blank rows to avoid mistaking a draft for a footer.
        source="visible" reads the screen as drawn, which works while the agent is not idle.
        """
        try:
            if source == "visible":
                raise CaptainError("agent_not_idle")
            output = self.read_screen()
        except CaptainError as exc:
            if not re.search(r"\bagent_not_idle\b", str(exc)):
                raise
            output = self.read_screen(visible=True)
        lines = [line.strip() for line in output.splitlines() if keep_blank or line.strip()]
        if (
            not keep_status
            and lines
            and "·" in lines[-1]
            and not lines[-1].startswith(PANE_STATUS_BAR_PREFIXES)
        ):
            lines = lines[:-1]
        return lines

    def startup_screen(self):
        """Name of a Codex update or hook-trust screen awaiting a human, else None."""
        try:
            return startup_screen_name(self.lines(keep_status=True, source="visible"))
        except HERDR_ERRORS:
            return None

    def draft_pending(self, provider=None):
        """Whether the composer must not be typed into: any gate, including an unreadable one."""
        try:
            return self._gate(provider) is not None
        except HERDR_ERRORS:
            return True

    def _gate(self, provider: str | None = None, echo: str | None = None) -> str | None:
        """Which gate holds the composer, or None when it is provably safe to type.

        Empty and unreadable are different facts: an empty composer is no gate at all, and
        an unreadable one gets its own. Both hold until the composer is provably clear.
        """
        text, styled = self._composer(provider)
        if text is None:
            return UNREADABLE_GATE
        # A composer still showing the ring we typed is ours, not a draft; otherwise a landed
        # ring gates the next one. Only an exact match counts, so a wrong guess parks mail
        # rather than typing over a human. The wake line is ours whoever asks: a hook-delivered
        # crew's pane keeps rendering it after submission, and every reader but the ring itself
        # passes no echo, so without this a landed doorbell gates `model` for the whole session.
        if not text or text == echo or text == WAKE_LINE:
            return None
        if self.app and provider == "claude":
            row = self.host.styled_row(self.terminal, styled)
            styled = [] if row is None else [row]
        return None if self._dim_suggestion(text, styled) else DRAFT_GATE

    def _dim_suggestion(self, text: str, lines: list[str]) -> bool:
        """Whether the composer's plain-text content is really a dim native suggestion.

        The native TUI dims a suggestion (SGR 2) between the prompt glyph and the text,
        and never dims what the user actually typed. Only that span decides it; a coloured
        glyph or a trailing reset elsewhere on the line must not change the verdict.
        """
        for line in lines:
            stripped = ANSI_SGR.sub("", line)
            if stripped[:1] not in PROMPT_GLYPHS or stripped[1:].strip() != text:
                continue
            # The glyph is followed by a plain space or an NBSP depending on the version.
            after = line[line.index(stripped[0]) + 1 :].lstrip("\xa0 ")
            codes = []
            while True:
                match = ANSI_SGR.match(after)
                if not match:
                    break
                codes.extend(match.group(1).split(";") if match.group(1) else ["0"])
                after = after[match.end() :].lstrip("\xa0 ")
            # Core paints the whole suggestion in one dim span, never just a prefix.
            if self.app and (codes[-1:] != ["2"] or not after.startswith(text)):
                return False
            return bool(codes) and "2" in codes and all(code in ("0", "2") for code in codes)
        return False

    def composer(self, provider=None):
        """Return a visible composer, or None when the screen cannot prove its contents."""
        return self._composer(provider)[0]

    def _composer(self, provider: str | None = None) -> tuple[str | None, list[str]]:
        """Retain TUI styling or the plain app tail to verify against Core's paint."""
        output = self.read_screen(ansi=not self.app)
        styled = output.splitlines()
        lines = [
            ANSI_SGR.sub("", line).strip()
            for line in styled
            if provider == "pi" or ANSI_SGR.sub("", line).strip()
        ]
        while lines and not lines[-1]:
            lines.pop()
        if modal_start(lines) is not None:
            return None, styled
        if provider == "grok":
            # A wrapped draft leaves no prompt row above the border, so it reads unreadable.
            row = GROK_COMPOSER_ROW.fullmatch(lines[-2]) if len(lines) >= 2 else None
            if row and GROK_COMPOSER_END.fullmatch(lines[-1]):
                return row.group(1), styled
            return None, styled
        if provider == "pi":
            # Anchor to the footer; transcript rulers across a blank gap are not editor rows.
            start = max(0, len(lines) - 5)
            while start and lines[start - 1]:
                start -= 1
            borders = [
                index
                for index in range(start, len(lines))
                if re.fullmatch(r"─{3,}|── .+─+", lines[index])
            ]
            # The startup update notice has two rulers of its own, before the editor.
            if len(borders) == 4:
                start, end = borders[:2]
                if (
                    end == start + 4
                    and re.fullmatch(r"─{3,}", lines[start])
                    and lines[start] == lines[end]
                    and lines[start + 1] == "Update Available"
                    and re.fullmatch(
                        r"New version \d+\.\d+\.\d+ is available\. Run pi update",
                        lines[start + 2],
                    )
                    and lines[start + 3] == "Changelog: https://pi.dev/changelog"
                    and end < len(lines) - 5
                    and not any(lines[end + 1 : -5])
                ):
                    borders = borders[2:]
            if (
                len(lines) >= 5
                and lines[-2].startswith(("/", "~"))
                and re.search(r"(?:[\d.]+%|\?)/[\d.]+[kKmM]?(?:\s|$)", lines[-1])
                and re.fullmatch(r"─{3,}", lines[-3])
                and borders == [len(lines) - 5, len(lines) - 3]
                and len(lines[-5]) == len(lines[-3])
                and not lines[-4]
            ):
                return "", styled
            return None, styled
        if provider == "claude" and len(lines) >= 4 and CLAUDE_FOOTER.match(lines[-1]):
            lines.pop()
            # A user statusLine draws its rows between the composer's bottom rule and the
            # footer; without a rule below it the composer is still unreadable.
            while lines and not PANE_RULE.fullmatch(lines[-1]):
                lines.pop()
        if provider == "codex":
            lines = codex_without_footer(lines)
        # ponytail: recognize only an unobscured, single-line composer; fail closed otherwise.
        while lines and (PANE_RULE.fullmatch(lines[-1]) or lines[-1] == "? for shortcuts"):
            lines.pop()
        if not lines or lines[-1][:1] not in PROMPT_GLYPHS:
            return None, styled
        if self.app and provider == "claude":
            plain = [row for row in styled if row.strip()]
            return lines[-1][1:].strip(), plain[len(lines) - 1 :]
        text = "" if PANE_EMPTY_PROMPT.fullmatch(lines[-1]) else lines[-1][1:].strip()
        return text, styled

    def agent_status(self):
        """Herdr's own view of the agent: idle, working, done, or blocked."""
        state = self.host.terminal_state(self.terminal)
        if self.app and not state.live:
            raise CaptainError("Herdr app terminal is finished; cannot reattach.")
        return state.status

    def pane_record(self, pane_id: str) -> dict[str, object]:
        """Herdr's record of a pane, readable before its agent is registered by name.

        A falsey `agent` proves absence; an unreported app provider is a read error."""
        if self.app:
            state = self.host.terminal_state(self.terminal)
            if state.live and not state.provider:
                raise CaptainError("Herdr app terminal provider is not reported yet.")
            return {
                "pane_id": self.terminal.pane,
                "terminal_id": self.terminal.terminal_id,
                "workspace_id": self.terminal.space,
                "tab_id": self.terminal.tab,
                "agent": state.provider if state.live else None,
                "agent_status": state.status,
            }
        return self.herdr("pane", "get", pane_id, timeout=5).get("pane", {})

    def screen(self, pane_id=None):
        """The visible screen's non-blank lines, by pane ID when known."""
        if not pane_id or self.app:
            return self.lines(keep_status=True, source="visible")
        output = self.herdr(
            "pane",
            "read",
            pane_id,
            "--source",
            "visible",
            "--lines",
            str(TAIL_LINES),
            raw=True,
            timeout=10,
        )
        return [line.strip() for line in output.splitlines() if line.strip()]

    def nudge_block(self, crew):
        """Return the live pane gate holding a mail nudge, if any."""
        status = self.agent_status()
        if status is None:
            raise CaptainError(f"{self.agent_name} is not registered.")
        if status == "blocked" or modal_start(self.lines()) is not None:
            return "approval prompt"
        # Herdr reports a crew that just finished a turn as "done", not "idle"; it is as
        # ringable as idle, and every other status check here already pairs the two.
        # A busy crew holds the ring whatever its provider: a mid-turn pane has no
        # provable composer, so _gate below would hold it regardless, and
        # overriding that too means typing into a line that may hold a human's text.
        # Its mail arrives at the turn boundary, via the `done` refusal or the Stop hook.
        if status not in ("idle", "done"):
            return "agent not idle"
        return self._gate(crew.record.get("provider"), echo=inbox_line(crew))

    def draft(self, provider=None):
        """What a reported gate is holding, for diagnostics.

        None when the screen cannot prove the composer's contents.
        """
        try:
            return self._composer(provider)[0]
        except HERDR_ERRORS:
            return None

    def nudge(self, crew, text=None):
        """Ring an idle crew. A first ring may carry the mail body as a trusted prompt."""
        body = f"{text}\n{inbox_line(crew)}" if text else inbox_line(crew)
        self.send_text(f" {body}" if body.startswith("-") else body)

    def wait_for_crew(self, pane_id, provider, timeout=30):
        """Wait for the native CLI to hold a settled idle state, not just to be detected.

        A TUI that has only just drawn itself silently drops a submitted prompt, so idle is
        trusted only after READY_POLLS consecutive polls. Returns the status it settled on;
        a blocked agent is running and registered, held at a screen that needs the user.
        """
        deadline = time.monotonic() + timeout
        idle_polls = 0
        while time.monotonic() < deadline:
            if self.app:
                state = self.host.terminal_state(self.terminal)
                registered = state.live and state.provider == provider
                ready = registered and state.status == "idle" and not self.draft_pending(provider)
                idle_polls = idle_polls + 1 if ready else 0
                if registered and (
                    state.status in ("done", "blocked") or idle_polls >= READY_POLLS
                ):
                    return state.status
                time.sleep(POLL_INTERVAL)
                continue
            pane = self.herdr("pane", "get", pane_id, timeout=5).get("pane", {})
            if pane.get("agent") == provider:
                status = pane.get("agent_status")
                idle_polls = idle_polls + 1 if status == "idle" else 0
                if status in ("done", "blocked") or idle_polls >= READY_POLLS:
                    self.herdr("agent", "rename", pane_id, self.agent_name)
                    actual_name = self.herdr("agent", "get", pane_id).get("agent", {}).get("name")
                    if actual_name != self.agent_name:
                        raise CaptainError(
                            f"Agent rename failed for pane {pane_id}: "
                            f"expected {self.agent_name!r}, got {actual_name!r}."
                        )
                    return status
            time.sleep(POLL_INTERVAL)
        raise CaptainError(f"{provider} did not become ready within {timeout} seconds.")

    def await_(self, match, timeout, keep_status=False):
        """Poll the crew's pane until match(lines) returns something, or None on timeout.

        A native picker draws its key hints on the last line, which reads exactly like a
        status bar, so looking for one needs the tail kept whole.
        """
        deadline = time.monotonic() + timeout
        while True:
            found = match(self.lines(keep_status=keep_status))
            if found is not None:
                return found
            if time.monotonic() >= deadline:
                return None
            time.sleep(MODEL_INTERVAL)

    def choice_modal(self):
        """Whether the pane is showing a native choice modal, which reads as idle to Herdr."""
        try:
            return modal_start(self.lines()) is not None
        except HERDR_ERRORS:
            return True

    def model_landed(self, names, timeout, provider=None, after=0):
        """Whether the pane shows the native CLI's own switch confirmation for this model.

        Each CLI echoes the new model, but Claude Code prints its display name ("Sonnet 5"),
        so any of the model's known names counts. Claude Code's own line also says whether
        it saved the model as the user's default, and that switch is never a confirmation.
        """

        def confirmation(lines):
            # A tail that scrolled past the picker can still hold an earlier session-only
            # line, so a claude switch counts only once a new one has printed since `after`.
            if provider == "claude" and sum(CLAUDE_SESSION_ONLY in line for line in lines) <= after:
                return None
            for line in reversed(lines):
                if provider == "claude" and CLAUDE_PICKER_HEADER in line:
                    return None
                lowered = line.casefold()
                confirmed = (
                    PI_MODEL_CONFIRMATION.match(line)
                    if provider == "pi"
                    else any(marker in lowered for marker in MODEL_CONFIRMATIONS)
                )
                if confirmed:
                    # A line saying the model was saved as the default means Claude Code
                    # already wrote it to the user's settings; that is refused, not counted.
                    if provider == "claude" and CLAUDE_SESSION_ONLY not in lowered:
                        return None
                    return any(name in lowered for name in names) or None
            return None

        return bool(self.await_(confirmation, timeout))

    def claude_session_count(self):
        """How many session-only confirmations the pane's tail holds right now."""
        return sum(CLAUDE_SESSION_ONLY in line for line in self.lines(keep_status=True))

    def claude_picker_open(self, timeout):
        """Claude Code's /model picker once it is up and listing rows, or no lines at all."""

        def opened(lines):
            listed = claude_picker_rows(lines) and any(
                CLAUDE_PICKER_HEADER in line for line in lines
            )
            return lines if listed else None

        return self.await_(opened, timeout, keep_status=True) or []

    def claude_pick_model(self, label, timeout):
        """Drive Claude Code's /model picker to a switch this crew's session alone.

        `/model <id>` sets the model and saves it as the user's default for new sessions;
        the picker's own session-only key is the one delivery that does not. It has no
        search, and it opens focused on the model in use, so focus is moved one keypress
        at a time and that key is pressed only on a row the pane has just shown as focused
        and labelled exactly the model asked for. A move selects nothing, so every other
        outcome refuses having changed which row is focused and nothing else.
        """
        screen = self.claude_picker_open(timeout)
        if not screen:
            raise CaptainError(
                f"Claude Code did not open its /model picker. Read the pane before "
                f"retrying: {self.read_command}"
            )
        if not claude_picker_focused(claude_picker_rows(screen)):
            # A picker that has just opened may still be painting its focus marker.
            screen = (
                self.await_(
                    lambda lines: (
                        lines if claude_picker_focused(claude_picker_rows(lines)) else None
                    ),
                    CLAUDE_PICKER_PAINT,
                    keep_status=True,
                )
                or screen
            )
        rows = claude_picker_rows(screen)
        focused = claude_picker_focused(rows)
        for _ in range(claude_picker_steps(screen)):
            if not focused:
                raise CaptainError(
                    f"Claude Code's picker is drawing no focused row, so none of them can be "
                    f"pressed. Read the pane and close the picker with esc: "
                    f"{self.read_command}"
                )
            if focused[1] == label:
                if not self.await_(
                    lambda lines: any(CLAUDE_PICKER_SESSION_ONLY in line for line in lines) or None,
                    CLAUDE_PICKER_STEP,
                    keep_status=True,
                ):
                    raise CaptainError(
                        f"Claude Code's picker offered no session-only switch on its "
                        f"'{label}' row, so it was never pressed. Read the pane and close "
                        f"the picker with esc: {self.read_command}"
                    )
                baseline = self.claude_session_count()
                self.send_keys(CLAUDE_PICKER_SESSION_KEY)
                self.claude_confirm(label, timeout)
                return baseline
            self.send_keys(claude_picker_key(rows, label, focused))
            moved = self.claude_picker_moved(focused)
            if not moved:
                raise CaptainError(
                    f"Claude Code's picker kept focus on its '{focused[1]}' row instead of "
                    f"moving towards '{label}', so nothing was pressed. Read the pane and "
                    f"close the picker with esc: {self.read_command}"
                )
            rows, focused = moved, claude_picker_focused(moved)
        raise CaptainError(
            f"Claude Code's picker never focused a '{label}' row, stopping on "
            f"'{focused[1]}'. Nothing was pressed; read the pane and close the picker "
            f"with esc: {self.read_command}"
        )

    def claude_confirm(self, label, timeout):
        """Settle Claude Code's answer to `s`: an applied switch, or its confirm modal.

        With no modal the switch is already applied and its own line names it, so there is
        nothing to answer. A modal is answered only when it names the model asked for and its
        "Yes" is the focused option, with Enter: the digit lands in the composer instead.
        Nothing here proves the switch stayed in this session. model_landed reads the line
        Claude Code prints after it, which must say "for this session only".
        """

        def settled(lines):
            state = claude_switch_state(lines, label)
            return (state, lines) if state else None

        found = self.await_(settled, timeout, keep_status=True)
        if not found or found[0] == "applied":
            return
        option = next(
            (
                match
                for match in (CLAUDE_MODAL_YES.match(line) for line in reversed(found[1]))
                if match
            ),
            None,
        )
        if option is None:
            raise CaptainError(
                "Claude Code's confirm could not be read: no 'Yes, switch to' option is on "
                "the pane, so nothing was confirmed. Read the pane and press esc to go back: "
                f"{self.read_command}"
            )
        if option.group("name").casefold() != label:
            raise CaptainError(
                f"Claude Code's confirm asks to switch to {option.group('name')}, not "
                f"'{label}', so nothing was confirmed. Read the pane and press esc to go "
                f"back: {self.read_command}"
            )
        if not option.group("mark"):
            raise CaptainError(
                f"Claude Code's confirm has its Yes option unfocused, so nothing was "
                f"confirmed. Read the pane and press esc to go back: "
                f"{self.read_command}"
            )
        self.send_keys("enter")

    def claude_picker_moved(self, off):
        """The picker's rows once its focus has left the `off` row, or none on timeout."""

        def moved(lines):
            rows = claude_picker_rows(lines)
            return rows if rows and claude_picker_focused(rows) not in (None, off) else None

        return self.await_(moved, CLAUDE_PICKER_STEP, keep_status=True) or []

    def codex_pick_model(self, model, timeout):
        """Drive Codex's /model picker, which takes no argument and lists models by number."""

        wanted = normalized(model)
        scroll_marker = None

        def option(lines):
            nonlocal scroll_marker
            scroll_marker = None
            if not lines or not (
                lines[-1] == CODEX_PICKER_FOOTER or PANE_MODAL_CONFIRM.match(lines[-1])
            ):
                return None
            digit = marker = None
            for line in reversed(lines[:-1]):
                if line == CODEX_PICKER_HEADER:
                    scroll_marker = marker
                    return digit
                if line in ("↓", "↑"):
                    marker = line
                row = CODEX_PICKER_ROW.match(line)
                if row and normalized(row.group(2)) == wanted:
                    digit = row.group(1)
            return None

        def effort(lines):
            return any(line.startswith(CODEX_EFFORT_HEADER) for line in lines) or None

        digit = self.await_(option, timeout, keep_status=True)
        if digit is None:
            if scroll_marker:
                raise CaptainError(
                    f"Codex's /model picker has more rows off-screen ({scroll_marker}); "
                    f"{model} is not in the visible rows. Scroll the picker in Codex to "
                    f"check for it: {self.read_command}"
                )
            raise CaptainError(
                f"Codex did not list {model} in its /model picker. Read the pane and close "
                f"the picker with esc: {self.read_command}"
            )
        self.send_keys(digit)
        # Choosing a model opens a reasoning-level list; Enter keeps the highlighted default.
        if self.await_(effort, timeout):
            self.send_keys("enter")
