"""Bounded, no-follow reads of project files and a hardened read-only Git, shared by inspect and worktrees."""

import errno
import os
import resource
import stat
import subprocess
import sys
import tempfile
import time
from collections import OrderedDict
from contextlib import ExitStack, contextmanager
from functools import lru_cache
from pathlib import Path

from .runtime import CaptainError

MAX_BYTES = 64 * 1024


MAX_ENTRIES = 10_000


TIMEOUT = 5


SKIP_DIRS = {
    ".git",
    ".venv",
    "venv",
    "build",
    "dist",
    "__pycache__",
    ".ruff_cache",
    ".mypy_cache",
    ".pytest_cache",
    ".tox",
    "target",
    ".next",
    "node_modules",
}


# /usr/bin/git on macOS is a launcher for the mutable xcode-select toolchain.
GIT = Path(
    "/Library/Developer/CommandLineTools/usr/bin/git"
    if sys.platform == "darwin"
    else "/usr/bin/git"
)


def fail(code, message):
    raise CaptainError(f"Inspection {code}: {message}")


def check_deadline(deadline):
    if time.monotonic() >= deadline:
        fail("timeout", f"read exceeded {TIMEOUT} seconds.")


def relative(root, value):
    path = Path(value)
    if path.is_absolute():
        try:
            path = path.relative_to(root)
        except ValueError:
            fail("outside-root", "path must stay inside the selected scope.")
    if ".." in path.parts or "\0" in str(path):
        fail("outside-root", "parent traversal and NUL bytes are not allowed.")
    return path


@contextmanager
def _open_root(root):
    """Open an absolute directory without following a symlink in any component."""
    root = Path(root)
    if not root.is_absolute():
        fail("outside-root", "inspection roots must be absolute.")
    fd = os.open(root.anchor, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in root.parts[1:]:
            next_fd = os.open(
                part,
                os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                dir_fd=fd,
            )
            os.close(fd)
            fd = next_fd
        yield fd
    finally:
        os.close(fd)


@contextmanager
def _open(root, path):
    """Walk from an authorized canonical root without following swapped-in symlinks."""
    path = relative(root, path)
    with _open_root(root) as root_fd, _open_at(root_fd, path) as fd:
        yield fd


@contextmanager
def _open_at(root_fd, path):
    fd = root_fd
    try:
        for index, part in enumerate(path.parts):
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            if index < len(path.parts) - 1:
                flags |= os.O_DIRECTORY
            next_fd = os.open(part, flags, dir_fd=fd)
            if fd != root_fd:
                os.close(fd)
            fd = next_fd
        yield fd
    finally:
        if fd != root_fd:
            os.close(fd)


class _ByteReader:
    def __init__(self, root, root_fd):
        self.root, self.root_fd = root, root_fd
        self.directories = OrderedDict()
        soft_limit, _ = resource.getrlimit(resource.RLIMIT_NOFILE)
        # Leave room for the file being read and other users of process descriptors.
        self.directory_limit = 256
        if soft_limit != resource.RLIM_INFINITY:
            self.directory_limit = max(1, min(self.directory_limit, soft_limit - 32))

    def _open_child(self, name, flags, parent):
        try:
            return os.open(name, flags, dir_fd=parent)
        except OSError as exc:
            if exc.errno != errno.EMFILE:
                raise
            for key, (_, fd) in list(self.directories.items()):
                if fd != parent:
                    os.close(fd)
                    del self.directories[key]
        return os.open(name, flags, dir_fd=parent)

    @contextmanager
    def parent(self, path):
        parts = relative(self.root, path).parts
        fd = self.root_fd
        for index, part in enumerate(parts[:-1]):
            info = os.stat(part, dir_fd=fd, follow_symlinks=False)
            if not stat.S_ISDIR(info.st_mode):
                raise NotADirectoryError("Path component is not a no-follow directory")
            key = parts[: index + 1]
            identity = info.st_dev, info.st_ino
            saved = self.directories.get(key)
            if saved is not None and saved[0] != identity:
                os.close(saved[1])
                del self.directories[key]
                saved = None
            if saved is None:
                child = self._open_child(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, fd)
                try:
                    opened = os.fstat(child)
                except OSError:
                    os.close(child)
                    raise
                saved = ((opened.st_dev, opened.st_ino), child)
                self.directories[key] = saved
                if len(self.directories) > self.directory_limit:
                    _, (_, oldest) = self.directories.popitem(last=False)
                    os.close(oldest)
            else:
                self.directories.move_to_end(key)
            fd = saved[1]
        yield fd, parts[-1] if parts else "."

    def metadata(self, path):
        with self.parent(path) as (fd, name):
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode):
                fail("unsupported-file", "only regular files can be read.")
            return info

    def __call__(self, path, limit=MAX_BYTES):
        with self.parent(path) as (parent, name):
            fd = self._open_child(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, parent)
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    fail("unsupported-file", "only regular files can be read.")
                with os.fdopen(fd, "rb", closefd=False) as file:
                    data = file.read(limit + 1)
            finally:
                os.close(fd)
            return data[:limit], len(data) > limit


