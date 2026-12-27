"""Native signal decisions, independent of hook trust, launch and plugin policy."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Signals:
    # Its own hook hands mail to the model, so the body never crosses a terminal.
    hook_mail: bool = False
    # An exact /model ID switches straight away, with no picker.
    direct_model: bool = False
    # Its hooks can gate crew tool calls; says nothing about whether they are trusted.
    managed_gate: bool = False
    # Its hooks report each call outcome; the rest settle a creation lazily.
    post_tool: bool = False
    # Approvals can show as a modal no hook reports, so wait reads the screen.
    modal_poll: bool = False


# Unknown or missing providers opt into none of these decisions.
UNKNOWN = Signals()
REGISTRY: dict[str | None, Signals] = {
    "claude": Signals(hook_mail=True, managed_gate=True, post_tool=True),
    "codex": Signals(managed_gate=True, modal_poll=True),
    "pi": Signals(direct_model=True, managed_gate=True, modal_poll=True),
    "grok": Signals(direct_model=True, modal_poll=True),
}
