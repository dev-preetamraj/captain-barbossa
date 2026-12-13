"""Maintain personal desktop panel clones without replacing user edits."""

import fcntl
import hashlib
import json
import os
import re
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from .. import __version__
from ..foundation import herdr_app, hosts, processes
from ..foundation.runtime import CaptainError
from ..foundation.store import read_json, write_json
from ..native.instructions import python_command

ASSETS = Path(__file__).with_name("herdr_app_mods")
CHANGELOG = Path(__file__).parent.parent / "CHANGELOG.md"
MANIFEST = "captain-panel.json"
RELEASE = "data/captain-crew/release.json"
EDITOR_FILES = frozenset({"gpui-kit.d.ts", "jsconfig.json"})
MAX_ASSET_BYTES = 2 * 1024 * 1024


def app_home():
    return Path(os.environ.get("HERDR_APP_HOME", Path.home() / ".config/herdr-app"))


def _argv():
    return [python_command(), "-P", "-m", "captain_barbossa"]


def _release_notes(version):
    try:
        changelog = CHANGELOG.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None
    for section in re.split(r"^##[ \t]+", changelog, flags=re.MULTILINE)[1:]:
        heading, _, body = section.partition("\n")
        if heading.startswith(f"[{version}]"):
            return body.strip("\n") if body.strip() else None
    return None


def _json(value):
    return (json.dumps(value, indent=2, sort_keys=True) + "\n").encode()


def _hash(value):
    return hashlib.sha256(value).hexdigest()


