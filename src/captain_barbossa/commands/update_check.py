"""Startup PyPI update check and `captain update`."""

import json
import subprocess
import urllib.request

from .. import __version__
from ..foundation import store
from ..foundation.runtime import CaptainError
from ..transport import protocol_state

PYPI_URL = "https://pypi.org/pypi/captain-barbossa/json"
TIMEOUT = 2
UPGRADE_COMMAND = ["uv", "tool", "upgrade", "captain-barbossa"]


def __getattr__(name):
    if name == "questionary":
        import questionary

        return questionary
    raise AttributeError(name)


def _latest_version():
    try:
        with urllib.request.urlopen(PYPI_URL, timeout=TIMEOUT) as response:
            return json.load(response)["info"]["version"]
    except Exception:
        # A flaky network or a PyPI response shape change must never block launch.
        return None


def _is_newer(latest, installed):
    try:
        return tuple(map(int, latest.split("."))) > tuple(map(int, installed.split(".")))
    except ValueError:
        return False


def upgrade():
    """Upgrade the installed tool. Returns uv's exit code.

    Refused while a protocol owner runs: it and its hooks would continue on replaced code.
    """
    # Protocol crew only run in durable sessions, all under the state root.
    running = protocol_state.running([store.state_root()])
    if running:
        crew = ", ".join(sorted({path.name.rsplit("-", 1)[0] for path in running}))
        raise CaptainError(
            f"[update-refused] Protocol crew still run on this version: {crew}. Dismiss them "
            "(or let their sessions end), then update."
        )
    try:
        return subprocess.run(UPGRADE_COMMAND).returncode
    except FileNotFoundError as exc:
        raise CaptainError("uv is not installed or is missing from PATH.") from exc


def check_for_update():
    """Prompt to upgrade if a newer release exists on PyPI; never raises."""
    latest = _latest_version()
    if not latest or not _is_newer(latest, __version__):
        return
    import questionary

    try:
        confirmed = questionary.confirm(
            f"captain-barbossa {latest} is available (installed {__version__}). Update now?",
            default=False,
        ).ask()
    except (KeyboardInterrupt, EOFError):
        return
    if confirmed:
        try:
            upgrade()
        except CaptainError as exc:
            print(f"captain: {exc}")
            return
