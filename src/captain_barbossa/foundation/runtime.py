"""External CLI execution and Herdr workspace discovery."""

import json
import os
import shutil
import subprocess
from pathlib import Path


class CaptainError(Exception):
    pass


# Every Herdr call goes through a subprocess, so these three always travel together.
HERDR_ERRORS = (CaptainError, subprocess.TimeoutExpired, OSError)


def check_text(value, what):
    if not value.strip() or len(value) > 8000 or "\x00" in value:
        raise CaptainError(f"Provide a {what} of 1–8000 characters, without NUL bytes.")


def inside_project(root, value, what):
    """Resolve value under root and return it project-relative, or refuse to leave."""
    path = (Path(root) / value).resolve()
    if not path.is_relative_to(root) or ".git" in path.relative_to(root).parts:
        raise CaptainError(f"{what} must stay inside the project, outside .git: {value}")
    return path.relative_to(root).as_posix()


def executable(name):
    path = shutil.which(name)
    if not path:
        raise CaptainError(f"{name} is not installed or is missing from PATH.")
    return path


def endpoint_args(endpoint: dict | None) -> list[str]:
    return ["--session", endpoint["name"]] if endpoint and "name" in endpoint else []


def herdr(
    *args,
    timeout=15,
    expect_output=True,
    raw=False,
    endpoint=None,
    background=False,
    envelope=True,
    interactive=False,
):
    command = [executable("herdr"), *endpoint_args(endpoint), *args]
    environment = {}
    if endpoint:
        environment["env"] = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith("HERDR_") or key == "HERDR_CONFIG_PATH"
        }
        if endpoint.get("socket_path"):
            environment["env"]["HERDR_SOCKET_PATH"] = endpoint["socket_path"]
    if interactive:
        if background:
            raise CaptainError("Interactive Herdr cannot run in the background.")
        result = subprocess.run(command, **environment)
        if result.returncode:
            raise CaptainError(f"Herdr attach exited with status {result.returncode}.")
        return {}
    if background:
        return subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            **environment,
        )
    result = subprocess.run(command, capture_output=True, text=True, timeout=timeout, **environment)
    if result.returncode:
        raise CaptainError(result.stderr.strip() or result.stdout.strip() or "Herdr failed.")
    if raw:
        # Terminal reads are plain text, not the JSON envelope every other command returns.
        return result.stdout
    if not expect_output and not result.stdout:
        return {}
    try:
        response = json.loads(result.stdout)
        if "error" in response:
            raise CaptainError(f"Herdr: {response['error']}")
        payload = response["result"] if envelope else response
        if not isinstance(payload, dict):
            raise ValueError("result must be an object")
        for key in ("pane", "root_pane", "agent"):
            if key in payload and not isinstance(payload[key], dict):
                raise ValueError(f"{key} must be an object")
        return payload
    except (ValueError, KeyError, TypeError) as exc:
        raise CaptainError(
            f"Herdr returned an unexpected response for herdr {' '.join(args[:2])}; "
            f"check its version. Raw stdout:\n{result.stdout}\nStderr:\n{result.stderr}"
        ) from exc


def in_workspace():
    return all(
        os.environ.get(key) for key in ("HERDR_WORKSPACE_ID", "HERDR_TAB_ID", "HERDR_PANE_ID")
    )


def current_pane():
    if not in_workspace():
        raise CaptainError("Run captain inside a Herdr workspace.")
    # Resolve the live pane: Herdr's launch-time IDs can be stale after a move.
    result = herdr("pane", "current", "--current")
    pane = result.get("pane", {})
    if not all(pane.get(key) for key in ("workspace_id", "tab_id", "pane_id")):
        raise CaptainError("Could not identify the current Herdr workspace and pane.")
    return pane


def created_terminal_id(pane_id, workspace_id, tab_id, endpoint=None):
    """Read a new pane's terminal ID back when Herdr's create response omitted it."""
    actual = herdr("pane", "get", pane_id, endpoint=endpoint).get("pane", {})
    if (actual.get("pane_id"), actual.get("workspace_id"), actual.get("tab_id")) != (
        pane_id,
        workspace_id,
        tab_id,
    ):
        raise CaptainError(
            "Herdr returned an unexpected response for herdr pane get; "
            "cannot verify the new pane's terminal identity."
        )
    return actual.get("terminal_id")
