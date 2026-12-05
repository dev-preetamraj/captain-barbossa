"""Owned, headless Herdr sessions for panel crew and the side panel that fronts them."""

import contextlib
import os
import re
import signal
import time
from uuid import uuid4

from . import runtime
from .runtime import HERDR_ERRORS, CaptainError
from .store import lock, read_json, write_json

RECORD = "crew-server.json"
RECORD_LIMIT = 4096
LAUNCH_LIMIT = 65536


def record(directory):
    if directory is None:
        return {}
    path = directory / RECORD
    if not path.exists():
        return {}
    owned = read_json(path, max_bytes=RECORD_LIMIT)
    endpoint = owned.get("endpoint") if isinstance(owned, dict) else None
    if not (
        isinstance(endpoint, dict)
        and isinstance(endpoint.get("name"), str)
        and re.fullmatch(r"cb-[0-9a-z]{1,12}", endpoint["name"])
        and all(isinstance(owned.get(flag, False), bool) for flag in ("exited", "deleted"))
        and ("workspace" not in owned or isinstance(owned["workspace"], str) and owned["workspace"])
        and isinstance(owned.get("generation", ""), str | None)
    ):
        raise CaptainError(f"Invalid crew server record at {path}; inspect it before relaunching.")
    return owned


def launch_record(directory):
    try:
        launch = read_json(directory / "captain.json", max_bytes=LAUNCH_LIMIT)
    except HERDR_ERRORS:
        return {}
    return launch if isinstance(launch, dict) else {}


def close_panel(launch):
    """Close the launch's side panel only while its pane still has the recorded terminal."""
    pane, terminal = launch.get("panel"), launch.get("panel_terminal_id")
    if not all(isinstance(value, str) and value for value in (pane, terminal)):
        return
    with contextlib.suppress(*HERDR_ERRORS):
        actual = runtime.herdr("pane", "get", pane).get("pane", {})
        if actual.get("terminal_id") == terminal:
            runtime.herdr("pane", "close", pane)


def panel_launch(directory):
    """Whether the current launch started a side panel on its own crew server.

    Routing follows what this launch did, not the [panel] setting, which can change
    under a running captain.
    """
    if directory is None:
        return False
    launch = launch_record(directory)
    generation = launch.get("generation")
    if not launch.get("panel") or not generation:
        return False
    return record(directory).get("generation") == generation


def recruitable(directory):
    """The record only once its server is ready with a workspace; crew route nowhere else."""
    owned = record(directory)
    return owned if owned.get("workspace") and not owned.get("deleted") else {}


def running(endpoint):
    """Only Herdr's explicit not_running status counts as stopped; anything unclear raises."""
    status = runtime.herdr("status", "server", "--json", endpoint=endpoint, envelope=False)
    if status.get("running") is True:
        return True
    if status.get("running") is False and status.get("status") == "not_running":
        return False
    raise CaptainError(f"Herdr gave no clear status for crew server {endpoint['name']}.")


def start(directory, project, generation=None):
    """Stamp the launch generation under crew.lock so an older exit watcher leaves the server."""
    with lock(directory / "crew.lock"):
        return _start(directory, project, generation)


def _workspace(project, endpoint):
    created = runtime.herdr("workspace", "create", "--cwd", str(project), endpoint=endpoint)
    workspace = created.get("workspace", {}).get("workspace_id") or created.get("workspace_id")
    if not workspace:
        raise CaptainError("Herdr created no crew workspace identity.")
    return workspace


def _start(directory, project, generation):
    existing = record(directory)
    if existing and not existing.get("deleted"):
        if existing.get("workspace") and running(existing["endpoint"]):
            listed = runtime.herdr("workspace", "list", endpoint=existing["endpoint"])
            workspaces = listed.get("workspaces")
            if not isinstance(workspaces, list):
                raise CaptainError("Herdr listed no workspaces on the crew server.")
            if not any(
                isinstance(entry, dict) and entry.get("workspace_id") == existing["workspace"]
                for entry in workspaces
            ):
                # Someone closed it; crew recruited now need a workspace that exists.
                existing["workspace"] = _workspace(project, existing["endpoint"])
            existing.update(exited=False, generation=generation)
            write_json(directory / RECORD, existing)
            return existing
        stop(directory)
    endpoint = {"name": "cb-" + uuid4().hex[:12]}
    owned = {"endpoint": endpoint, "exited": False, "generation": generation}
    write_json(directory / RECORD, owned)
    owner, ready = None, False
    try:
        owner = runtime.herdr("server", endpoint=endpoint, background=True)
        deadline = time.monotonic() + 15
        while True:
            if owner.poll() is not None:
                raise CaptainError("Crew Herdr server exited before readiness.")
            try:
                # A successful API request also verifies the Unix socket path fits.
                runtime.herdr("workspace", "list", endpoint=endpoint, timeout=2)
                ready = True
                break
            except HERDR_ERRORS:
                if time.monotonic() >= deadline:
                    raise CaptainError(
                        "Crew Herdr server API did not become ready; check socket path length."
                    )
                time.sleep(0.1)
        owned["workspace"] = _workspace(project, endpoint)
        write_json(directory / RECORD, owned)
        return owned
    except BaseException as error:
        if owner is not None and not ready and owner.poll() is None:
            # An unready server cannot answer session stop; its own group is ours to end.
            with contextlib.suppress(ProcessLookupError):
                os.killpg(owner.pid, signal.SIGKILL)
        try:
            stop(directory)
        except HERDR_ERRORS as cleanup:
            error.add_note(f"Crew server cleanup failed; record kept: {cleanup}")
        if owner is not None:
            try:
                owner.wait(timeout=15)
            except HERDR_ERRORS as cleanup:
                error.add_note(f"Crew server owner did not exit: {cleanup}")
        raise


def stop(directory):
    owned = record(directory)
    if not owned or owned.get("deleted"):
        return
    endpoint = owned["endpoint"]
    if running(endpoint):
        try:
            runtime.herdr("session", "stop", endpoint["name"], "--json", envelope=False)
        except CaptainError:
            if running(endpoint):
                raise
        deadline = time.monotonic() + 15
        while running(endpoint):
            if time.monotonic() >= deadline:
                raise CaptainError("Owned crew server did not stop; retaining its record.")
            time.sleep(0.1)
    try:
        deleted = runtime.herdr("session", "delete", endpoint["name"], "--json", envelope=False)
    except CaptainError as exc:
        # Already gone: a relaunch must not stay blocked on a session Herdr no longer has.
        if not re.search(r"session[ _]not[ _]found", str(exc), re.IGNORECASE):
            raise
        deleted = {"deleted": True}
    if deleted.get("deleted") is not True:
        raise CaptainError("Owned crew server session was not deleted; retaining its record.")
    owned["deleted"] = True
    write_json(directory / RECORD, owned)


def finish(current, *, exiting=False, retired=None):
    """Callers hold crew.lock; it is a flock, so taking it here would self-deadlock."""
    owned = record(current.directory)
    if not owned or owned.get("deleted"):
        return
    if exiting:
        owned["exited"] = True
        write_json(current.directory / RECORD, owned)
    if not owned.get("exited"):
        return
    if any(
        name != retired
        and crew.get("herdr") == owned["endpoint"]
        and crew.get("status") != "dismissed"
        for name, crew in current.meta["crew"].items()
    ):
        return
    stop(current.directory)
    # A panel kept at captain exit only fronted this server's crew.
    close_panel(launch_record(current.directory))