@contextmanager
def byte_reader(root):
    """Pin the root and reuse bounded directory FDs, rechecking every component per read."""
    with _open_root(root) as root_fd:
        reader = _ByteReader(root, root_fd)
        try:
            yield reader
        finally:
            for _, fd in reader.directories.values():
                os.close(fd)


def read_bytes(root, path, limit=MAX_BYTES):
    with byte_reader(root) as read:
        return read(path, limit)


def walk_files(root, path, deadline, *, metadata=False):
    pending, scanned = [path], 0
    while pending:
        if not metadata:
            check_deadline(deadline)
        current = pending.pop()
        if len(current.parts) > 64:
            fail("limit", "directory nesting exceeds 64 levels.")
        with ExitStack() as stack:
            try:
                fd = stack.enter_context(_open(root, current))
            except FileNotFoundError:
                # Git maintenance can remove discovered metadata before we open it.
                if metadata and current != path:
                    continue
                raise
            mode = os.fstat(fd).st_mode
            if stat.S_ISREG(mode):
                yield current
                continue
            if not stat.S_ISDIR(mode):
                fail("unsupported-file", "only regular files and directories can be inspected.")
            entries = []
            with os.scandir(fd) as iterator:
                for entry in iterator:
                    if not metadata:
                        check_deadline(deadline)
                    scanned += 1
                    if not metadata and scanned > MAX_ENTRIES:
                        fail("limit", f"scan exceeds {MAX_ENTRIES} directory entries.")
                    if not metadata and entry.name in SKIP_DIRS:
                        continue
                    if (
                        metadata
                        and current == Path(".git")
                        and entry.name in ("hooks", "lfs", "modules", "rr-cache")
                    ):
                        continue
                    # Worktree config is read separately, only for the selected checkout.
                    if (
                        metadata
                        and entry.name == "config.worktree"
                        and (current == path or current.parent == path / "worktrees")
                    ):
                        continue
                    try:
                        mode = entry.stat(follow_symlinks=False).st_mode
                    except FileNotFoundError:
                        if metadata:
                            continue
                        raise
                    if stat.S_ISLNK(mode):
                        if metadata:
                            fail("unsupported-git", "Git metadata contains a symlink.")
                        continue
                    if metadata and current.parts[:2] == (".git", "objects") and stat.S_ISREG(mode):
                        yield current / entry.name
                    elif stat.S_ISREG(mode) or stat.S_ISDIR(mode):
                        entries.append(current / entry.name)
                    elif metadata:
                        fail("unsupported-git", "Git metadata contains a special file.")
            pending.extend(sorted(entries, reverse=True))


def decode_text(data):
    try:
        if b"\0" in data:
            raise UnicodeError
        return data.decode("utf-8")
    except UnicodeError:
        fail("binary", "file is not UTF-8 text.")


def _git_location(root):
    """(parent, common gitdir, this checkout's gitdir), never following external pointers."""
    root = Path(root)
    with _open(root, Path(".git")) as fd:
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            return root, Path(".git"), Path(".git")
    data, cut = read_bytes(root, Path(".git"), limit=4096)
    pointer = decode_text(data).strip()
    if cut or not pointer.startswith("gitdir: "):
        fail("unsupported-git", "invalid linked worktree pointer.")
    admin = Path(os.path.abspath(root / pointer[8:]))
    for common in admin.parents:
        if (
            common.name == ".git"
            and admin.relative_to(common).parts[0] == "modules"
            and len(admin.relative_to(common).parts) > 1
            and root.is_relative_to(common.parent)
        ):
            if (root / pointer[8:]).resolve(strict=True) != admin:
                fail("unsupported-git", "submodule gitdir contains a symlink.")
            gitdir = admin.relative_to(common.parent)
            return common.parent, gitdir, gitdir
    common = admin.parent.parent
    if admin.parent.name != "worktrees" or common.name != ".git":
        fail("unsupported-git", "linked worktree is not registered in an ordinary repo.")
    parent = common.parent
    for name, expected in (("commondir", "../.."), ("gitdir", str(root / ".git"))):
        data, cut = read_bytes(parent, admin.relative_to(parent) / name, limit=4096)
        if cut or decode_text(data).strip() != expected:
            fail("unsupported-git", "linked worktree registration is not reciprocal.")
    return parent, Path(".git"), admin.relative_to(parent)


