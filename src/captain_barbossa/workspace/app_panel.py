"""Maintain personal desktop panel clones without replacing user edits."""

import fcntl
import hashlib
import json
import os
import re
import sys
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from .. import __version__
from ..foundation import hosts, processes
from ..foundation.runtime import CaptainError
from ..foundation.store import write_json, write_text
from ..native.instructions import python_command

ASSETS = Path(__file__).with_name("herdr_app_mods")
CHANGELOG = Path(__file__).parent.parent / "CHANGELOG.md"
MANIFEST = "captain-panel.json"
RELEASE = "data/captain-crew/release.json"
EDITOR_FILES = frozenset({"gpui-kit.d.ts", "jsconfig.json"})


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
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 2 * 1024 * 1024:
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


def _nodes(node):
    yield node
    for child in node.get("children", []):
        yield from _nodes(child)


def _crew_frame(pane):
    style = {key: pane[key] for key in ("background", "border", "radius") if key in pane}
    radii = (pane.get("corners") or {}).get("radii", [])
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

    for patch in layout.get("options", {}).get("pane_gaps", {}).get("set", {}).values():
        panel_patch = patch.get("panel", {})
        if "padding" in panel_patch:
            for child in non_terminal:
                patch.setdefault(child["id"], {}).setdefault("padding", panel_patch["padding"])
            del panel_patch["padding"]
        main_patch = patch.get("main", {})
        pane_patch = main_patch.get("content", {}).get("pane", {})
        if pane_patch:
            patch["crew-frame"] = _crew_frame({**pane, **pane_patch})
            if "height" in (pane_patch.get("header") or {}):
                patch["crew-live-head"] = {"size": {"px": pane_patch["header"]["height"]}}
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


def assets(home, version):
    """Build and validate everything before touching a destination."""
    layout = json.loads(_read(home / "layouts/main.json"))
    nodes = list(_nodes(layout))
    bodies = [node for node in nodes if node.get("id") == "panel-body"]
    tabs = [node for node in nodes if node.get("content", {}).get("mod") == "sheet-tabs"]
    changes = [node for node in nodes if node.get("id") == "changes"]
    sidebars = [node for node in nodes if node.get("id") == "sidebar"]
    mains = [node for node in nodes if node.get("id") == "main"]
    panels = [node for node in nodes if node.get("id") == "panel"]
    if any(len(matches) != 1 for matches in (bodies, tabs, changes, sidebars, mains, panels)):
        raise CaptainError("Herdr main layout changed; Captain panel clone needs an update.")
    main_content = mains[0].get("content", {})
    header = (main_content.get("pane") or {}).get("header") or {}
    if (
        mains[0].get("type") != "block"
        or main_content.get("tab") != "active"
        or not isinstance(header.get("height"), (int, float))
    ):
        raise CaptainError("Herdr main pane frame changed; Captain panel clone needs an update.")
    agents = [node for node in _nodes(sidebars[0]) if node.get("id") == "agents"]
    if (
        len(agents) != 1
        or agents[0].get("type") != "block"
        or agents[0].get("content", {}).get("mod") != "sheet-side"
        or agents[0]["content"].get("props", {}).get("part") != "agents"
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
    source = clone["main.js"].decode()
    for old, new in json.loads(_read(ASSETS / "captain-tabs/patches.json")):
        if source.count(old) != 1:
            raise CaptainError("Herdr sheet-tabs changed; Captain panel patch no longer matches.")
        source = source.replace(old, new)
    source = source.replace("mods/sheet-tabs/", "mods/captain-tabs/").replace(
        'mod: "sheet-tabs"', 'mod: "captain-tabs"'
    )
    clone["main.js"] = source.encode()
    metadata = json.loads(clone["mod.json"])
    metadata["cloned_from"] = {"name": "sheet-tabs", "version": version}
    clone["mod.json"] = _json(metadata)
    clone["crew.svg"] = _read(ASSETS / "captain-tabs/crew.svg")
    result.update({f"mods/captain-tabs/{name}": data for name, data in clone.items()})
    clone = _tree(home / "mods/sheet-side")
    source = clone["agents.js"].decode()
    for old, new in json.loads(_read(ASSETS / "captain-side/patches.json")):
        if source.count(old) != 1:
            raise CaptainError("Herdr sheet-side changed; Captain panel patch no longer matches.")
        source = source.replace(old, new)
    clone["agents.js"] = source.encode()
    for name, mod in (("huddle.js", "captain-side"), ("inline.js", "captain-crew")):
        if name in clone:
            raise CaptainError(f"Herdr sheet-side now owns {name}; Captain clone needs an update.")
        clone[name] = _read(ASSETS / mod / name)
    metadata = json.loads(clone["mod.json"])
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
    path = home / relative
    if Path(relative).is_absolute() or ".." in Path(relative).parts:
        raise CaptainError("Invalid Captain panel manifest path.")
    if any(parent.is_symlink() for parent in (path, *path.parents) if parent.is_relative_to(home)):
        raise CaptainError(f"Refusing symlink in Captain panel destination: {path}")
    return path


def install(home, version):
    """Return False with a warning on conflicts; never activate a partial clone."""
    try:
        with _locked(home):
            desired = assets(home, version)
            manifest = home / MANIFEST
            previous = json.loads(_read(manifest)) if manifest.exists() else {}
            hashes = previous.get("hashes", {})
            if not isinstance(hashes, dict):
                raise CaptainError("Invalid Captain panel asset manifest.")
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
            for relative, data in desired.items():
                path = _safe_destination(home, relative)
                if not path.exists() or _read(path) != data:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    if relative == RELEASE:
                        write_text(path, data.decode())
                    else:
                        path.write_bytes(data)
            # Keep obsolete generated files: a later release may still reference them.
            hashes.update({name: _hash(data) for name, data in desired.items()})
            write_json(manifest, {"schema": 1, "herdr_version": version, "hashes": hashes})
        return True
    except (OSError, ValueError, KeyError, TypeError, CaptainError) as exc:
        print(f"captain: panel not updated: {exc} Current layout unchanged.", file=sys.stderr)
        return False


def session_binding(home, space, project, session, *, ended=False, generation=None):
    """One entry per space; ending an older captain cannot remove a newer binding."""
    with _locked(home):
        path = _safe_destination(home, "data/captain-crew/sessions.json")
        data = json.loads(_read(path)) if path.exists() else {}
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
    binding = session_binding(home, actual.space, project, session)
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
