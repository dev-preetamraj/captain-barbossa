"""Checkout discovery and immutable filesystem identity, independent of session storage."""

from pathlib import Path

from .runtime import CaptainError
from .safe_read import read_bytes


def enclosing(path=None):
    cwd = Path(path or Path.cwd()).resolve()
    for directory in (cwd, *cwd.parents):
        if (directory / ".git").exists():
            return directory
    return cwd


def _pointer(root, name):
    data, truncated = read_bytes(root, Path(name), limit=4096)
    if truncated:
        raise CaptainError(f"Oversized Git pointer: {root / name}")
    return data.decode("utf-8").strip()


def layout(path):
    """Recognize ordinary Git and reciprocal linked-worktree pointers, not ownership."""
    root = Path(path).resolve(strict=True)
    marker = root / ".git"
    if marker.is_dir() and not marker.is_symlink():
        return root, marker, marker
    if not marker.is_file() or marker.is_symlink():
        return root, None, None
    try:
        text = _pointer(root, ".git")
        if not text.startswith("gitdir: "):
            raise ValueError("invalid gitdir pointer")
        admin = (root / text[8:]).resolve(strict=True)
        if not (admin / "commondir").exists():
            return root, None, None  # Submodules and separate-git-dir keep local identity.
        common = (admin / _pointer(admin, "commondir")).resolve(strict=True)
        main = common.parent
        if (
            common.name != ".git"
            or not common.is_dir()
            or common.is_symlink()
            or admin.parent != common / "worktrees"
            or _pointer(admin, "gitdir") != str(marker)
        ):
            raise ValueError("non-reciprocal worktree pointer")
        return main, admin, common
    except (OSError, ValueError) as exc:
        raise CaptainError(f"Cannot validate linked checkout {root}: {exc}") from exc


def canonical(path):
    return layout(path)[0]


def _stamp(path):
    info = path.stat()
    return [info.st_dev, info.st_ino]


def _inode(stamp):
    # Device numbers can change on remount; keep them in the saved format only.
    if not isinstance(stamp, list) or len(stamp) != 2 or not all(type(n) is int for n in stamp):
        raise ValueError("invalid checkout identity")
    return stamp[1]


def _binding_key(binding):
    return binding | {
        key: _inode(stamp) if stamp is not None else None
        for key, stamp in binding.items()
        if key in {"identity", "gitdir_identity", "common_identity"}
    }


def bindings_match(left, right):
    """Compare saved checkout identities without relying on mount device numbers."""
    if not isinstance(left, dict) or not isinstance(right, dict):
        return False
    try:
        return _binding_key(left) == _binding_key(right)
    except ValueError:
        return False


def bind(path):
    root = Path(path).resolve(strict=True)
    project, admin, common = layout(root)
    if root == project:
        admin = common = None  # An ordinary folder may acquire Git after session creation.
    return {
        "path": str(root),
        "project": str(project),
        "identity": _stamp(root),
        "gitdir": str(admin) if admin else None,
        "gitdir_identity": _stamp(admin) if admin else None,
        "common_identity": _stamp(common) if common else None,
    }


def resolve(meta):
    """Legacy sessions retain their project root; a binding never falls back."""
    binding = meta.get("checkout")
    if "checkout" not in meta:
        return Path(meta["project"]).resolve()
    try:
        if not isinstance(binding, dict):
            raise ValueError("invalid checkout binding")
        path = Path(binding["path"])
        resolved = str(path.resolve(strict=True))
        if resolved != binding["path"] or _stamp(path)[1] != _inode(binding["identity"]):
            raise ValueError("checkout identity changed")
        if binding["gitdir"] is None:
            if binding["path"] != meta["project"] or binding["project"] != meta["project"]:
                raise ValueError("invalid ordinary checkout binding")
        elif binding["project"] != str(canonical(meta["project"])) or not bindings_match(
            bind(path), binding
        ):
            raise ValueError("linked checkout identity changed")
        return path
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise CaptainError(f"Session checkout unavailable or replaced: {exc}") from exc