def _git_bool(data, key, value):
    """The key's last value as Git parses it; only canonical spellings skip the Git run."""
    if value is not None:
        return value
    result = subprocess.run(
        [
            *git_command(GIT),
            "config",
            "--null",
            "--no-includes",
            "--file",
            "-",
            "--type=bool",
            "--get-all",
            key,
        ],
        input=data,
        capture_output=True,
        cwd="/",
        env=git_environment(),
        timeout=TIMEOUT,
    )
    if result.returncode:
        fail("unsupported-git", f"Invalid {key} boolean.")
    return result.stdout.split(b"\0")[-2] == b"true"


@lru_cache(maxsize=32)
def _config_entries(data):
    # Only parsing is memoized: config bytes and path safety are rechecked per command.
    result = subprocess.run(
        [*git_command(GIT), "config", "--null", "--list", "--no-includes", "--file", "-"],
        input=data,
        capture_output=True,
        cwd="/",
        env=git_environment(),
        timeout=TIMEOUT,
    )
    if result.returncode:
        fail("unsupported-git", "Git config contains unsupported syntax.")
    return result.stdout.split(b"\0")


def _validate_config(root, gitdir, checkout, name, *, metadata_only=False):
    submodule = gitdir.parts[:2] == (".git", "modules")
    worktree_seen = False
    booleans = {"core.bare": False, "extensions.worktreeconfig": False}
    data, cut = read_bytes(root, gitdir / name, limit=1024 * 1024)
    if cut:
        fail("unsupported-git", "Git config exceeds 1048576 bytes.")
    decode_text(data)
    for entry in _config_entries(data):
        if not entry:
            continue
        key, _, value = entry.partition(b"\n")
        raw_key = key.decode("utf-8")
        key = raw_key.lower()
        value = value.decode("utf-8")
        if key == "core.worktree" and submodule:
            target = root / gitdir / value
            if Path(os.path.abspath(target)) != checkout or target.resolve(strict=True) != checkout:
                fail("unsupported-git", "submodule core.worktree is not reciprocal.")
            worktree_seen = True
            continue
        value = value.lower()
        section = key.split(".", 1)[0]
        driver = section == "filter" or (section in ("diff", "merge") and key.count(".") > 1)
        disabled_lfs = raw_key.split(".")[1:-1] == ["lfs"] and key in (
            "filter.lfs.clean",
            "filter.lfs.smudge",
            "filter.lfs.process",
            "filter.lfs.required",
        )
        if section in ("include", "includeif") or (
            driver and not metadata_only and not disabled_lfs
        ):
            fail("unsupported-git", f"Git config contains an unsupported section: {section}.")
        if key == "core.worktree" or (key == "diff.external" and not metadata_only):
            fail("unsupported-git", f"Git config contains an unsupported setting: {key}.")
        if key in booleans:
            # One noncanonical value means Git must validate all occurrences of this key.
            if booleans[key] is not None:
                booleans[key] = {"true": True, "false": False}.get(value)
        elif section == "extensions" and not (
            key == "extensions.objectformat" and value in ("sha1", "sha256")
        ):
            fail("unsupported-git", f"Git config contains an unsupported extension: {key}.")
    if _git_bool(data, "core.bare", booleans["core.bare"]):
        fail("unsupported-git", "Git config contains an unsupported setting: core.bare.")
    if submodule and name == "config" and not worktree_seen:
        fail("unsupported-git", "submodule config has no reciprocal core.worktree.")
    return data, _git_bool(data, "extensions.worktreeconfig", booleans["extensions.worktreeconfig"])


def _git_configs(root, parent, common, admin, *, metadata_only=False):
    config, enabled = _validate_config(parent, common, root, "config", metadata_only=metadata_only)
    worktree = None
    if enabled:
        try:
            worktree, _ = _validate_config(
                parent, admin, root, "config.worktree", metadata_only=metadata_only
            )
        except FileNotFoundError:
            pass
    return config, worktree


def validate_git_config(root, *, metadata_only=False):
    root = Path(root)
    config, _ = _git_configs(root, *_git_location(root), metadata_only=metadata_only)
    return config


