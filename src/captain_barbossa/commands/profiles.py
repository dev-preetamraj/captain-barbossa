"""Skill profile discovery and explicit selection."""

from ..foundation import config
from ..foundation.runtime import CaptainError
from ..native import skill_profiles


def selected(name):
    """Reject removed recruitment presets before loading a skill profile."""
    if name is None:
        return None
    table = config.lookup("profiles")
    if isinstance(table, dict) and isinstance(table.get(name), dict):
        raise CaptainError(
            f"[profiles.{name}] recruitment presets were removed. Use plain --agent, --model, "
            "--background/--foreground, --checkout and --placement flags instead; "
            "--profile now selects a skill profile (captain profile list)."
        )
    return skill_profiles.load(name)


def add_arguments(commands):
    parser = commands.add_parser("profile", help="list or show skill profiles")
    actions = parser.add_subparsers(dest="profile_command", required=True)
    actions.add_parser("list", help="list skill profiles and when to use them")
    show = actions.add_parser("show", help="show a skill profile")
    show.add_argument("name")


def run(args):
    if args.profile_command == "list":
        print(skill_profiles.index())
    else:
        print(selected(args.name).text)
