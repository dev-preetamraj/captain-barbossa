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

    @unittest.skipUnless(shutil.which("node"), "node is required for mod behavior tests")
    def test_crew_tab_tracks_active_space_roster_and_inline_name(self):
        patches = json.loads((app_panel.ASSETS / "captain-tabs/patches.json").read_text())
        script = (
            """
const assert = require('node:assert/strict');
let active = 'empty', roster = {occupied: true}, inline = null, selected = null;
const spaces = () => [{id: active, active: true, machine: null}];
const shared = key => ({'captain.roster': roster, 'captain.inline': inline, 'captain.selected': selected,
  'workspace.panels': ['files', 'changes', 'captain']})[key];
const layout = () => ({}), findNode = () => ({active: 'captain'});
const actions = [], run = (...args) => actions.push(args);
function state() {
"""
            + patches[0][1]
            + """
  return {hasCrew, crewLabel, enabled};
}
assert.deepEqual(state(), {hasCrew: false, crewLabel: 'Crew', enabled: ['files', 'changes']});
assert.deepEqual(actions, []);
active = 'occupied';
assert.equal(state().hasCrew, true);
inline = {space: active, name: 'Elizabeth'};
assert.equal(state().crewLabel, 'Elizabeth');
inline = null;
selected = {space: active, crew: 'Gibbs', view: 'report'};
assert.equal(state().crewLabel, 'Gibbs');
active = 'empty';
assert.equal(state().crewLabel, 'Crew');
active = 'occupied'; roster.occupied = false; selected = null;
assert.equal(state().hasCrew, false);
assert.deepEqual(actions, []); // Losing the last crew must not select Files.
active = undefined; inline = null;
assert.equal(state().hasCrew, false);
"""
        )
        result = app_panel.processes.capture(self.home, ["node", "-e", script], timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(shutil.which("node"), "node is required for mod behavior tests")
    def test_huddle_render_polling_and_verified_navigation(self):
        source = (app_panel.ASSETS / "captain-crew/inline.js").read_text()
        source += (app_panel.ASSETS / "captain-side/huddle.js").read_text()
        source = "\n".join(line for line in source.splitlines() if not line.startswith("import "))
        source = source.replace("export ", "")
        script = (
            """
const assert = require('node:assert/strict');
const rendered = [], backgrounds = [], clicks = new Map(), tooltips = new Map();
const element = () => {
  let proxy, id;
  proxy = new Proxy({}, {get: (_target, method) => (...args) => {
    if (method === 'id') id = args[0];
    if (method === 'on_click') clicks.set(id, args[0]);
    if (method === 'tooltip') tooltips.set(id, args[0]);
    if (method === 'bg') backgrounds.push(args[0]);
    if (method === 'when') { if (args[0]) args[1](proxy); }
    if (method === 'child' && typeof args[0] === 'string') rendered.push(args[0]);
    return proxy;
  }});
  return proxy;
};
const div = element, image = element, svg = element, h_flex = element, v_flex = element;
let showing = true, selected = null, fail = false, race = null, calls = 0;
const checking = () => false, window = () => ({visible: showing});
const live = {id: 'crew-live', hidden: false}, detail = {id: 'crew-detail', hidden: true};
const body = {id: 'panel-body', active: 'captain', children: [{id: 'captain', children: [live, detail]}]};
const panel = {id: 'panel', hidden: false, children: [body]};
const layout = () => ({id: 'root', children: [{id: 'sidebar', children: [{id: 'agents'}]}, panel]});
const liveVisible = () => !panel.hidden && body.active === 'captain' && !live.hidden;
let activeSpace = 'space';
const spaces = () => ['space', 'other'].map(id => ({id, machine: null, color: 'ansi4', active: id === activeSpace}));
const appHome = () => '/temp/app';
let inline = null, roster = null, navigation = null;
const shared = key => key === 'captain.inline' ? inline : key === 'captain.roster' ? roster
  : key === 'captain.navigation' ? navigation : selected;
const setShared = (key, value) => {
  if (key === 'captain.inline') inline = value;
  else if (key === 'captain.roster') roster = value;
  else if (key === 'captain.navigation') navigation = value;
  else selected = value;
};
let binding = {session: 'session', project: '/project', generation: 'g1', ended: false,
  argv: ['/python', '-P', '-m', 'captain_barbossa']};
const readTextFile = async path => JSON.stringify(path.endsWith('/captain.json')
  ? {argv: ['/python', '-P', '-m', 'captain_barbossa']} : {space: binding});
const program = {name: 'pi', icon: 'pi.svg', tint: true};
const a = {address: 'captain', space: 'space', space_name: 'project', program, status: 'working'};
const row = {name: 'Jack', incarnation_id: 'i1', terminal_id: 'jack', execution: 'native',
  state: 'asked', text: 'Retry policy?', age_s: 120, model: 'astra'};
const background = {...row, name: 'Gibbs', incarnation_id: 'i2', terminal_id: null,
  execution: 'background', state: 'done'};
const all = [{address: 'captain', pid: 1, created_ms: 1, state: 'live',
    labels: {'captain.model': 'captain-model', 'herdr.space': 'space'}},
  {address: 'jack', pid: 2, created_ms: 2, state: 'live', program,
    labels: {'captain.parent': 'captain', 'captain.crew': 'Jack', 'herdr.space': 'space'}}];
const terminals = () => all;
const agents = () => [{address: 'jack', status: 'working'}];
let paneless = false, focusAgent = false, gainedPane = false, shown = 'captain';
const focused = () => ({space: 'space', agent: shown});
const panes = () => gainedPane ? [{terminal: 'jack'}] : [];
const snapshot = {captain_terminal_id: 'captain', title: 'Rollout', branch: 'feat/test',
  crew: [row], background: [background], cost_usd: 8.69, cost_unknown: true,
  tokens: 1400000, tokens_unknown: false};
const target = {host: 'herdr-app', space: 'space', pane: 'pane', tab: 'tab',
  terminal_id: 'captain', incarnation: {pid: 1, created_ms: 1}, app_socket: '/temp/app/herdr-app.sock'};
const exec = async (_program, argv, options) => {
  assert.equal(_program, '/python');
  assert.equal(options.cwd, '/project');
  assert.equal(argv[argv.indexOf('--session') + 1], 'session');
  calls++;
  if (fail) throw Error('offline');
  const kind = argv[argv.indexOf('panel-data') + 1];
  const data = kind === 'snapshot' ? snapshot : kind === 'captain' ? {terminal: target}
    : {name: row.name, incarnation_id: row.incarnation_id, terminal: {...target, terminal_id: 'jack',
      placement: paneless ? 'paneless' : 'pane', ...(paneless ? {pane: null, tab: null} : {}),
      incarnation: {pid: 2, created_ms: 2}}};
  if (race) { const action = race; race = null; action(); }
  return {code: 0, stdout: JSON.stringify({schema_version: 1, kind, session_id: 'session',
    project_path: '/project', ok: true, data})};
};
const queued = [];
let deferCommands = false;
const navigated = [], run = (command, args) => {
  navigated.push([command, args]);
  if (deferCommands) { queued.push([command, args]); return; }
  if (command === 'agent.focus' && focusAgent) shown = args.terminal;
  for (const node of [live, detail, panel]) {
    if (args.id === node.id) node.hidden = command === 'layout.hide';
  }
  if (command === 'layout.select' && args.stack === body.id) body.active = args.child;
  if (!liveVisible()) shown = 'captain'; // Herdr skips hidden and inactive ancestors too.
};
const assertNoCaptainFallback = () => assert.ok(!liveVisible() || shown === 'jack');
const pending = [], cx = {timer: {every() {}}, notify() {}, 
  stop_propagation() {}, sleep() { assertNoCaptainFallback(); },
  spawn(fn) {pending.push(fn(cx));}};
const settle = async () => { await Promise.all(pending.splice(0)); };
"""
            + source
            + """
(async () => {
  const h = new Huddle(cx);
  showing = false; h.refresh(cx);
  assert.deepEqual(navigated.splice(0), [['layout.hide', {id: 'crew-live'}], ['layout.show', {id: 'crew-detail'}]]);
  showing = true;
  h.card({ansi4: '#123456'}, a, all, {}, 60000);
  assert.ok(backgrounds.includes('#123456') && !backgrounds.includes('ansi4'));
  assert.ok(rendered.includes('Jack'));
  assert.ok(rendered.includes('Working'));
  assert.ok(rendered.includes('1 crew'));
  assert.ok(!rendered.some(s => s.includes('?') || s.includes('Loading')));
  clicks.get('captain-huddle-captain')(null, cx);
  assert.deepEqual(navigated.pop(), ['pane.focus', {terminal: 'captain'}]);
  clicks.get('captain-title-captain')(null, cx);
  assert.deepEqual(navigated.pop(), ['pane.focus', {terminal: 'captain'}]);
  clicks.get('huddle-crew-captain-["Jack",null]')(null, cx);
  assert.deepEqual(navigated.pop(), ['pane.focus', {terminal: 'jack'}]);
  const oldTerminal = all[1]; all[1] = {...oldTerminal, pid: 99};
  clicks.get('huddle-crew-captain-["Jack",null]')(null, cx);
  assert.equal(navigated.length, 0); all[1] = oldTerminal;
  all[1].state = 'finished'; all[1].reason = 'killed'; all[1].exit_code = 1;
  all[1].labels['captain.crew'] = 'jack';
  const finished = members(snapshot, a, all)[0];
  assert.equal(finished.name, 'Jack'); // terminal label is the crew id, not display case
  assert.equal(finished.state, 'failed');
  assert.equal(members(null, a, all).length, 1);
  all[1].state = 'live';
  rendered.length = 0;
  showing = false; h.refresh(cx); await settle(); assert.equal(calls, 0);
  showing = true; h.refresh(cx); await settle(); assert.equal(calls, 1);
  const c = h.contexts.get('space');
  assert.deepEqual(members(snapshot, a, all).map(r => r.name), ['Jack', 'Gibbs']);
  assert.deepEqual(members(snapshot, a, []).map(r => r.name), ['Gibbs']);
  assert.equal(h.card({}, {...a, address: 'unrelated'}, all, {}, 1000), null);
  h.card({}, a, all, {}, 60000);
  for (const value of ['Rollout', 'captain-model · feat/test',
    '2 crew', '1 needs you', 'Jack', '!', 'Needs you · 2m', 'Gibbs', 'B', 'Report · 2m']) {
    assert.ok(rendered.includes(value), value);
  }
  for (const value of ['Jack · pi · astra', 'Retry policy?', 'Answer', 'Focus',
    'captain-model', 'feat/test', 'pi · captain-model', '≥$8.69 · 1.4M tokens', 'Background']) {
    assert.ok(!rendered.includes(value), value);
  }
  assert.ok(tooltips.get('huddle-crew-captain-["Gibbs","i2"]').includes('Background (open report)'));
  clicks.get('captain-fold-captain')(null, cx);
  rendered.length = 0; h.card({}, a, all, {}, 60000);
  assert.deepEqual(rendered, ['project', 'Working · 1m', 'Rollout']);
  clicks.get('captain-fold-captain')(null, cx);
  rendered.length = 0; h.card({}, a, all, {}, 60000);
  assert.ok(rendered.includes('captain-model · feat/test') && rendered.includes('B'));
  const captainCard = (address, space) => ({...a, address, space, labels: {'captain.session': address}});
  const other = captainCard('other-captain', 'other');
  const another = captainCard('another-captain', 'space');
  const expanded = card => {
    rendered.length = 0;
    h.card({}, card, all, {}, 60000);
    return rendered.some(text => text.endsWith(' crew'));
  };
  const fold = card => clicks.get(`captain-fold-${card.address}`)(null, cx);
  assert.equal(expanded(other), false);
  assert.equal(expanded(another), true); // All captains in the active space start open.
  fold(other);
  assert.equal(expanded(other), true);
  h.refresh(cx); await settle();
  assert.equal(expanded(other), true); // Polling without a switch preserves the override.
  fold(other);
  assert.equal(expanded(other), false);
  fold(other);
  assert.equal(expanded(a), true);
  fold(a);
  assert.equal(expanded(a), false);
  activeSpace = 'other';
  assert.equal(expanded(a), false);
  assert.equal(expanded(other), true);
  activeSpace = 'space';
  assert.equal(expanded(other), false); // The inactive-space override was discarded.
  assert.equal(expanded(a), true); // The active-space override was discarded too.
  clicks.get('huddle-crew-captain-["Jack","i1"]')(null, cx); await settle();
  assert.deepEqual(navigated.pop(), ['pane.focus', {pane: 'pane'}]);
  const clickGibbs = () => clicks.get('huddle-crew-captain-["Gibbs","i2"]')(null, cx);
  panel.hidden = true; body.active = 'changes';
  const openReport = [['layout.select', {stack: 'panel-body', child: 'captain'}], ['layout.show', {id: 'panel'}]];
  const closeReport = [['layout.select', {stack: 'panel-body', child: 'changes'}], ['layout.hide', {id: 'panel'}]];
  clickGibbs();
  assert.deepEqual(selected, {space: 'space', captain: 'captain', session: 'session', crew: 'Gibbs',
    incarnation: 'i2', view: 'report', captainTitle: 'Rollout',
    previousPanel: {hidden: true, active: 'changes', detailHidden: false}});
  assert.deepEqual(navigated.splice(0), openReport);
  clickGibbs();
  assert.equal(selected, null);
  assert.deepEqual(navigated.splice(0), closeReport);
  clickGibbs();
  assert.deepEqual(navigated.splice(0), openReport);
  snapshot.background = []; c.due = 0; h.refresh(cx); await settle();
  assert.equal(selected, null); // Dismissal restores the same state as the avatar toggle.
  assert.deepEqual(navigated.splice(0), closeReport);
  assert.equal(body.active, 'changes'); assert.equal(panel.hidden, true);
  snapshot.background = [background]; c.due = 0; h.refresh(cx); await settle();
  paneless = true;
  const oldLabels = all[1].labels;
  all[1].labels = {'captain.parent': 'captain', 'captain.crew': 'jack', 'captain.space': 'space',
    'captain.incarnation': 'i1', 'captain.session': 'session'};
  const clickJack = async () => {
    clicks.get('huddle-crew-captain-["Jack","i1"]')(null, cx);
    deferCommands = true;
    await settle();
    // Herdr queues run() and publishes focused() after the callback returns.
    assert.equal(shown, 'captain');
    assert.equal(c.focusError, null);
    assert.equal(inline.terminal, 'jack');
    deferCommands = false;
    const commands = queued.splice(0), recorded = navigated.length;
    for (const [command, args] of commands) run(command, args);
    navigated.length = recorded;
    h.refresh(cx); await settle();
    assertNoCaptainFallback();
  };
  const activate = [['layout.show', {id: 'panel'}],
    ['layout.select', {stack: 'panel-body', child: 'captain'}], ['layout.hide', {id: 'crew-detail'}],
    ['layout.show', {id: 'crew-live'}], ['agent.focus', {terminal: 'jack'}]];
  const closeInline = [['layout.hide', {id: 'crew-live'}], ['layout.show', {id: 'crew-detail'}]];
  const restore = (hidden, active) => [
    ...(active === 'captain' ? [] : [['layout.select', {stack: 'panel-body', child: active}]]),
    ...(hidden || active === 'captain' ? [['layout.hide', {id: 'panel'}]] : []),
  ];
  for (const hidden of [false, true]) {
    for (const active of ['captain', 'files', 'changes']) {
      panel.hidden = hidden; body.active = active;
      await clickJack(); // Failed focus must restore the panel without drawing the captain.
      assert.deepEqual(navigated.splice(0), [...activate, ...closeInline, ...restore(hidden, active)]);
      assert.equal(panel.hidden, hidden || active === 'captain'); assert.equal(body.active, active);
      assert.ok(live.hidden && !detail.hidden);
      assert.equal(inline, null);
      assert.equal(c.focusError, 'Focus unavailable at verify inline focus: Expected space/jack; got space/captain; pane-less identity valid');
      focusAgent = true;
      await clickJack();
      assert.deepEqual(navigated.splice(0), activate);
      assert.ok(liveVisible()); assertNoCaptainFallback();
      assert.equal(inline.terminal, 'jack'); assert.equal(c.focusError, null);
      assert.equal(inline.captainTitle, 'Rollout');
      const reloaded = new Huddle(cx);
      showing = false; reloaded.refresh(cx); showing = true;
      assert.equal(inline.terminal, 'jack'); // Reload has no instance-local selection.
      assert.equal(navigated.length, 0);
      assert.equal(roster.space, true);
      assert.equal(row.state, 'asked'); // Needs-you avatars use the same toggle.
      const beforeToggle = calls;
      clicks.get('huddle-crew-captain-["Jack","i1"]')(null, cx); await settle();
      assert.equal(calls, beforeToggle); // Toggle never requests focus again.
      assert.equal(inline, null);
      assert.deepEqual(navigated.splice(0), [...closeInline, ...restore(hidden, active)]);
      assert.equal(panel.hidden, hidden || active === 'captain'); assert.equal(body.active, active);
      assert.ok(live.hidden && !detail.hidden);
      focusAgent = false;
    }
  }
  focusAgent = true;
  panel.hidden = false; body.active = 'files';
  clickGibbs();
  assert.deepEqual(navigated.splice(0), openReport);
  await clickJack(); // Switch from report to inline while the Crew tab is active.
  assert.deepEqual(navigated.splice(0), activate);
  assert.equal(selected, null);
  assert.deepEqual(inline.previousPanel, {hidden: false, active: 'files', detailHidden: false});
  clickGibbs(); // Switch back without adopting the Crew tab as the return target.
  assert.deepEqual(navigated.splice(0), [...closeInline, ...openReport]);
  assert.equal(inline, null);
  assert.equal(selected.previousPanel.active, 'files');
  snapshot.background = []; c.due = 0; h.refresh(cx); await settle();
  assert.equal(selected, null);
  assert.deepEqual(navigated.splice(0), restore(false, 'files'));
  await clickJack(); // Open a terminal after dismissing the previously open report.
  assert.deepEqual(navigated.splice(0), activate);
  clicks.get('huddle-crew-captain-["Jack","i1"]')(null, cx);
  assert.deepEqual(navigated.splice(0), [...closeInline, ...restore(false, 'files')]);
  assert.equal(panel.hidden, false); assert.equal(body.active, 'files');
  for (const [hidden, active] of [[true, 'captain'], [false, 'changes']]) {
    panel.hidden = hidden; body.active = active;
    await clickJack();
    assert.deepEqual(navigated.splice(0), activate);
    const dismissed = all.pop();
    shown = 'captain';
    h.refresh(cx); await settle();
    assert.deepEqual(navigated.splice(0), [...closeInline, ...restore(hidden, active)]);
    assert.equal(roster.space, false);
    assert.equal(inline, null);
    assert.equal(panel.hidden, hidden); assert.equal(body.active, active);
    assert.ok(live.hidden && !detail.hidden);
    all.push(dismissed);
  }
  snapshot.background = [background]; c.due = 0; h.refresh(cx); await settle();
  panel.hidden = false; body.active = 'changes';
  for (const change of [() => { gainedPane = true; }, () => { all[1].state = 'finished'; }]) {
    await clickJack();
    assert.deepEqual(navigated.splice(0), activate);
    assert.equal(inline.terminal, 'jack');
    assert.equal(c.focusError, null);
    assertNoCaptainFallback();
    change(); h.refresh(cx);
    assert.deepEqual(navigated.splice(0), [['layout.hide', {id: 'crew-live'}],
      ['layout.show', {id: 'crew-detail'}], ['layout.select', {stack: 'panel-body', child: 'changes'}]]);
    assert.equal(inline, null);
    gainedPane = false; all[1].state = 'live';
  }
  paneless = false; all[1].labels = oldLabels;
  fail = true; c.due = 0; h.refresh(cx); await settle();
  assert.equal(c.stale, true); assert.deepEqual(c.snapshot, snapshot);
  fail = false;
  h.choose(a, c, row, cx); h.focus(a, c, row, cx); await settle();
  assert.deepEqual(navigated.pop(), ['pane.focus', {pane: 'pane'}]);
  h.focus(a, c, null, cx); await settle(); assert.equal(navigated.length, 1); navigated.length = 0;
  race = () => { selected = {...selected, incarnation: 'replacement'}; };
  h.focus(a, c, row, cx); await settle(); assert.equal(navigated.length, 0);
  race = () => { binding = {...binding, generation: 'g2'}; };
  h.focus(a, c, row, cx); await settle(); assert.equal(navigated.length, 0);
  all[0].labels = {...all[0].labels, 'captain.session': 'session',
    'captain.project': '/project', 'herdr.space': 'space'};
  rendered.length = 0; h.card({}, a, [all[0]], {}, 60000);
  assert.ok(rendered.includes('1 crew') && rendered.includes('Gibbs'));
  all[0].labels['captain.session'] = 'other';
  rendered.length = 0; h.card({}, a, [all[0]], {}, 60000);
  assert.ok(rendered.includes('0 crew') && !rendered.includes('Gibbs'));
  all[0].labels['captain.session'] = 'session';
  binding = {...binding, ended: true}; c.due = 0; h.refresh(cx); await settle();
  assert.equal(c.snapshot, null);
  const labeled = h.contexts.get('captain');
  assert.deepEqual(labeled.snapshot, snapshot); // ended registry is not authoritative
  h.focus(a, labeled, null, cx); await settle();
  assert.deepEqual(navigated.pop(), ['pane.focus', {pane: 'pane'}]);
  binding = null; labeled.due = 0; h.refresh(cx); await settle();
  assert.deepEqual(labeled.snapshot, snapshot); // no registry entry required
  all.splice(1); snapshot.crew = []; snapshot.background = [];
  snapshot.captain_model = 'snapshot-model'; rendered.length = 0;
  labeled.due = 0; h.refresh(cx); await settle();
  assert.ok(h.card({}, a, all, {}, 60000));
  assert.ok(rendered.includes('0 crew'));
  assert.ok(rendered.includes('snapshot-model · feat/test'));
  h.refresh(cx);
  assert.equal(roster.space, false);
  race = () => { all[0].labels['captain.session'] = 'replacement'; };
  h.focus(a, labeled, null, cx); await settle(); assert.equal(navigated.length, 0);
  const before = calls; showing = false; c.due = 0; h.refresh(cx); await settle();
  assert.equal(calls, before);
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
        )
        result = app_panel.processes.capture(self.home, ["node", "-e", script], timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(shutil.which("node"), "node is required for mod behavior tests")
    def test_crew_panel_resolves_labeled_captain_without_space_registry(self):
        source = (app_panel.ASSETS / "captain-crew/inline.js").read_text()
        source += (app_panel.ASSETS / "captain-crew/overview.js").read_text()
        source += (app_panel.ASSETS / "captain-crew/main.js").read_text()
        source = "\n".join(line for line in source.splitlines() if not line.startswith("import "))
        script = (
            """
const assert = require('node:assert/strict');
const View = class {}, appHome = () => '/app';
const props = () => ({part: 'terminal-head'}), checking = () => false;
const theme = () => ({selection: '#abc123'});
const picked = {space: 'space', session: 'session', crew: 'Elizabeth',
  incarnation: 'i1', view: 'report'};
let inline;
const shared = key => key === 'captain.inline' ? inline : picked;
const setShared = (_key, value) => {inline = value;};
const spaces = () => [{id: 'space', active: true, machine: null}];
const panes = () => [];
const focused = () => ({space: 'space', agent: 'elizabeth'});
const layout = () => ({id: 'root', children: [{id: 'crew-live'}, {id: 'crew-detail', hidden: true}]});
const actions = [], run = (...args) => actions.push(args);
const headerText = [], controls = [];
const div = () => {
  const element = new Proxy({}, {get: (_target, method) => (...args) => {
    if (method === 'when' && args[0]) args[1](element);
    if (method === 'on_click') controls.push(args[0]);
    if (method === 'child' && typeof args[0] === 'string') headerText.push(args[0]);
    return element;
  }});
  return element;
};
const h_flex = div, v_flex = div;
const Input = {new: () => 'Find in report'};
const markdown = [];
const TextView = {markdown(id, text) {
  const entry = {id, text, highlights: []};
  markdown.push(entry);
  const element = div();
  return {
    raw_html(value) { entry.rawHTML = value; return this; },
    selectable(value) { entry.selectable = value; return this; },
    scrollable(value) { entry.scrollable = value; return this; },
    on_link_click(handler) { entry.link = handler; return this; },
    highlight_range(...args) { entry.highlights.push(args); return this; },
    size_full() { return element; },
  };
}};
const captain = {address: 'captain', state: 'live', pid: 1, created_ms: 1,
  labels: {'herdr.space': 'space', 'captain.session': 'session', 'captain.project': '/project'}};
let all = [captain, {...captain, address: 'remote/captain'}];
const terminals = () => all;
const argv = ['/python', '-m', 'captain_barbossa'];
let registry = null, race = null, reportText = 'Background result';
const readTextFile = async path => path.endsWith('/captain.json')
  ? JSON.stringify({argv}) : registry && JSON.stringify(registry);
const snapshot = {captain_terminal_id: 'captain', crew: [], changes: [],
  background: [{name: 'Elizabeth', incarnation_id: 'i1', execution: 'background'}]};
const calls = [];
const exec = async (program, args, options) => {
  assert.equal(program, '/python');
  assert.equal(options.cwd, '/project');
  const kind = args[args.indexOf('panel-data') + 1];
  assert.equal(args[args.indexOf('--session') + 1], 'session');
  calls.push(kind);
  if (kind === 'report') {
    assert.deepEqual(args.slice(-2), ['--crew=Elizabeth', '--incarnation=i1']);
    race?.();
  }
  const data = kind === 'snapshot' ? snapshot
    : {name: 'Elizabeth', incarnation_id: 'i1', text: reportText};
  return {code: 0, stdout: JSON.stringify({schema_version: 1, kind,
    session_id: 'session', project_path: '/project', ok: true, data})};
};
"""
            + source.replace("export default ", "").replace("export ", "")
            + """
(async () => {
  const crew = new Crew();
  let pending, query;
  const cx = {notify() {}, spawn(fn) { pending = fn(cx); }};
  crew.visible = () => true;
  crew.overview = {refresh() {}};
  crew.search = {set_value(value) {query = value;}, value() {return query;}};
  const refresh = async () => {
    if (crew.context) crew.context.due = 0;
    crew.refresh(cx);
    await pending;
    return calls.splice(0);
  };
  assert.deepEqual(await refresh(), ['snapshot', 'report']);
  assert.equal(crew.context.notice, null);
  assert.equal(crew.context.extra.text, 'Background result');
  picked.view = 'detail';
  snapshot.background = [];
  snapshot.crew = [{name: 'Elizabeth', incarnation_id: 'i1', execution: 'native'}];
  assert.deepEqual(await refresh(), ['snapshot']);
  assert.equal(crew.context.snapshot.crew[0].name, 'Elizabeth');
  picked.view = 'report';
  snapshot.background = [{name: 'Elizabeth', incarnation_id: 'i1', execution: 'background'}];
  snapshot.crew = [];
  snapshot.captain_terminal_id = 'different';
  assert.deepEqual(await refresh(), ['snapshot']);
  assert.equal(crew.context.snapshot, null);
  snapshot.captain_terminal_id = 'captain';
  race = () => { captain.created_ms++; };
  assert.deepEqual(await refresh(), ['snapshot', 'report']);
  assert.equal(crew.context.snapshot, null);
  assert.equal(crew.context.extra, null);
  race = null;
  all.push({...captain, address: 'duplicate'});
  assert.deepEqual(await refresh(), []);
  all = [];
  registry = {space: {session: 'session', project: '/project', generation: 'g1', ended: false, argv}};
  assert.deepEqual(await refresh(), ['snapshot', 'report']);
  assert.equal(crew.context.extra.text, 'Background result');
  picked.captainTitle = 'Rollout';
  reportText = 'Still running; no report yet.';
  assert.deepEqual(await refresh(), ['snapshot', 'report']);
  crew.render(cx);
  assert.deepEqual(headerText.splice(0), ['Elizabeth | Rollout', reportText]);
  assert.equal(controls.length, 0);
  assert.equal(markdown.length, 0);
  reportText = ['# 🧭 **Result.**', '- `result.`', '```sh', 'echo ok', '```',
    '[Docs](https://example.org)', '<b>raw HTML</b>'].join('\\n');
  crew.search.set_value('result.');
  assert.deepEqual(await refresh(), ['snapshot', 'report']);
  const renderMatch = (start) => {
    crew.render(cx);
    assert.deepEqual(headerText.splice(0), ['Elizabeth | Rollout', 'Find in report', 'Next']);
    const view = markdown.pop();
    assert.equal(view.text, reportText);
    assert.equal(view.rawHTML, false);
    assert.ok(view.selectable && view.scrollable);
    assert.deepEqual(view.highlights, [[start, start + 7, '#abc123']]);
    view.link('https://example.org', {open_url(url) {assert.equal(url, 'https://example.org');}});
    assert.equal(controls.length, 1);
    return controls.pop();
  };
  const first = reportText.indexOf('Result.'), second = reportText.indexOf('result.');
  renderMatch(first)(null, cx);
  renderMatch(second)(null, cx);
  renderMatch(first); // Next wraps, and ranges are UTF-16 offsets into the source.
  crew.search.set_value('missing');
  crew.find(false, cx);
  crew.render(cx);
  assert.ok(headerText.splice(0).includes('No matches'));
  assert.deepEqual(markdown.pop().highlights, []);
  controls.length = 0;
  const terminal = {address: 'elizabeth', pid: 2, created_ms: 2, state: 'live', labels: {
    'captain.parent': 'captain', 'captain.crew': 'elizabeth', 'captain.space': 'space',
    'captain.incarnation': 'i1', 'captain.session': 'session'}};
  const pickedTerminal = {terminal: 'elizabeth', captain: 'captain', space: 'space', session: 'session',
    name: 'Elizabeth', incarnation: 'i1', pid: 2, created_ms: 2};
  all = [captain, terminal];
  inline = {...pickedTerminal, captainTitle: 'Rollout', previousPanel: {hidden: true, active: 'changes'}};
  const header = new Crew(), timers = [];
  header.init(undefined, {timer: {every(ms, fn) {timers.push([ms, fn]);}}});
  assert.equal(header.terminalHead, true); // Layout props come from herdr.props(), not init.
  assert.equal(timers[0][0], 250);
  header.render({});
  assert.deepEqual(headerText.splice(0), ['Elizabeth | Rollout']);
  assert.equal(controls.length, 0);
  terminal.created_ms++;
  header.render({});
  assert.deepEqual(headerText, []); // A replacement terminal does not get a title.
  timers[0][1]();
  assert.deepEqual(actions, [['layout.hide', {id: 'crew-live'}], ['layout.show', {id: 'crew-detail'}],
    ['layout.select', {stack: 'panel-body', child: 'changes'}], ['layout.hide', {id: 'panel'}]]);
  assert.equal(inline, null);
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
        )
        result = app_panel.processes.capture(self.home, ["node", "-e", script], timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(shutil.which("node"), "node is required for mod behavior tests")
    def test_crew_overview_polls_active_binding_and_opens_verified_rows(self):
        source = (app_panel.ASSETS / "captain-crew/inline.js").read_text()
        source += (app_panel.ASSETS / "captain-crew/overview.js").read_text()
        source = "\n".join(line for line in source.splitlines() if not line.startswith("import "))
        script = (
            r"""
const assert = require('node:assert/strict');
const labels = [], backgrounds = [], clicks = new Map();
const element = () => {
  let id;
  const el = new Proxy({}, {get: (_target, key) => (...args) => {
    if (key === 'id') id = args[0];
    if (key === 'child' && typeof args[0] === 'string') labels.push(args[0]);
    if (key === 'bg') {
      assert.match(args[0], /^#(?:[0-9a-f]{3}|[0-9a-f]{6}|[0-9a-f]{8})$/i);
      backgrounds.push(args[0]);
    }
    if (key === 'when' && args[0]) args[1](el);
    if (key === 'on_click') clicks.set(id, args[0]);
    return el;
  }});
  return el;
};
const div = element, h_flex = element, v_flex = element, image = element, svg = element;
const renderedMarkdown = [];
const TextView = {markdown(_id, text) {renderedMarkdown.push(text); return element();}};
const state = new Map(), shared = key => state.get(key), setShared = (key, value) => state.set(key, value);
const actions = [];
let visible = false, active = 'space', shown = 'captain', fail = false, dropVisibility = false;
const space = {id: 'space', name: 'Deck', machine: null, color: 'ansi6'};
const palette = {ansi1: '#bb1122', ansi2: '#22bb44', ansi3: '#bbbb00',
  ansi4: '#0033bb', ansi5: '#bb22bb', ansi6: '#2299bb'};
const look = {...palette, colors: {accent: '#cdef12'}, background: '#010101', raised: '#020202', border: '#030303'};
const spaces = () => [space, {id: 'other', name: 'Other', machine: null}].map(s => ({...s, active: s.id === active}));
const appHome = () => '/app';
const live = {id: 'crew-live', hidden: true}, detail = {id: 'crew-detail', hidden: false};
const stack = {id: 'panel-body', active: 'captain', children: [live, detail]};
const panel = {id: 'panel', hidden: false, children: [stack]};
const layout = () => ({children: [panel]});
const run = (verb, args) => {
  actions.push([verb, args]);
  if (verb === 'agent.focus') shown = args.terminal;
  if (verb === 'layout.select') stack.active = args.child;
  for (const node of [live, detail, panel]) {
    if (node.id === args.id) node.hidden = verb === 'layout.hide';
  }
};
const focused = () => ({space: active, agent: shown}), panes = () => [];
const captain = {address: 'captain', state: 'live', pid: 1, created_ms: 1,
  labels: {'herdr.space': 'space', 'captain.project': '/deck', 'captain.session': 'session'}};
const jack = {address: 'jack', state: 'live', pid: 2, created_ms: 2, program: {icon: 'pi.svg'}, labels: {
  'captain.parent': 'captain', 'captain.crew': 'jack', 'captain.session': 'session',
  'captain.incarnation': 'j1', 'captain.space': 'space'}};
const other = {...captain, address: 'other-captain', labels: {...captain.labels, 'captain.session': 'other'}};
let inventory = [captain, jack];
const terminals = () => inventory;
const argv = ['/python', '-m', 'captain_barbossa'];
const saved = {session: 'session', project: '/deck', generation: 'g1', ended: false, argv};
let release = {version: '0.63.0', notes: '# Fixed\n- **Clearer** reports.'};
const readTextFile = async path => {
  if (path.endsWith('/release.json')) return JSON.stringify(release);
  if (path.endsWith('/sessions.json')) return JSON.stringify({space: saved});
  assert.ok(path.endsWith('/captain.json'));
  return JSON.stringify({argv});
};
const crew = {name: 'Jack', incarnation_id: 'j1', terminal_id: 'jack', state: 'working', text: 'Fix the mast'};
const job = {name: 'Will', incarnation_id: 'w1', execution: 'background', state: 'done', text: 'Read the log'};
const snapshot = {captain_terminal_id: 'captain', title: 'The Black Pearl', crew: [crew], background: [job]};
const calls = [];
const exec = async (program, args, options) => {
  const kind = args[args.indexOf('panel-data') + 1];
  calls.push(kind);
  assert.equal(program, '/python');
  assert.equal(args[args.indexOf('--session') + 1], 'session');
  assert.equal(options.cwd, '/deck');
  if (fail) throw Error('offline');
  if (dropVisibility) visible = false;
  if (kind === 'terminal') assert.deepEqual(args.slice(-2), ['--crew=Jack', '--incarnation=j1']);
  const data = kind === 'snapshot' ? snapshot : {name: 'Jack', incarnation_id: 'j1', terminal: {
    host: 'herdr-app', app_socket: '/app/herdr-app.sock', space: 'space', terminal_id: 'jack',
    incarnation: {pid: 2, created_ms: 2}, placement: 'paneless', pane: null, tab: null}};
  return {code: 0, stdout: JSON.stringify({schema_version: 1, session_id: 'session',
    project_path: '/deck', ok: true, kind, data})};
};
const pending = [], cx = {notify() {}, spawn(fn) {pending.push(fn(cx));}};
const settle = () => Promise.all(pending.splice(0));
"""
            + source.replace("export ", "")
            + """
(async () => {
  const overview = new CrewOverview(() => visible, () => !panel.hidden);
  const poll = async () => {
    if (overview.context) overview.context.due = 0;
    overview.refresh(cx); await settle();
  };
  const renderOverview = () => { labels.length = backgrounds.length = 0; clicks.clear(); overview.render(look); };
  await poll(); assert.deepEqual(calls, []);
  visible = true;
  await poll(); assert.deepEqual(calls.splice(0), ['snapshot']);
  renderOverview();
  for (const label of ['Deck', 'The Black Pearl', 'Jack', 'Working', 'Fix the mast', 'Terminal',
    'Will', 'Done', 'Read the log', 'Report', 'What’s new in Captain 0.63.0', '**Clearer** reports.']) {
    assert.ok(labels.includes(label), label);
  }
  assert.equal(backgrounds[0], palette.ansi6);
  space.color = 'ansi4';
  for (const [value, expected] of [...Object.entries(palette), ['accent', '#cdef12'],
    ['#ace', '#ace'], ['#aabbcc', '#aabbcc'], ['#aabbccdd', '#aabbccdd'],
    [{}, palette.ansi4], [false, palette.ansi4], ['constructor', palette.ansi4],
    ['#abcdef' + String.fromCharCode(10), palette.ansi4], ['not-a-theme-key', palette.ansi4]]) {
    setShared('space.colors', {space: value});
    renderOverview();
    assert.equal(backgrounds[0], expected);
  }
  space.color = 'also-unknown';
  renderOverview();
  assert.equal(backgrounds[0], palette.ansi6);
  delete look.ansi6;
  renderOverview();
  assert.equal(backgrounds[0], '#8dcec6');
  clicks.get('crew-release-toggle')(null, cx); renderOverview();
  assert.deepEqual(renderedMarkdown, [release.notes]);
  clicks.get('crew-overview:["Will","w1"]')(null, cx);
  assert.equal(shared(SELECTED).crew, 'Will');
  assert.deepEqual(actions.splice(0), [
    ['layout.select', {stack: 'panel-body', child: 'captain'}], ['layout.show', {id: 'panel'}]]);
  const avatar = new CrewNavigation(() => true, () => true);
  avatar.activate({address: 'captain', space: 'space'}, overview.context, job, cx);
  assert.equal(shared(SELECTED), null);
  assert.deepEqual(actions.splice(0), [['layout.hide', {id: 'panel'}]]);
  panel.hidden = false;
  clicks.get('crew-overview:["Jack","j1"]')(null, cx); await settle();
  assert.deepEqual(calls.splice(0), ['terminal']);
  assert.equal(shared(INLINE).terminal, 'jack');
  assert.deepEqual(actions.pop(), ['agent.focus', {terminal: 'jack'}]);
  avatar.activate({address: 'captain', space: 'space'}, overview.context, crew, cx);
  assert.equal(shared(INLINE), null);
  assert.equal(panel.hidden, true);
  panel.hidden = false;
  fail = true; release = {version: '0.64.0', notes: 4};
  await poll(); renderOverview();
  assert.ok(labels.includes('Stale · Captain data unavailable'));
  assert.ok(labels.includes('Jack'));
  assert.ok(!clicks.has('crew-overview:["Jack","j1"]'));
  assert.ok(!clicks.has('crew-release-toggle'));
  fail = false; inventory.push(other);
  await poll(); assert.equal(overview.context.binding.address, 'captain'); // Registry disambiguates live labels.
  dropVisibility = true;
  await poll(); await poll();
  assert.equal(overview.context, null);
  dropVisibility = false; active = 'other'; visible = true;
  const before = calls.length;
  await poll(); renderOverview();
  assert.equal(calls.length, before);
  assert.ok(labels.includes('Crew unavailable.') && !labels.includes('Jack'));
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
        )
        result = app_panel.processes.capture(self.home, ["node", "-e", script], timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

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
    this.huddle.syncActiveSpace(spaces());
    const active = this.huddle.activeSpace;
    if (!active) this.huddle.foldOverrides.add('captain');
    const a = {address: 'captain', space: active ?? 'space', space_name: 'acme-web',
      status: 'working', program: {name: 'pi'}};
    const row = {name: 'Elizabeth', incarnation_id: 'i', terminal_id: 'crew',
      state: 'asked', text: 'Retry policy for failed webhooks?', age_s: 120, model: 'opus'};
    this.huddle.contexts.set(a.space, {binding: {session: 's'}, snapshot: {
      captain_terminal_id: 'captain', title: 'Checkout v2 rollout', branch: 'feat/checkout-v2',
      crew: [row], background: [{...row, name: 'Gibbs', terminal_id: null,
        execution: 'background', state: 'done'}],
      cost_usd: 8.69, tokens: 1400000,
    }});
    return this.huddle.card({}, a, [{address: 'crew', state: 'live',
      labels: {'captain.parent': 'captain', 'captain.crew': 'Elizabeth'}}], {}, 2520000);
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
