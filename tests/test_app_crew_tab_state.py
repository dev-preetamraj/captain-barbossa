"""The desktop Crew tab reflects the active space and selected crew."""

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from captain_barbossa.workspace import app_panel


class AppCrewTabStateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()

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
  return {hasCrew: enabled.includes('captain'), crewLabel, enabled};
}
assert.deepEqual(state(), {hasCrew: true, crewLabel: 'Captain', enabled: ['files', 'changes', 'captain']});
assert.deepEqual(actions, []);
active = 'occupied';
assert.equal(state().hasCrew, true);
inline = {space: active, name: 'Elizabeth'};
assert.equal(state().crewLabel, 'Elizabeth');
inline = null;
selected = {space: active, crew: 'Gibbs', view: 'report'};
assert.equal(state().crewLabel, 'Captain');
active = 'empty';
assert.equal(state().crewLabel, 'Captain');
active = 'occupied'; roster.occupied = false; selected = null;
assert.equal(state().hasCrew, true);
assert.deepEqual(actions, []); // Losing the last crew keeps the overview available.
active = undefined; inline = null;
assert.equal(state().hasCrew, true);
"""
        )
        result = app_panel.processes.capture(self.home, ["node", "-e", script], timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(shutil.which("node"), "node is required for mod behavior tests")
    def test_departure_reconciles_shared_views_with_queued_host_commands(self):
        source = (app_panel.ASSETS / "captain-crew/inline.js").read_text()
        source = "\n".join(line for line in source.splitlines() if not line.startswith("import "))
        script = (
            """
const assert = require('node:assert/strict');
const clone = value => value == null ? value : JSON.parse(JSON.stringify(value));
const state = new Map(), shared = key => clone(state.get(key));
const setShared = (key, value) => state.set(key, clone(value));
let space = 'space', agent = 'jack';
const focused = () => ({space, agent}), panes = () => [];
const live = {id: 'crew-live', hidden: false}, detail = {id: 'crew-detail', hidden: true};
const body = {id: 'panel-body', active: 'captain', children: [live, detail]};
const panel = {id: 'panel', hidden: false, children: [body]};
const layout = () => clone(panel);
const commands = [], run = (command, args) => commands.push([command, clone(args)]);
// Herdr run() enqueues commands; layout()/focused() remain the published snapshot.
const publish = () => {
  for (const [command, args] of commands.splice(0)) {
    assert.notEqual(command, 'agent.focus');
    if (command === 'layout.select') body.active = args.child;
    for (const node of [panel, live, detail]) if (node.id === args.id) node.hidden = command === 'layout.hide';
  }
};
const captain = {address: 'captain', state: 'live', labels: {
  'herdr.space': 'space', 'captain.session': 's', 'captain.project': '/deck'}};
const jack = {address: 'jack', state: 'live', pid: 2, created_ms: 3, labels: {
  'captain.space': 'space', 'captain.session': 's', 'captain.project': '/deck',
  'captain.crew': 'Jack', 'captain.incarnation': 'i'}};
let inventory;
const terminals = () => clone(inventory);
const target = {terminal: 'jack', captain: 'captain', space: 'space', session: 's', project: '/deck',
  name: 'Jack', incarnation: 'i', pid: 2, created_ms: 3,
  previousPanel: {active: 'files', hidden: true}};
const reset = () => {
  state.clear(); space = 'space'; agent = 'jack'; inventory = clone([captain, jack]);
  panel.hidden = false; body.active = 'captain'; live.hidden = false; detail.hidden = true;
  commands.length = 0;
};
"""
            + source.replace("export ", "")
            + """
for (const change of [() => inventory.pop(), () => inventory[1].pid++,
    () => inventory[1].labels['captain.incarnation'] = 'replacement',
    () => inventory[1].labels['captain.session'] = 'replacement',
    () => inventory[1].state = 'finished']) {
  reset();
  setShared(INLINE, target);
  const nav = new CrewNavigation(() => true, () => true);
  const epoch = nav.begin();
  change(); reconcileInline();
  assert.equal(shared(INLINE) ?? null, null);
  assert.equal(shared(SELECTED) ?? null, null);
  assert.ok(shared('captain.navigation').epoch > epoch); // In-flight focus cannot resurrect the view.
  assert.equal(live.hidden, false); // No synchronous layout mutation in the mock.
  publish();
  assert.ok(live.hidden && !detail.hidden && !panel.hidden);
  assert.equal(body.active, 'captain');
}
const report = {captain: 'captain', space: 'space', session: 's', crew: 'Jack', incarnation: 'i', view: 'report'};
for (const background of [[], [{name: 'Jack', incarnation_id: 'replacement'}]]) {
  reset(); live.hidden = true; detail.hidden = false;
  setShared(SELECTED, report);
  reconcileReport({captain_terminal_id: 'captain', crew: [], background}, 'space', 's');
  assert.equal(shared(SELECTED), null);
  publish(); assert.equal(body.active, 'captain'); assert.equal(panel.hidden, false);
}
for (const [key, view] of [[INLINE, target], [SELECTED, report]]) {
  reset();
  setShared(key, view);
  space = 'other'; reconcileInline(); publish();
  assert.equal(shared(INLINE) ?? null, null); assert.equal(shared(SELECTED) ?? null, null);
  space = 'space'; reconcileInline(); publish();
  assert.ok(live.hidden && !detail.hidden); // Returning to the space cannot revive the old view.
}
reset();
const row = {name: 'Jack', terminal_id: 'jack', incarnation_id: 'i'};
assert.equal(crewPresent(row, 'space', 's', '/deck'), true);
inventory[1].labels['captain.incarnation'] = 'next';
assert.equal(crewPresent(row, 'space', 's', '/deck'), false);
(async () => {
  reset(); live.hidden = true; detail.hidden = false;
  const binding = {session: 's', project: '/deck', address: 'captain'};
  const context = {binding, snapshot: {captain_terminal_id: 'captain', crew: [row], background: []}};
  const nav = new CrewNavigation(() => true, () => true, async () => {inventory.pop(); return binding;});
  let pending;
  const cx = {notify() {}, spawn(fn) {pending = fn(cx);}};
  nav.focus({address: 'captain', space: 'space'}, context, row, cx, null,
    {space: 'space', replacing: true, previousPanel: {active: 'files', hidden: true}});
  await pending; publish();
  assert.equal(body.active, 'captain'); assert.equal(panel.hidden, false);
})().catch(error => {console.error(error); process.exitCode = 1;});
"""
        )
        result = app_panel.processes.capture(self.home, ["node", "-e", script], timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
