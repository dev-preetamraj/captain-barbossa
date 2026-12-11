"""Where captain state lives on disk, and how it is read and written.

Roots, the per-project namespace hash, atomic writes and the file lock. This is the
bottom of the package and imports nothing from it but runtime.
"""

import fcntl
import hashlib
import json
import os
import stat
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from . import checkout_identity
from .runtime import CaptainError


def project_root():
    """$CAPTAIN_PROJECT, else the enclosing Git checkout, else the cwd; execution.active_project
    adds the check that the cwd belongs to it."""
    if os.environ.get("CAPTAIN_PROJECT"):
        return Path(os.environ["CAPTAIN_PROJECT"]).resolve()
    checkout = checkout_identity.enclosing()
    project = checkout_identity.canonical(checkout)
    if checkout != project:
        for root in (state_root(), temp_root()):
            namespace = read_storage(root, checkout)
            if namespace.exists() and any(namespace.iterdir()):
                raise CaptainError(
                    f"Existing worktree-local captain state at {namespace}; "
                    "resolve it explicitly before using the canonical project namespace."
                )
    return project


def private_dir(path):
    if path.is_symlink():
        raise CaptainError(f"Memory directory must not be a symlink: {path}")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.stat().st_uid != os.getuid():
        raise CaptainError(f"Memory directory belongs to another user: {path}")
    path.chmod(0o700)
    return path


def _root(env_var, default):
    # CAPTAIN_STATE_ROOT/CAPTAIN_TEMP_ROOT let a launched child pin the exact roots its
    # parent resolved, so a default (no CAPTAIN_MEMORY_ROOT) parent doesn't get collapsed
    # onto one root when re-resolving XDG_STATE_HOME/tempfile defaults in the child's env.
    value = os.environ.get(env_var, os.environ.get("CAPTAIN_MEMORY_ROOT", default))
    return Path(value).expanduser().absolute()


def temp_root():
    """Ephemeral root for session data; the OS may reclaim it between reboots."""
    return _root(
        "CAPTAIN_TEMP_ROOT", str(Path(tempfile.gettempdir()) / f"captain-barbossa-{os.getuid()}")
    )


def socket_directory():
    """Short private per-incarnation socket root; remove only after writer shutdown."""
    # macOS TMPDIR and durable session paths can exceed sockaddr_un's 104 bytes.
    root = Path("/tmp").resolve() / f"captain-sockets-{os.getuid()}"
    try:
        root.mkdir(mode=0o700)
    except FileExistsError:
        pass
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise CaptainError(f"Socket root must be owned by this user and private: {root}")
        directory = Path(tempfile.mkdtemp(prefix="i-", dir=root))
    finally:
        os.close(fd)
    return directory


_warned_temp_state_root = False


def state_root():
    """Durable root for project-scope graph.json; survives OS temp cleanup."""
    xdg = os.environ.get("XDG_STATE_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".local" / "state"
    root = _root("CAPTAIN_STATE_ROOT", str(base / "captain-barbossa"))
    global _warned_temp_state_root
    if not _warned_temp_state_root and root.is_relative_to(Path(tempfile.gettempdir())):
        # A captain launched before the state/temp split exported one root into its
        # children, so the "durable" graph lands where the OS reclaims it.
        _warned_temp_state_root = True
        print(
            f"captain: durable memory root {root} is inside the OS temp directory; "
            "restart the captain so project memory outlives temp cleanup.",
            file=sys.stderr,
        )
    return root


def rooted_storage(root, project):
    project = project.resolve()
    if root.resolve().is_relative_to(project):
        raise CaptainError("Memory root must be outside the project repository.")
    private_dir(root)
    project_id = hashlib.sha256(os.fsencode(project)).hexdigest()
    return private_dir(root / project_id)


def storage(project):
    return rooted_storage(temp_root(), project)


def state_storage(project):
    return rooted_storage(state_root(), project)


# Beside the per-project namespaces, whose 64-hex-digit names it can never collide with.
USER_NAMESPACE = "user"


def user_storage():
    """Cross-project captain preferences: one namespace per user, in no project's."""
    return private_dir(private_dir(state_root()) / USER_NAMESPACE)


def _check_existing_dir(path):
    # Read-only provenance check; a missing directory is fine and nothing is repaired.
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    except OSError as exc:
        raise CaptainError(f"Cannot inspect memory directory {path}: {exc}") from exc
    if not stat.S_ISDIR(info.st_mode):
        raise CaptainError(f"Memory path is not a directory: {path}")
    if info.st_uid != os.getuid():
        raise CaptainError(f"Memory directory belongs to another user: {path}")
    if info.st_mode & 0o022:
        raise CaptainError(f"Memory directory is writable by others: {path}")


def read_storage(root, project):
    """Resolve an existing storage namespace without mkdir, chmod, locks or migration."""
    project = project.resolve()
    if root.resolve().is_relative_to(project):
        raise CaptainError("Memory root must be outside the project repository.")
    return read_namespace(root, hashlib.sha256(os.fsencode(project)).hexdigest())


def read_namespace(root, name):
    """Resolve root/name, checked but never created, chmodded or locked."""
    path = root / name
    for item in (root, path):
        if item.is_symlink():
            raise CaptainError(f"Memory directory must not be a symlink: {item}")
        _check_existing_dir(item)
    return root.resolve() / name


def read_json(path, *, max_bytes=None):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise CaptainError(f"Cannot read memory at {path}: not a regular file.")
            with os.fdopen(fd, "rb", closefd=False) as file:
                data = file.read() if max_bytes is None else file.read(max_bytes + 1)
        finally:
            os.close(fd)
        if max_bytes is not None and len(data) > max_bytes:
            raise CaptainError(f"Cannot read memory at {path}: larger than {max_bytes} bytes.")
        return json.loads(data)
    except (ValueError, OSError, RecursionError) as exc:
        raise CaptainError(f"Cannot read memory at {path}: {exc}") from exc


def read_cursor(path):
    """The stored offset into a crew's event log; a missing cursor means read from the start."""
    return read_json(path) if path.exists() else 0


def write_text(path, text):
    fd, name = tempfile.mkstemp(prefix=".captain-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def write_json(path, data):
    write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def durable(path, value):
    """Write JSON and fsync newly created ancestor directories, not just the rename."""
    write_json(path, value)
    for parent in path.parents:
        fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


OWNER_LOCK_TIMEOUT = 0.5


@contextmanager
def lock(path, timeout=None):
    """Hold the file lock; with a timeout, raise rather than wait past it."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_NONBLOCK | os.O_NOFOLLOW, 0o600)
    except OSError as exc:
        raise CaptainError(f"Cannot lock {path}: {exc}") from exc
    try:
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise CaptainError(f"Cannot lock {path}: not a regular file.")
            os.fchmod(fd, 0o600)
            deadline = None if timeout is None else time.monotonic() + timeout
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | (0 if deadline is None else fcntl.LOCK_NB))
                    break
                except BlockingIOError as exc:
                    if time.monotonic() >= deadline:
                        raise CaptainError(f"[lock-timeout] {path} stayed locked.") from exc
                    time.sleep(0.05)
        except OSError as exc:
            raise CaptainError(f"Cannot lock {path}: {exc}") from exc
        yield
    finally:
        os.close(fd)