@contextmanager
def private_git(root, *, metadata_only=False):
    """Isolate executable metadata; object links retain a read-only swap race."""
    root = Path(root)
    parent, common, admin = _git_location(root)
    config, worktree_config = _git_configs(root, parent, common, admin, metadata_only=metadata_only)
    head, cut = read_bytes(parent, admin / "HEAD", limit=4096)
    if cut:
        fail("unsupported-git", "Git HEAD exceeds 4096 bytes.")
    with tempfile.TemporaryDirectory(prefix="captain-git-") as directory:
        private = Path(directory)
        (private / "config").write_bytes(config)
        if worktree_config is not None:
            (private / "config.worktree").write_bytes(worktree_config)
        (private / "HEAD").write_bytes(head)
        (private / "info").mkdir()
        # Highest precedence, including over nested attributes and index fallbacks.
        # Unlike GIT_ATTR_SOURCE, this also works on Git older than 2.43.
        (private / "info/attributes").write_text("* !filter !diff !merge\n")
        try:
            exclude, cut = read_bytes(parent, common / "info/exclude")
        except (OSError, CaptainError):
            exclude, cut = b"", True
        if not cut:
            (private / "info/exclude").write_bytes(exclude)
        (private / "objects/info").mkdir(parents=True)
        for name in ("refs", "packed-refs"):
            (private / name).symlink_to(parent / common / name)
        (private / "index").symlink_to(parent / admin / "index")
        with _open(parent, admin) as fd:
            for name in os.listdir(fd):
                if name.startswith("sharedindex."):
                    (private / name).symlink_to(parent / admin / name)
        # Never expose objects/info, even when alternates appear after a cached scan.
        # Only 257 candidate directories are checked, not every loose object.
        with _open(parent, common / "objects") as fd:
            if not stat.S_ISDIR(os.fstat(fd).st_mode):
                fail("unsupported-git", "Git objects must be a plain directory.")
            for name in ("pack", *(f"{value:02x}" for value in range(256))):
                try:
                    mode = os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode
                except FileNotFoundError:
                    continue
                if not stat.S_ISDIR(mode):
                    fail("unsupported-git", "Git object directories must be plain directories.")
                (private / "objects" / name).symlink_to(parent / common / "objects" / name)
        env = git_environment()
        env.update(GIT_DIR=str(private), GIT_WORK_TREE=str(root))
        yield env


def unsupported_git_metadata(path):
    return (
        path.name in ("commondir", "gitdir") and path.parts[:2] != (".git", "worktrees")
    ) or path.name in ("alternates", "http-alternates")


def git_metadata_and_executable(root, deadline):
    """Check Git metadata and executable ownership, but not repository config."""
    checkout = root
    root, gitdir, _ = _git_location(checkout)
    if gitdir != Path(".git"):
        validate_git_config(checkout, metadata_only=True)
    for path in walk_files(root, gitdir, deadline, metadata=True):
        if unsupported_git_metadata(path):
            fail(
                "unsupported-git",
                "alternate object stores and unregistered Git directories are unsupported.",
            )
    executable = GIT.resolve(strict=True)
    for item in (executable, *executable.parents):
        info = item.stat()
        if info.st_uid != 0 or info.st_mode & 0o022:
            fail("unsupported-git", "Git must be a root-owned system executable.")
    return executable


def hardened_git(root, deadline):
    """Validate the checkout's Git metadata and return the root-owned Git executable."""
    executable = git_metadata_and_executable(root, deadline)
    validate_git_config(root)
    return executable


def git_environment():
    return {
        "PATH": "/usr/bin:/bin",
        "HOME": "/dev/null",
        "XDG_CONFIG_HOME": "/dev/null",
        "LANG": "C",
        "LC_ALL": "C",
        "TZ": "UTC",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_SYSTEM": "/dev/null",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_ATTR_NOSYSTEM": "1",
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_ALLOW_PROTOCOL": "",
        "GIT_LITERAL_PATHSPECS": "1",
    }


def git_command(executable):
    command = [str(executable), "--no-pager", "--no-optional-locks"]
    for setting in (
        "filter.lfs.clean=",
        "filter.lfs.smudge=",
        "filter.lfs.process=",
        "filter.lfs.required=false",
        "core.fsmonitor=false",
        "core.hooksPath=/dev/null",
        "core.attributesFile=/dev/null",
        "core.excludesFile=/dev/null",
        "core.sshCommand=false",
        "core.gitProxy=false",
        "core.askPass=false",
        "core.pager=false",
        "core.editor=false",
        "core.alternateRefsCommand=false",
        "sequence.editor=false",
        "credential.helper=",
        "credential.interactive=false",
        "diff.ignoreSubmodules=all",
        "diff.orderFile=/dev/null",
        "mailmap.file=/dev/null",
        "mailmap.blob=",
        "log.mailmap=false",
        "status.submoduleSummary=false",
        "submodule.recurse=false",
        "protocol.allow=never",
        "maintenance.auto=false",
        "gc.auto=0",
    ):
        command.extend(("-c", setting))
    return command