def _read(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_ASSET_BYTES:
        raise CaptainError(f"Unsafe or missing Herdr asset: {path}")
    return path.read_bytes()


def _tree(path):
    if path.is_symlink() or not path.is_dir():
        raise CaptainError(f"Unsafe or missing Herdr asset directory: {path}")
    result = {}
    for item in path.rglob("*"):
        if item.name in EDITOR_FILES:
            continue
        if item.is_symlink():
            raise CaptainError(f"Refusing symlink in Herdr assets: {item}")
        if item.is_file():
            result[item.relative_to(path).as_posix()] = _read(item)
    return result


def _object(value, field):
    if not isinstance(value, dict):
        raise CaptainError(f"Invalid {field}: expected a JSON object.")
    return value


def _array(value, field):
    if not isinstance(value, list):
        raise CaptainError(f"Invalid {field}: expected a JSON array.")
    return value


def _nodes(node):
    node = _object(node, "Herdr layout node")
    if "id" in node and not isinstance(node["id"], str):
        raise CaptainError("Invalid Herdr layout node ID: expected a string.")
    yield node
    for child in _array(node.get("children", []), "Herdr layout children"):
        yield from _nodes(child)


def _crew_frame(pane):
    style = {key: pane[key] for key in ("background", "border", "radius") if key in pane}
    corners = pane.get("corners")
    radii = [] if corners is None else _object(corners, "Herdr pane corners").get("radii", [])
    _array(radii, "Herdr pane corner radii")
    if any(type(radius) not in (int, float) for radius in radii):
        raise CaptainError("Invalid Herdr pane corner radii: expected numbers.")
    # Unlike tab panes, composition nodes can't combine a corner mask with their own border.
    if not style.get("radius") and len(radii) == 4 and all(r == radii[0] for r in radii):
        style["radius"] = radii[0]
    return style


def _crew_pane(layout, main, panel, body):
    pane = main["content"]["pane"]
    header = pane["header"]["height"]
    detail = {
        "id": "crew-detail",
        "type": "block",
        "content": {"mod": "captain-crew", "props": {"bare": True}},
    }
    non_terminal = [*body["children"], detail]
    if "padding" in panel:
        for child in non_terminal:
            child.setdefault("padding", panel["padding"])
        del panel["padding"]

    options = _object(layout.get("options", {}), "Herdr layout options")
    gaps = _object(options.get("pane_gaps", {}), "Herdr pane_gaps option")
    patches = _object(gaps.get("set", {}), "Herdr pane_gaps patch set")
    for patch in patches.values():
        patch = _object(patch, "Herdr pane_gaps patch")
        panel_patch = _object(patch.get("panel", {}), "Herdr panel patch")
        if "padding" in panel_patch:
            for child in non_terminal:
                target = _object(patch.setdefault(child["id"], {}), "Herdr panel child patch")
                target.setdefault("padding", panel_patch["padding"])
            del panel_patch["padding"]
        main_patch = _object(patch.get("main", {}), "Herdr main patch")
        content = _object(main_patch.get("content", {}), "Herdr main content patch")
        pane_patch = _object(content.get("pane", {}), "Herdr pane patch")
        if pane_patch:
            patch["crew-frame"] = _crew_frame({**pane, **pane_patch})
            head = pane_patch.get("header")
            if head is not None and "height" in _object(head, "Herdr pane header patch"):
                height = head["height"]
                if type(height) not in (int, float):
                    raise CaptainError("Invalid Herdr pane header patch height: expected a number.")
                patch["crew-live-head"] = {"size": {"px": height}}
        backdrop = {key: main_patch[key] for key in ("background", "padding") if key in main_patch}
        if backdrop:
            patch["crew-live"] = backdrop

    body["children"].append(
        {
            "id": "captain",
            "type": "column",
            "children": [
                detail,
                {
                    "id": "crew-live",
                    "type": "column",
                    "hidden": True,
                    **{key: main[key] for key in ("background", "padding") if key in main},
                    "children": [
                        {
                            "id": "crew-frame",
                            "type": "column",
                            **_crew_frame(pane),
                            "children": [
                                {
                                    "id": "crew-live-head",
                                    "type": "block",
                                    "size": {"px": header},
                                    "content": {
                                        "mod": "captain-crew",
                                        "props": {"part": "terminal-head"},
                                    },
                                },
                                {
                                    "id": "crew-agent",
                                    "type": "block",
                                    "content": {"agent": "focused"},
                                },
                            ],
                        }
                    ],
                },
            ],
        }
    )


def _patch_source(source, mod):
    path = ASSETS / f"captain-{mod}/patches.json"
    patches = _array(read_json(path, max_bytes=MAX_ASSET_BYTES), f"sheet-{mod} patches")
    for pair in patches:
        if (
            not isinstance(pair, list)
            or len(pair) != 2
            or not all(isinstance(part, str) for part in pair)
            or not pair[0]
        ):
            raise CaptainError(f"Invalid sheet-{mod} patch: expected an anchor and replacement.")
        old, new = pair
        if source.count(old) != 1:
            raise CaptainError(f"Herdr sheet-{mod} changed; Captain panel patch no longer matches.")
        source = source.replace(old, new)
    return source


def assets(home, version):
    """Build and validate everything before touching a destination."""
    layout = read_json(home / "layouts/main.json", max_bytes=MAX_ASSET_BYTES)
    nodes = list(_nodes(layout))
    bodies = [node for node in nodes if node.get("id") == "panel-body"]
    tabs = [
        node
        for node in nodes
        if _object(node.get("content", {}), "Herdr layout content").get("mod") == "sheet-tabs"
    ]
    changes = [node for node in nodes if node.get("id") == "changes"]
    sidebars = [node for node in nodes if node.get("id") == "sidebar"]
    mains = [node for node in nodes if node.get("id") == "main"]
    panels = [node for node in nodes if node.get("id") == "panel"]
    if any(len(matches) != 1 for matches in (bodies, tabs, changes, sidebars, mains, panels)):
        raise CaptainError("Herdr main layout changed; Captain panel clone needs an update.")
    main_content = mains[0].get("content", {})
    pane = _object(main_content.get("pane", {}), "Herdr main pane")
    header = _object(pane.get("header", {}), "Herdr main pane header")
    if (
        mains[0].get("type") != "block"
        or main_content.get("tab") != "active"
        or type(header.get("height")) not in (int, float)
    ):
        raise CaptainError("Herdr main pane frame changed; Captain panel clone needs an update.")
    agents = [node for node in _nodes(sidebars[0]) if node.get("id") == "agents"]
    if (
        len(agents) != 1
        or agents[0].get("type") != "block"
        or agents[0].get("content", {}).get("mod") != "sheet-side"
        or _object(agents[0]["content"].get("props", {}), "Herdr Agents props").get("part")
        != "agents"
    ):
        raise CaptainError("Herdr Agents slot changed; Captain panel clone needs an update.")
    panel_ids = {
        "captain",
        "crew-detail",
        "crew-live",
        "crew-frame",
        "crew-live-head",
        "crew-agent",
    }
    if (
        bodies[0].get("type") != "stack"
        or bodies[0] not in panels[0].get("children", [])
        or any(n.get("id") in panel_ids for n in nodes)
    ):
        raise CaptainError("Herdr panel stack changed; Captain panel clone needs an update.")
    agents[0]["content"]["mod"] = "captain-side"
    tabs[0]["content"]["mod"] = "captain-tabs"
    changes[0]["content"] = {"mod": "captain-changes", "props": {"bare": True}}
    _crew_pane(layout, mains[0], panels[0], bodies[0])
    layout["cloned_from"] = {"name": "main", "version": version}
    result = {
        "layouts/captain.json": _json(layout),
        "data/captain-crew/captain.json": _json({"argv": _argv()}),
        RELEASE: _json({"version": __version__, "notes": _release_notes(__version__)}),
    }
    clone = _tree(home / "mods/sheet-tabs")
    source = _patch_source(clone["main.js"].decode(), "tabs")
    source = source.replace("mods/sheet-tabs/", "mods/captain-tabs/").replace(
        'mod: "sheet-tabs"', 'mod: "captain-tabs"'
    )
    clone["main.js"] = source.encode()
    metadata = _object(json.loads(clone["mod.json"]), "Herdr sheet-tabs metadata")
    metadata["cloned_from"] = {"name": "sheet-tabs", "version": version}
    clone["mod.json"] = _json(metadata)
    if "inline.js" in clone:
        raise CaptainError("Herdr sheet-tabs now owns inline.js; Captain clone needs an update.")
    clone["inline.js"] = _read(ASSETS / "captain-crew/inline.js")
    clone["crew.svg"] = _read(ASSETS / "captain-tabs/crew.svg")
    result.update({f"mods/captain-tabs/{name}": data for name, data in clone.items()})
    clone = _tree(home / "mods/sheet-side")
    clone["agents.js"] = _patch_source(clone["agents.js"].decode(), "side").encode()
    for name, mod in (("huddle.js", "captain-side"), ("inline.js", "captain-crew")):
        if name in clone:
            raise CaptainError(f"Herdr sheet-side now owns {name}; Captain clone needs an update.")
        clone[name] = _read(ASSETS / mod / name)
    metadata = _object(json.loads(clone["mod.json"]), "Herdr sheet-side metadata")
    metadata["cloned_from"] = {"name": "sheet-side", "version": version}
    clone["mod.json"] = _json(metadata)
    result.update({f"mods/captain-side/{name}": data for name, data in clone.items()})
    for name in ("captain-crew", "captain-changes"):
        result.update({f"mods/{name}/{key}": data for key, data in _tree(ASSETS / name).items()})
    return result


@contextmanager
def _locked(home):
    home.mkdir(parents=True, exist_ok=True)
    lock = home / ".captain-panel.lock"
    fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        yield


def _safe_destination(home, relative):
    name = Path(relative)
    if not name.parts or "\x00" in relative or name.is_absolute() or ".." in name.parts:
        raise CaptainError("Invalid Captain panel manifest path.")
    path = home / name
    if any(parent.is_symlink() for parent in (path, *path.parents) if parent.is_relative_to(home)):
        raise CaptainError(f"Refusing symlink in Captain panel destination: {path}")
    return path


def _manifest_hashes(path):
    if not path.exists() and not path.is_symlink():
        return {}
    previous = _object(read_json(path, max_bytes=MAX_ASSET_BYTES), "Captain panel asset manifest")
    if type(previous.get("schema")) is not int or previous["schema"] != 1:
        raise CaptainError("Invalid Captain panel asset manifest schema.")
    if not isinstance(previous.get("herdr_version"), str):
        raise CaptainError("Invalid Captain panel asset manifest Herdr version.")
    hashes = _object(previous.get("hashes"), "Captain panel asset manifest hashes")
    if any(
        not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)
        for digest in hashes.values()
    ):
        raise CaptainError("Invalid Captain panel asset manifest hash.")
    return hashes


