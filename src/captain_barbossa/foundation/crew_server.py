"""Owned, headless Herdr sessions for panel crew."""

import time
from uuid import uuid4

from . import runtime
from .runtime import HERDR_ERRORS, CaptainError
from .store import read_json, write_json


def record(directory):
    if directory is None:
        return {}
    path = directory / "crew-server.json"
    return read_json(path) if path.exists() else {}


def start(directory, project):
    existing = record(directory)
    if existing and not existing.get("deleted"):
        runtime.herdr("workspace", "list", endpoint=existing["endpoint"])
        existing["exited"] = False
        write_json(directory / "crew-server.json", existing)
        return existing
    endpoint = {"name": "cb-" + uuid4().hex[:12]}
    owned = {"endpoint": endpoint, "exited": False}
    write_json(directory / "crew-server.json", owned)
    owner = runtime.herdr("server", endpoint=endpoint, background=True)
    deadline = time.monotonic() + 15
    try:
        while True:
            if owner.poll() is not None:
                raise CaptainError("Crew Herdr server exited before readiness.")
            try:
                # A successful API request also verifies the Unix socket path fits.
                runtime.herdr("workspace", "list", endpoint=endpoint, timeout=2)
                break
            except HERDR_ERRORS:
                if time.monotonic() >= deadline:
                    raise CaptainError(
                        "Crew Herdr server API did not become ready; check socket path length."
                    )
                time.sleep(0.1)
        created = runtime.herdr("workspace", "create", "--cwd", str(project), endpoint=endpoint)
        workspace = created.get("workspace", {}).get("workspace_id") or created.get("workspace_id")
        if not workspace:
            raise CaptainError("Herdr created no crew workspace identity.")
        owned["workspace"] = workspace
        write_json(directory / "crew-server.json", owned)
        return owned
    except BaseException:
        stop(directory)
        owner.wait(timeout=15)
        raise


def stop(directory):
    owned = record(directory)
    if not owned or owned.get("deleted"):
        return
    name = owned["endpoint"]["name"]
    runtime.herdr("session", "stop", name, "--json", envelope=False)
    deadline = time.monotonic() + 15
    while runtime.herdr(
        "status", "server", "--json", endpoint=owned["endpoint"], envelope=False
    ).get("running"):
        if time.monotonic() >= deadline:
            raise CaptainError("Owned crew server did not stop; retaining its record.")
        time.sleep(0.1)
    runtime.herdr("session", "delete", name, "--json", envelope=False)
    owned["deleted"] = True
    write_json(directory / "crew-server.json", owned)


def finish(current, *, exiting=False, retired=None):
    owned = record(current.directory)
    if not owned or owned.get("deleted"):
        return
    if exiting:
        owned["exited"] = True
        write_json(current.directory / "crew-server.json", owned)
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
