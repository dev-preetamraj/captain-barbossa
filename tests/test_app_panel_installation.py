"""Personal desktop panel installation never writes to a real app home."""

import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from captain_barbossa.commands import launch
from captain_barbossa.workspace import app_panel, host_ui


class AppPanelInstallationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name).resolve()
        self.environment = mock.patch.dict(os.environ, {"HERDR_APP_HOME": str(self.home)})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.layout = self.home / "layouts/main.json"
        self.layout.parent.mkdir()
        body = {
            "id": "panel-body",
            "type": "stack",
            "children": [
                {"id": "files", "type": "block", "content": {"mod": "files"}},
                {"id": "changes", "type": "block", "content": {"mod": "changes"}},
            ],
        }
        sidebar = {
            "id": "sidebar",
            "type": "column",
            "children": [
                {"id": part, "type": "block", "content": {"mod": "sheet-side", "props": props}}
                for part, props in (
                    ("top", {"part": "top"}),
                    ("spaces", {"part": "spaces"}),
                    ("agents", {"part": "agents", "extra": True}),
                    ("foot", {"part": "foot"}),
                )
            ],
        }
        root = {
            "id": "root",
            "type": "row",
            "children": [
                sidebar,
                {"id": "tabs", "type": "block", "content": {"mod": "sheet-tabs"}},
                {
                    "id": "main",
                    "type": "block",
                    "background": "canvas",
                    "padding": [2, 3],
                    "content": {
                        "tab": "active",
                        "pane": {
                            "background": "surface",
                            "border": {"width": 2, "color": "accent"},
                            "header": {"height": 31},
                        },
                    },
                },
                {"id": "panel", "type": "column", "padding": [1, 0], "children": [body]},
            ],
        }
        self.layout.write_text(json.dumps(root))
        self.tabs = self.home / "mods/sheet-tabs"
        self.tabs.mkdir(parents=True)
        patches = json.loads((app_panel.ASSETS / "captain-tabs/patches.json").read_text())
        (self.tabs / "main.js").write_text("\n".join(old for old, _new in patches))
        (self.tabs / "mod.json").write_text('{"place":"none"}')
        (self.tabs / "sidebar.js").write_text("export const sidebar = true;")
        self.side = self.home / "mods/sheet-side"
        self.side.mkdir()
        patches = json.loads((app_panel.ASSETS / "captain-side/patches.json").read_text())
        (self.side / "agents.js").write_text("\n".join(old for old, _new in patches))
        (self.side / "mod.json").write_text('{"place":"none"}')
        (self.side / "main.js").write_text('import "./agents.js";')

    def install(self, version="1.0"):
        with contextlib.redirect_stderr(io.StringIO()) as output:
            result = app_panel.install(self.home, version)
        self.warning = output.getvalue()
        return result

    def test_install_clones_and_records_version_and_hashes(self):
        original = self.layout.read_bytes()
        self.assertTrue(self.install())
        self.assertEqual(self.layout.read_bytes(), original)
        layout = json.loads((self.home / "layouts/captain.json").read_text())
        nodes = {node["id"]: node for node in app_panel._nodes(layout)}
        self.assertEqual(nodes["captain"]["type"], "column")
        self.assertEqual(nodes["crew-detail"]["content"]["mod"], "captain-crew")
        self.assertTrue(nodes["crew-live"]["hidden"])
        self.assertEqual(nodes["crew-agent"]["content"], {"agent": "focused"})
        self.assertEqual(nodes["crew-live-head"]["content"]["props"], {"part": "terminal-head"})
        self.assertEqual(
            (self.home / "mods/captain-side/inline.js").read_bytes(),
            (self.home / "mods/captain-crew/inline.js").read_bytes(),
        )
        for asset in ("notes.json", "empty-tip.svg"):
            self.assertEqual(
                (self.home / "mods/captain-crew" / asset).read_bytes(),
                (app_panel.ASSETS / "captain-crew" / asset).read_bytes(),
            )
        self.assertEqual(nodes["changes"]["content"]["mod"], "captain-changes")
        self.assertEqual(nodes["tabs"]["content"]["mod"], "captain-tabs")
        self.assertEqual(nodes["files"]["content"], {"mod": "files"})
        self.assertEqual(
            nodes["agents"]["content"],
            {"mod": "captain-side", "props": {"part": "agents", "extra": True}},
        )
        for part in ("top", "spaces", "foot"):
            self.assertEqual(nodes[part]["content"], {"mod": "sheet-side", "props": {"part": part}})
        manifest = json.loads((self.home / app_panel.MANIFEST).read_text())
        self.assertEqual(manifest["herdr_version"], "1.0")
        self.assertIn("mods/captain-side/agents.js", manifest["hashes"])
        self.assertFalse((self.home / "mods/captain-threads").exists())
        self.assertEqual(
            (self.home / "mods/captain-side/main.js").read_bytes(),
            (self.side / "main.js").read_bytes(),
        )
        runtime = "data/captain-crew/captain.json"
        self.assertIn(runtime, manifest["hashes"])
        self.assertEqual(
            json.loads((self.home / runtime).read_text()),
            {"argv": [app_panel.python_command(), "-P", "-m", "captain_barbossa"]},
        )
        for name, digest in manifest["hashes"].items():
            self.assertEqual(app_panel._hash((self.home / name).read_bytes()), digest)
        self.assertIs(host_ui.for_host("herdr-app").panel, app_panel.start_panel)

    def test_inline_frame_tracks_native_pane_styles_without_panel_inset(self):
        source = json.loads(self.layout.read_text())
        source["terminal_padding"] = [6, 18]
        corners = {"radii": [9, 9, 9, 9], "outside": "chrome"}
        border = {"width": 3, "color": "border"}
        source["options"] = {
            "pane_gaps": {
                "set": {
                    "4": {
                        "main": {
                            "background": "chrome",
                            "content": {"pane": {"corners": corners, "border": border}},
                        },
                        "panel": {"padding": 0},
                    }
                }
            }
        }
        self.layout.write_text(json.dumps(source))
        self.assertTrue(self.install(), self.warning)
        clone = json.loads((self.home / "layouts/captain.json").read_text())
        nodes = {node["id"]: node for node in app_panel._nodes(clone)}
        self.assertEqual(clone["terminal_padding"], [6, 18])
        self.assertEqual(nodes["crew-live"]["background"], "canvas")
        self.assertEqual(nodes["crew-live"]["padding"], [2, 3])
        self.assertEqual(nodes["crew-frame"]["border"], {"width": 2, "color": "accent"})
        self.assertEqual(nodes["crew-live-head"]["size"], {"px": 31})
        self.assertNotIn("padding", nodes["panel"])
        patch = clone["options"]["pane_gaps"]["set"]["4"]
        self.assertEqual(
            patch["crew-frame"], {"background": "surface", "border": border, "radius": 9}
        )
        self.assertEqual(patch["crew-live"], {"background": "chrome"})
        self.assertNotIn("padding", patch["panel"])
        for panel in ("files", "changes", "crew-detail"):
            self.assertEqual(nodes[panel]["padding"], [1, 0])
            self.assertEqual(patch[panel]["padding"], 0)

    def test_repeated_install_is_idempotent(self):
        self.assertTrue(self.install())
        path = self.home / "layouts/captain.json"
        before = path.stat().st_mtime_ns
        self.assertTrue(self.install())
        self.assertEqual(path.stat().st_mtime_ns, before)

    def test_install_reinstantiates_retained_live_layout_even_without_file_events(self):
        state = {"layout": "captain", "copy": b"old code"}
        calls = []

        def request(endpoint, payload):
            self.assertEqual(endpoint, self.home / "herdr-app.sock")
            self.assertTrue((self.home / app_panel.MANIFEST).is_file())
            calls.append(payload)
            if payload == {"status": True}:
                return {"layout": state["layout"], "focused_pane": "p1"}
            if payload["do"] == "layout.switch":
                name = payload["args"]["name"]
                # Herdr keeps roots on same-layout switches; disk writes alone do nothing.
                if name != state["layout"]:
                    state["copy"] = (
                        None
                        if name == "main"
                        else (self.home / "mods/captain-crew/overview.js").read_bytes()
                    )
                state["layout"] = name
            return {}

        with (
            mock.patch.object(Path, "is_socket", return_value=True),
            mock.patch.object(app_panel.herdr_app, "request", side_effect=request),
        ):
            for _ in range(2):
                state["copy"] = b"stale instance"
                self.assertTrue(self.install(), self.warning)
                self.assertEqual(state["layout"], "captain")
                self.assertEqual(
                    state["copy"], (app_panel.ASSETS / "captain-crew/overview.js").read_bytes()
                )
                self.assertEqual(
                    calls[-3:],
                    [
                        {"do": "layout.switch", "args": {"name": "main"}},
                        {"do": "layout.switch", "args": {"name": "captain"}},
                        {"do": "pane.focus", "args": {"pane": "p1"}},
                    ],
                )
            calls.clear()
            state["layout"] = "main"
            self.assertTrue(self.install(), self.warning)
            self.assertEqual(calls, [{"status": True}])
            calls.clear()
            (self.home / "mods/captain-crew/main.js").write_text("personal edit")
            self.assertFalse(self.install())
            self.assertEqual(calls, [])

    def test_installs_publish_complete_assets_before_entry_points(self):
        self.assertTrue(self.install())
        desired = app_panel.assets(self.home, "1.0")
        entries = {
            name for name in desired if name.startswith("mods/") and name.endswith("/main.js")
        }
        replace = os.replace

        def stamp(mod):
            # Herdr files::mod_stamp: file size/mtime, not directory mtime or contents.
            return {
                name: ((self.home / name).stat().st_size, (self.home / name).stat().st_mtime_ns)
                for name in desired
                if name.startswith(f"mods/{mod}/")
            }

        for changed in (False, True):
            with self.subTest(changed=changed):
                stamps = {Path(name).parts[1]: stamp(Path(name).parts[1]) for name in entries}
                if changed:
                    desired["mods/captain-crew/overview.js"] += b"\n// changed dependency\n"
                    desired["mods/captain-tabs/sidebar.js"] += b"\n// changed dependency\n"
                    for mod in ("captain-crew", "captain-tabs"):
                        desired[f"mods/{mod}/main.js"] += b"\n// changed entry\n"
                published, reloaded = [], set()

                def publish(source, destination):
                    name = Path(destination).relative_to(self.home).as_posix()
                    if name in desired:
                        self.assertTrue(Path(source).name.startswith(".captain-"))
                        self.assertEqual(Path(source).read_bytes(), desired[name])
                    replace(source, destination)
                    published.append(name)
                    parts = Path(name).parts
                    # files::changes + mod_of: only attributed, non-hidden mod paths reload.
                    if len(parts) < 3 or parts[0] != "mods" or parts[-1].startswith("."):
                        return
                    mod = parts[1]
                    current = stamp(mod)
                    if stamps[mod] != current:
                        reloaded.add(mod)
                        stamps[mod] = current
                    if name in entries:
                        for asset, data in desired.items():
                            if asset not in entries:
                                self.assertEqual((self.home / asset).read_bytes(), data)

                with (
                    mock.patch.object(app_panel, "assets", return_value=desired),
                    mock.patch.object(app_panel.os, "replace", side_effect=publish),
                ):
                    self.assertTrue(self.install(), self.warning)
                expected = {"captain-crew", "captain-tabs"} if changed else set()
                self.assertEqual(reloaded, expected)
                self.assertEqual(
                    set(published) & entries, {f"mods/{mod}/main.js" for mod in expected}
                )
                self.assertFalse(list((self.home / "mods").rglob(".captain-*")))

    def test_version_change_refreshes_untouched_clone(self):
        self.assertTrue(self.install())
        (self.tabs / "sidebar.js").write_text("export const sidebar = false;")
        self.assertTrue(self.install("2.0"))
        self.assertEqual(
            (self.home / "mods/captain-tabs/sidebar.js").read_text(),
            "export const sidebar = false;",
        )
        self.assertEqual(
            json.loads((self.home / "layouts/captain.json").read_text())["cloned_from"]["version"],
            "2.0",
        )

    def test_herdr_generated_editor_files_are_never_owned_by_installer(self):
        for name in ("gpui-kit.d.ts", "jsconfig.json"):
            (self.side / name).write_text("upstream editor support")
        self.assertTrue(self.install())
        manifest_path = self.home / app_panel.MANIFEST
        manifest = json.loads(manifest_path.read_text())
        legacy = "mods/captain-changes/gpui-kit.d.ts"
        unowned = "mods/captain-side/jsconfig.json"
        for mod in ("captain-changes", "captain-crew", "captain-side", "captain-tabs"):
            for name in ("gpui-kit.d.ts", "jsconfig.json"):
                relative = f"mods/{mod}/{name}"
                self.assertNotIn(relative, manifest["hashes"])
                self.assertFalse((self.home / relative).exists())
        manifest["hashes"][legacy] = app_panel._hash(b"old installer content")
        manifest_path.write_text(json.dumps(manifest))
        for relative in (legacy, unowned):
            (self.home / relative).write_text("regenerated by Herdr")
        self.assertTrue(self.install("2.0"), self.warning)
        manifest = json.loads(manifest_path.read_text())
        self.assertEqual(manifest["herdr_version"], "2.0")
        for relative in (legacy, unowned):
            self.assertNotIn(relative, manifest["hashes"])
            self.assertEqual((self.home / relative).read_text(), "regenerated by Herdr")

    def test_user_edit_blocks_entire_update(self):
        self.assertTrue(self.install())
        path = self.home / "mods/captain-tabs/sidebar.js"
        path.write_text("user edit")
        before = (self.home / app_panel.MANIFEST).read_bytes()
        self.assertFalse(self.install("2.0"))
        self.assertEqual(path.read_text(), "user edit")
        self.assertEqual((self.home / app_panel.MANIFEST).read_bytes(), before)
        self.assertIn("preserved", self.warning)

    def test_unowned_destination_is_not_adopted(self):
        path = self.home / "layouts/captain.json"
        path.write_text("personal layout")
        self.assertFalse(self.install())
        self.assertEqual(path.read_text(), "personal layout")
        self.assertFalse((self.home / "mods/captain-tabs").exists())

    def test_changed_upstream_anchor_leaves_no_clone(self):
        (self.tabs / "main.js").write_text("changed upstream")
        self.assertFalse(self.install())
        self.assertIn("no longer matches", self.warning)
        self.assertFalse((self.home / "layouts/captain.json").exists())

    def test_changed_side_anchor_leaves_no_clone(self):
        (self.side / "agents.js").write_text("changed upstream")
        self.assertFalse(self.install())
        self.assertIn("sheet-side changed", self.warning)
        self.assertFalse((self.home / "layouts/captain.json").exists())

    def test_duplicate_upstream_anchors_leave_no_clone(self):
        for mod, path in (("tabs", self.tabs / "main.js"), ("side", self.side / "agents.js")):
            with self.subTest(mod=mod):
                source = path.read_text()
                path.write_text(source + "\n" + source)
                installed = self.install()
                path.write_text(source)
                self.assertFalse(installed)
                self.assertIn(f"Herdr sheet-{mod} changed", self.warning)
                self.assertIn("no longer matches", self.warning)
                self.assertFalse((self.home / "layouts/captain.json").exists())
                self.assertFalse((self.home / app_panel.MANIFEST).exists())

    def test_changed_agents_slot_leaves_no_clone(self):
        layout = json.loads(self.layout.read_text())
        agents = next(node for node in app_panel._nodes(layout) if node["id"] == "agents")
        agents["content"]["mod"] = "other-agents"
        self.layout.write_text(json.dumps(layout))
        self.assertFalse(self.install())
        self.assertIn("Agents slot changed", self.warning)
        self.assertFalse((self.home / "layouts/captain.json").exists())
        self.assertFalse((self.home / "data/captain-crew/captain.json").exists())

    def test_install_does_not_own_or_replace_space_registry(self):
        app_panel.session_binding(self.home, "space", self.home, "session")
        path = self.home / "data/captain-crew/sessions.json"
        before = path.read_bytes()
        self.assertTrue(self.install())
        self.assertEqual(path.read_bytes(), before)
        hashes = json.loads((self.home / app_panel.MANIFEST).read_text())["hashes"]
        self.assertNotIn("data/captain-crew/sessions.json", hashes)

    def test_symlink_destination_is_refused(self):
        (self.home / "mods/captain-tabs").symlink_to(self.tabs, target_is_directory=True)
        self.assertFalse(self.install())
        self.assertIn("symlink", self.warning)

    def test_binding_ends_only_the_matching_session(self):
        app_panel.session_binding(self.home, "space", self.home, "first")
        app_panel.session_binding(self.home, "space", self.home, "second")
        app_panel.session_binding(self.home, "space", self.home, "first", ended=True)
        path = self.home / "data/captain-crew/sessions.json"
        self.assertFalse(json.loads(path.read_text())["space"]["ended"])
        app_panel.session_binding(self.home, "space", self.home, "second", ended=True)
        binding = json.loads(path.read_text())["space"]
        self.assertTrue(binding["ended"])
        self.assertEqual(binding["argv"][1:], ["-P", "-m", "captain_barbossa"])

    def test_failed_install_does_not_switch_running_app(self):
        host = mock.Mock(app_socket=str(self.home / "herdr-app.sock"))
        with (
            mock.patch.object(app_panel.hosts, "restore", return_value=(host, object())),
            mock.patch.object(
                app_panel.processes,
                "capture",
                return_value=mock.Mock(returncode=0, stdout="Herdr 1.0"),
            ),
            mock.patch.object(app_panel, "install", return_value=False),
        ):
            self.assertEqual(app_panel.start_panel({"host": {}}, self.home, {}), {})
        host.app.assert_not_called()

    def test_wrong_shaped_json_skips_panel_start_without_changing_the_clone(self):
        self.assertTrue(self.install())
        manifest_path = self.home / app_panel.MANIFEST
        manifest = json.loads(manifest_path.read_text())
        clone = {self.home / name: (self.home / name).read_bytes() for name in manifest["hashes"]}
        layout = json.loads(self.layout.read_text())
        cases = (
            (manifest_path, None),
            (manifest_path, []),
            (manifest_path, {**manifest, "hashes": []}),
            (manifest_path, {**manifest, "hashes": {"unused.json": {}}}),
            (self.layout, []),
            (self.layout, {**layout, "children": {}}),
            (self.layout, {**layout, "children": [None]}),
            (self.layout, {**layout, "content": []}),
            (self.layout, {**layout, "options": {"pane_gaps": {"set": {"4": {"main": []}}}}}),
            (self.side / "mod.json", []),
        )
        host = mock.Mock(app_socket=str(self.home / "herdr-app.sock"))
        self.enterContext(
            mock.patch.object(app_panel.hosts, "restore", return_value=(host, object()))
        )
        self.enterContext(
            mock.patch.object(
                app_panel.processes, "capture", return_value=mock.Mock(returncode=0, stdout="2.0")
            )
        )
        for path, payload in cases:
            with self.subTest(path=path.name, payload=payload):
                original = path.read_bytes()
                malformed = json.dumps(payload).encode()
                path.write_bytes(malformed)
                expected_manifest = manifest_path.read_bytes()
                try:
                    with contextlib.redirect_stderr(io.StringIO()) as output:
                        self.assertEqual(app_panel.start_panel({"host": {}}, self.home, {}), {})
                    self.assertIn("panel not updated", output.getvalue())
                    self.assertIn("Current layout unchanged", output.getvalue())
                    self.assertEqual(path.read_bytes(), malformed)
                    self.assertEqual(manifest_path.read_bytes(), expected_manifest)
                    for destination, expected in clone.items():
                        self.assertEqual(destination.read_bytes(), expected, str(destination))
                finally:
                    path.write_bytes(original)
        host.checked.assert_not_called()
        host.app.assert_not_called()

    def test_success_uses_saved_app_and_selects_crew(self):
        host = mock.Mock(app_socket=str(self.home / "herdr-app.sock"))
        host.checked.return_value = (mock.Mock(space="space"), {})
        with (
            mock.patch.object(app_panel.hosts, "restore", return_value=(host, object())),
            mock.patch.object(
                app_panel.processes,
                "capture",
                return_value=mock.Mock(returncode=0, stdout="Herdr 1.0"),
            ),
        ):
            record = app_panel.start_panel({"host": {}}, self.home, {"CAPTAIN_SESSION": "session"})
        self.assertEqual(
            host.app.call_args_list,
            [
                mock.call("layout.switch", name="captain"),
                mock.call("layout.hide", id="crew-live"),
                mock.call("layout.show", id="crew-detail"),
                mock.call("layout.select", stack="panel-body", child="captain"),
                mock.call("layout.show", id="panel"),
            ],
        )
        self.assertTrue(record)
        self.assertNotIn("panel_terminal_id", record)
        app_panel.end_panel(record, self.home)
        path = self.home / "data/captain-crew/sessions.json"
        self.assertTrue(json.loads(path.read_text())["space"]["ended"])

    def test_old_generation_cannot_end_resumed_session(self):
        first = app_panel.session_binding(self.home, "space", self.home, "session")
        app_panel.session_binding(self.home, "space", self.home, "session")
        app_panel.session_binding(
            self.home,
            "space",
            self.home,
            "session",
            ended=True,
            generation=first["generation"],
        )
        path = self.home / "data/captain-crew/sessions.json"
        self.assertFalse(json.loads(path.read_text())["space"]["ended"])

    def test_exit_marks_binding_ended_even_when_crew_cleanup_fails(self):
        binding = app_panel.session_binding(self.home, "space", self.home, "session")
        record = {
            "app_panel": {
                "home": str(self.home),
                "space": "space",
                "session": "session",
                "generation": binding["generation"],
            }
        }
        with (
            mock.patch.object(launch, "read_session", return_value=mock.Mock()),
            mock.patch.object(launch, "crew_meta", return_value=contextlib.nullcontext({})),
            mock.patch.object(launch, "_close_crew_panes", side_effect=RuntimeError("cleanup")),
            mock.patch.object(launch, "_finish_panel"),
            mock.patch.object(launch.crew_server, "launch_record", return_value=record),
        ):
            with self.assertRaisesRegex(RuntimeError, "cleanup"):
                launch.close_session_panes("session", self.home)
        path = self.home / "data/captain-crew/sessions.json"
        self.assertTrue(json.loads(path.read_text())["space"]["ended"])

    def test_huddle_is_installed_and_upstream_name_collision_is_preserved(self):
        self.assertTrue(self.install())
        path = self.home / "mods/captain-side/huddle.js"
        self.assertEqual(
            path.read_bytes(), (app_panel.ASSETS / "captain-side/huddle.js").read_bytes()
        )
        (self.side / "huddle.js").write_text("upstream file")
        self.assertFalse(self.install())
        self.assertIn("now owns huddle.js", self.warning)

    @unittest.skipUnless(os.environ.get("HERDR_APP_TEST_SOURCE"), "optional native mod check")
    def test_native_checks_in_temporary_app_home(self):
        source = Path(os.environ["HERDR_APP_TEST_SOURCE"])
        shutil.copyfile(source / "layouts/main.json", self.layout)
        shutil.copytree(source / "mods/sheet-tabs", self.tabs, dirs_exist_ok=True)
        shutil.copytree(source / "mods/sheet-side", self.side, dirs_exist_ok=True)
        version = app_panel.processes.capture(self.home, ["herdr-app", "--version"], timeout=10)
        self.assertEqual(version.returncode, 0, version.stderr)
        self.assertTrue(self.install(version.stdout.strip()), self.warning)
        for mod in ("captain-tabs", "captain-side", "captain-crew", "captain-changes"):
            result = app_panel.processes.capture(
                self.home, ["herdr-app", "check", str(self.home / "mods" / mod)], timeout=30
            )
            self.assertEqual(result.returncode, 0, result.stderr)
        fixture = self.home / "mods/huddle-check"
        fixture.mkdir()
        (fixture / "mod.json").write_text('{"place":"none"}')
        shutil.copyfile(app_panel.ASSETS / "captain-side/huddle.js", fixture / "huddle.js")
        shutil.copyfile(app_panel.ASSETS / "captain-crew/inline.js", fixture / "inline.js")
        (fixture / "main.js").write_text(
            """
import { View } from 'gpui-kit';
import { spaces } from 'herdr';
import { Huddle } from './huddle.js';
export default class Fixture extends View {
  init(_props, cx) { this.huddle = new Huddle(cx); }
  render() {
    const active = spaces().find(s => s.active)?.id;
    const a = {address: 'captain', space: active ?? 'space', space_name: 'acme-web',
      status: 'idle', program: {name: 'pi'}, labels: {'captain.session': 's', 'captain.project': '/project'}};
    const row = {name: 'Elizabeth', incarnation_id: 'i', terminal_id: 'crew',
      state: 'asked', text: 'Retry policy for failed webhooks?', age_s: 120, model: 'opus'};
    this.huddle.contexts.set(a.space, {binding: {session: 's', project: '/project'}, snapshot: {
      captain_terminal_id: 'captain', title: 'Checkout v2 rollout', branch: 'feat/checkout-v2',
      crew: [row], background: [{...row, name: 'Gibbs', terminal_id: null,
        execution: 'background', state: 'done'}],
      cost_usd: 8.69, tokens: 1400000,
    }});
    const session = this.huddle.session(a, [{address: 'crew', state: 'live',
      labels: {...a.labels, 'captain.parent': 'captain', 'captain.crew': 'Elizabeth',
        'captain.space': a.space, 'captain.incarnation': 'i'}}]);
    return this.huddle.card({}, session, {}, 2520000);
  }
}
"""
        )
        result = app_panel.processes.capture(
            self.home, ["herdr-app", "check", str(fixture)], timeout=30
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        head = self.home / "mods/crew-head-check"
        head.mkdir()
        (head / "mod.json").write_text('{"place":"none"}')
        shutil.copyfile(app_panel.ASSETS / "captain-crew/inline.js", head / "inline.js")
        shutil.copyfile(app_panel.ASSETS / "captain-crew/main.js", head / "crew.js")
        shutil.copyfile(app_panel.ASSETS / "captain-crew/overview.js", head / "overview.js")
        (head / "main.js").write_text(
            r"""
import { InputState, v_flex } from 'gpui-base';
import { theme } from 'herdr';
import Crew from './crew.js';
import { CrewOverview } from './overview.js';
export default class Fixture extends Crew {
  init() {
    this.terminalHead = true;
    this.search = InputState.new({placeholder: 'Find in report'});
    this.match = {start: 2, end: 8};
  }
  render(cx) {
    const text = '# Result\n\n- **Bold** and `code`\n\n```sh\necho ok\n```\n\n[Docs](https://example.org)';
    const overview = new CrewOverview(() => false, () => false);
    overview.context = {space: 'space', snapshot: {captain_terminal_id: 'captain', title: 'Rollout',
      crew: [{name: 'Jack', state: 'working', incarnation_id: 'i1', terminal_id: 'jack', text: 'Fix it'}],
      background: [{name: 'Will', state: 'done', execution: 'background', incarnation_id: 'w'}]}};
    overview.release = {version: '0.63.0', notes: text};
    return v_flex().size_full().child(super.render(cx)).child(this.report({extra: {text}}, theme()))
      .child(overview.render(theme(), {id: 'space', name: 'Deck', color: 'ansi6'}));
  }
}
"""
        )
        result = app_panel.processes.capture(
            self.home, ["herdr-app", "check", str(head)], timeout=30
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        empty = self.home / "mods/empty-check"
        empty.mkdir()
        (empty / "mod.json").write_text('{"place":"none"}')
        for asset in ("inline.js", "overview.js"):
            shutil.copyfile(app_panel.ASSETS / "captain-crew" / asset, empty / asset)
        notes = json.loads((self.home / "mods/captain-crew/notes.json").read_text())
        (empty / "main.js").write_text(
            """
import { View } from 'gpui-kit';
import { theme } from 'herdr';
import { CrewOverview } from './overview.js';
export default class EmptyFixture extends View {
  init() {
    this.overview = new CrewOverview(() => false, () => false);
    this.overview.context = {space: 'space', snapshot: {title: 'Empty Captain', crew: [], background: []}};
    this.overview.release = {version: '0.63.0', notes: 'Release notes stay pinned.'};
    this.overview.notes = """
            + json.dumps(notes)
            + """;
  }
  render() { return this.overview.render(theme(), {id: 'space', name: 'Deck', color: 'ansi6'}); }
}
"""
        )
        result = app_panel.processes.capture(
            self.home, ["herdr-app", "check", str(empty)], timeout=30
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        patched = (self.home / "mods/captain-side/agents.js").read_text()
        grouping = patched.split("    const listed = ", 1)[1].split("\n    const status = ", 1)[0]
        script = (
            """
const assert = require('node:assert/strict');
const terminal = (address, captain, extra = {}) => ({
  address, state: 'live', status: 'idle', labels: {'captain.parent': captain}, ...extra,
});
const all = [terminal('c1'), terminal('c2'), terminal('jack', 'c1'),
  terminal('anne', 'c2'), terminal('plain'), terminal('orphan', 'absent'),
  terminal('ended', 'c1', {state: 'finished'}), terminal('self', 'self'),
  terminal('remote/jack', 'c1'), terminal('helper', null, {parent: 'jack'}),
  terminal('native', 'c2', {parent: 'c1'})];
const list = all.filter(k => k.state === 'live');
"""
            + "const listed = "
            + grouping
            + """
assert.deepEqual(helpers.get('c1').map(k => k.terminal.address), ['jack', 'helper', 'native']);
assert.deepEqual(helpers.get('c2').map(k => k.terminal.address), ['anne']);
assert.deepEqual(helpers.get('c1')[1].lines, ['│', '└']);
assert.deepEqual(list.filter(k => !nested.has(k.address)).map(k => k.address),
  ['c1', 'c2', 'plain', 'orphan', 'self', 'remote/jack']);
"""
        )
        result = app_panel.processes.capture(self.home, ["node", "-e", script], timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