def _warn_unchanged(exc):
    print(f"captain: panel not updated: {exc} Current layout unchanged.", file=sys.stderr)


def _publish_asset(path, data):
    fd, temporary = tempfile.mkstemp(prefix=".captain-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _refresh_running_panel(home):
    endpoint = home / "herdr-app.sock"
    if not endpoint.is_socket():
        return
    status = herdr_app.request(endpoint, {"status": True})
    if status.get("layout") != "captain":
        return
    # Same-layout switching retains Copy roots, even after their source files change.
    try:
        herdr_app.request(endpoint, {"do": "layout.switch", "args": {"name": "main"}})
    finally:
        herdr_app.request(endpoint, {"do": "layout.switch", "args": {"name": "captain"}})
    if status.get("focused_pane"):
        herdr_app.request(endpoint, {"do": "pane.focus", "args": {"pane": status["focused_pane"]}})


def install(home, version):
    """Return False with a warning on conflicts; never activate a partial clone."""
    try:
        with _locked(home):
            desired = assets(home, version)
            manifest = home / MANIFEST
            hashes = _manifest_hashes(manifest)
            # Herdr regenerates these files; forget legacy ownership without touching them.
            hashes = {
                name: digest
                for name, digest in hashes.items()
                if not (name.startswith("mods/") and Path(name).name in EDITOR_FILES)
            }
            for relative in set(hashes) | set(desired):
                path = _safe_destination(home, relative)
                if path.exists() and _hash(_read(path)) != hashes.get(relative):
                    raise CaptainError(f"User-edited or unowned Captain asset preserved: {path}")
            entries = {
                name for name in desired if name.startswith("mods/") and name.endswith("/main.js")
            }
            for relative in sorted(desired, key=lambda name: (name in entries, name)):
                data = desired[relative]
                path = _safe_destination(home, relative)
                # Publish imports before entry points; explicit refresh below repairs missed events.
                if not path.exists() or _read(path) != data:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    _publish_asset(path, data)
            # Keep obsolete generated files: a later release may still reference them.
            hashes.update({name: _hash(data) for name, data in desired.items()})
            write_json(manifest, {"schema": 1, "herdr_version": version, "hashes": hashes})
        try:
            _refresh_running_panel(home)
        except CaptainError as exc:
            print(f"captain: panel assets updated, but live refresh failed: {exc}", file=sys.stderr)
            return False
        return True
    except (OSError, ValueError, KeyError, TypeError, RecursionError, CaptainError) as exc:
        _warn_unchanged(exc)
        return False


def session_binding(home, space, project, session, *, ended=False, generation=None):
    """One entry per space; ending an older captain cannot remove a newer binding."""
    with _locked(home):
        path = _safe_destination(home, "data/captain-crew/sessions.json")
        data = read_json(path, max_bytes=MAX_ASSET_BYTES) if path.exists() else {}
        _object(data, "Captain panel session registry")
        for entry in data.values():
            _object(entry, "Captain panel session registry entry")
        if ended:
            previous = data.get(space, {})
            if previous.get("session") != session or (
                generation is not None and previous.get("generation") != generation
            ):
                return
            data[space]["ended"] = True
        else:
            data[space] = {
                "project": str(Path(project).resolve()),
                "session": session,
                "argv": _argv(),
                "ended": False,
                "generation": generation or uuid4().hex,
            }
        path.parent.mkdir(parents=True, exist_ok=True)
        write_json(path, data)
        return data[space]


def end_panel(record, project):
    binding = record.get("app_panel")
    if not binding:
        return
    try:
        session_binding(
            Path(binding["home"]),
            binding["space"],
            project,
            binding["session"],
            ended=True,
            generation=binding["generation"],
        )
    except (OSError, ValueError, CaptainError) as exc:
        print(f"captain: could not mark app panel session ended: {exc}", file=sys.stderr)


def start_panel(pane, project, overrides):
    host, terminal = hosts.restore({"host": pane["host"]})
    home = app_home()
    if Path(host.app_socket).parent != home:
        raise CaptainError("App panel home does not match the saved app endpoint.")
    version = processes.capture(project, ["herdr-app", "--version"], timeout=10)
    if version.returncode or not version.stdout.strip():
        raise CaptainError("Cannot determine Herdr app version for personal panel clones.")
    if not install(home, version.stdout.strip()):
        return {}
    actual, _ = host.checked(terminal, live=True)
    session = overrides["CAPTAIN_SESSION"]
    try:
        binding = session_binding(home, actual.space, project, session)
    except CaptainError as exc:
        _warn_unchanged(exc)
        return {}
    record = {
        "app_panel": {
            "home": str(home),
            "space": actual.space,
            "session": session,
            "generation": binding["generation"],
        }
    }
    try:
        host.app("layout.switch", name="captain")
        host.app("layout.hide", id="crew-live")
        host.app("layout.show", id="crew-detail")
        host.app("layout.select", stack="panel-body", child="captain")
        host.app("layout.show", id="panel")
    except BaseException:
        end_panel(record, project)
        raise
    return record
