"""Curated crew rules and the bounded captain-facing profile index."""

import re
import sys
import tomllib
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path

from ..foundation import config, safe_read
from ..foundation.runtime import CaptainError

_NAME = re.compile(r"[a-z0-9][a-z0-9_-]*")
_FIELDS = {"revision", "use_when", "body"}
_USE_WHEN_MAX_BYTES = 256
_INDEX_MAX_BYTES = 4096


@dataclass(frozen=True)
class Profile:
    name: str
    revision: int
    use_when: str
    text: str
    origin: str


def _catalog():
    builtins = files("captain_barbossa.native").joinpath("profiles")
    personal = Path.home() / ".captain" / "profiles"
    result = {}
    for origin, directory in (("builtin", builtins), ("personal", personal)):
        try:
            entries = list(directory.iterdir())
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise CaptainError(f"Could not list skill profiles in {directory}: {exc}") from exc
        for entry in entries:
            if entry.name.endswith(".toml"):
                result.setdefault(entry.name.removesuffix(".toml"), []).append((origin, entry))
    return result


def _text(data, key):
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} must be a nonempty string")
    return value


def _parse(data, name, origin):
    table = tomllib.loads(data.decode("utf-8"))
    if unknown := table.keys() - _FIELDS:
        raise ValueError(f"unknown fields: {', '.join(sorted(unknown))}")
    if not _NAME.fullmatch(name):
        raise ValueError(
            "filename stem must start with a lowercase letter or digit and use only "
            "lowercase letters, digits, - or _"
        )
    revision = table.get("revision")
    if type(revision) is not int:
        raise ValueError("revision must be an integer")
    use_when = _text(table, "use_when")
    if not use_when.isprintable():
        raise ValueError("use_when must be one line of printable text")
    if len(use_when.encode("utf-8")) > _USE_WHEN_MAX_BYTES:
        raise ValueError(f"use_when exceeds the {_USE_WHEN_MAX_BYTES}-byte limit")
    body = _text(table, "body").strip()
    text = f"## Skill profile: {name} (revision {revision})\n\n{body}\n"
    return Profile(name, revision, use_when.strip(), text, origin)


class _InvalidProfile(CaptainError):
    pass


class _OversizedProfile(_InvalidProfile):
    pass


def _load(name, entries):
    if len(entries) != 1:
        raise CaptainError(f"Personal skill profile {name!r} may not reuse a built-in name.")
    origin, path = entries[0]
    limit = config.number("profiles", "max_bytes", kind=int)
    read_limit = limit + safe_read.MAX_BYTES
    error = f"Invalid skill profile {name!r} from {path}: "
    try:
        if origin == "builtin":
            with path.open("rb") as handle:
                data = handle.read(read_limit + 1)
            oversized = len(data) > read_limit
        else:
            home = Path.home()
            data, oversized = safe_read.read_bytes(
                home.resolve(), path.relative_to(home), read_limit
            )
    except (CaptainError, OSError, ValueError) as exc:
        raise _InvalidProfile(f"{error}{exc}") from exc
    if oversized:
        raise _OversizedProfile(f"{error}TOML file exceeds the {read_limit}-byte read limit")
    try:
        profile = _parse(data, name, origin)
        size = len(profile.text.encode("utf-8"))
    except ValueError as exc:
        raise _InvalidProfile(f"{error}{exc}") from exc
    if size > limit:
        raise _OversizedProfile(
            f"{error}Rendered skill profile {name!r} is {size} bytes (limit {limit})."
        )
    return profile


def _warn(message):
    print("Warning: " + " ".join(message.splitlines()), file=sys.stderr)


def _available():
    # Reserve space in the index for built-ins before considering personal profiles.
    for name, entries in sorted(_catalog().items(), key=lambda item: (item[1][0][0], item[0])):
        if len(entries) > 1:
            _warn(f"Ignoring {entries[1][1]}: personal profiles may not reuse a built-in name.")
            entries = entries[:1]
        origin, path = entries[0]
        try:
            profile = _load(name, entries)
        except _InvalidProfile as exc:
            if origin == "builtin" and not isinstance(exc, _OversizedProfile):
                raise
            _warn(str(exc))
        else:
            yield profile, path


def load(name: str) -> Profile:
    """Load a profile by name, without parsing unrelated profiles."""
    entries = _catalog().get(name)
    if entries is None:
        raise CaptainError(f"Unknown skill profile {name!r}.")
    return _load(name, entries)


def index() -> str:
    """The compact captain-facing profile selector."""
    lines = {}
    size = 0
    for profile, path in _available():
        line = f"{profile.name}: {profile.use_when}"
        added = len(line.encode("utf-8")) + bool(lines)
        if size + added > _INDEX_MAX_BYTES:
            message = f"Cannot list {path}: skill profile index exceeds {_INDEX_MAX_BYTES} bytes."
            if profile.origin == "builtin":
                raise CaptainError(message)
            _warn(message)
            continue
        lines[profile.name] = line
        size += added
    return "\n".join(lines[name] for name in sorted(lines))
