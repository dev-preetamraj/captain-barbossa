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
    def test_only_a_live_bound_space_can_show_the_tab_and_its_contents(self):
        patches = dict(json.loads((app_panel.ASSETS / "captain-tabs/patches.json").read_text()))
        source = (app_panel.ASSETS / "captain-crew/inline.js").read_text()
        source += (app_panel.ASSETS / "captain-crew/main.js").read_text()
        source += patches["function label(tab, lead) {"]
        source = "\n".join(line for line in source.splitlines() if not line.startswith("import "))
        script = (
            """
const assert = require('node:assert/strict');
class View {}
const theme = () => ({}), div = () => 'blank', window = () => ({visible: true});
const deck = {id: 'deck', machine: null, tabs: [{id: 'a'}]};
const empty = {id: 'empty', machine: null, tabs: [{id: 'b'}]};
let space = deck, inline = null, now = 'captain';
const spaces = () => [{...space, active: true}], activeSpace = () => space;
const shared = key => ({'captain.inline': inline, 'workspace.panels': ['files', 'changes', 'captain']})[key];
const focused = () => ({space: space.id}), layout = () => ({id: 'panel', children: [{id: 'panel-body', active: now}]});
const captain = {address: 'c', state: 'live', labels: {'herdr.space': 'deck', 'herdr.tab': 'a',
  'captain.session': 's', 'captain.project': '/repo'}};
const pane = {terminal: 'c', tab: 'a', program: {agent: true}};
const terminals = () => [captain], panes = () => [pane];
const saved = {session: 's', project: '/repo', generation: 'g', ended: false, argv: ['/cli']};
const appHome = () => '/app', readTextFile = async () => JSON.stringify({deck: saved});
let jobs = [], poll;
const cx = {spawn(fn) {jobs.push(fn(cx));}, notify() {}, timer: {every(ms, fn) {poll = fn;}}};
const flush = () => Promise.all(jobs.splice(0));
"""
            + source.replace("export default ", "").replace("export ", "")
            + """
  return tab.named ? tab.name : lead.program.name;
}
const title = id => label({id, named: true, name: 'Captain Barbossa'}, {program: {name: 'zsh'}});
const crew = new Crew();
crew.overview = {refresh() {}, render: () => 'tips and release notes'};
crew.search = {set_value() {}};
const storedPanels = {deck: 'captain', empty: 'captain'}, queue = [];
const tabs = {binding: new PanelBinding(cx, activeSpace),
  savePanel(id, value) {storedPanels[id] = value;},
  showPanel(want) {this.pending = {want}; queue.push(want);},
  sync(enabled) {
    const stored = storedPanels[space.id];
"""
            + patches["if (space.id !== this.space) {"]
            + """
      const switching = this.space !== undefined;
      this.space = space.id; this.pending = null;
      const want = enabled.includes(stored) ? stored : null;
"""
            + patches["if (switching && want !== now)"]
            + """ {this.showPanel(want); return;}
    }
    if (this.pending && this.pending.want !== now) return;
    this.pending = null;
    if (now !== null || enabled.includes(stored)) this.savePanel(space.id, now);
  },
  render() {
"""
            + patches['const enabled = shared("workspace.panels") ?? ["files", "changes"];']
            + """
    this.sync(enabled);
    return enabled.includes('captain') ? crewLabel : null;
  }
};
const pollTabs = poll;
crew.binding = new PanelBinding(cx, activeSpace);
const publish = () => {for (const want of queue.splice(0)) now = want;};
(async () => {
  assert.equal(tabs.render(), null); assert.equal(crew.render(cx), 'blank');
  await flush(); // A fast registry read wins the race with the queued hide.
  assert.equal(tabs.render(), 'Captain'); publish(); assert.equal(now, 'captain');
  assert.equal(crew.render(cx), 'tips and release notes');
  inline = {space: 'deck', name: 'Elizabeth', session: 's'};
  assert.equal(tabs.render(), 'Elizabeth'); inline = null;
  assert.equal(title('a'), 'Captain Barbossa');
  space = empty;
  assert.equal(tabs.render(), null); assert.equal(title('b'), 'zsh');
  assert.equal(crew.render(cx), 'blank'); // Before the queued hide lands.
  publish(); assert.equal(now, null);
  space = deck; tabs.render(); space = empty; tabs.render(); await flush();
  assert.equal(tabs.render(), null); // Late registry read for the previous space.
  space = deck; tabs.render(); await flush(); assert.equal(tabs.render(), 'Captain');
  publish(); assert.equal(now, 'captain'); tabs.render();
  crew.render(cx); await flush(); assert.equal(crew.render(cx), 'tips and release notes');
  saved.ended = true; pollTabs(cx); poll(cx); await flush(); assert.equal(tabs.render(), null);
  assert.equal(crew.render(cx), 'blank'); publish(); assert.equal(now, null);
  saved.ended = false; pollTabs(cx); await flush(); assert.equal(tabs.render(), 'Captain'); publish();
  storedPanels.empty = 'files'; space = empty; tabs.render(); publish(); assert.equal(now, 'files');
  space = deck; tabs.render(); publish(); await flush(); tabs.render(); publish(); assert.equal(now, 'captain');
  pane.program.agent = false; assert.equal(tabs.render(), null); assert.equal(title('a'), 'zsh');
  pane.program.agent = true; captain.state = 'finished'; assert.equal(tabs.render(), null);
  captain.state = 'live'; deck.machine = 'remote'; assert.equal(tabs.render(), null);
  deck.machine = null; captain.labels['captain.session'] = 'other'; tabs.render(); await flush();
  assert.equal(tabs.render(), null);
})().catch(error => {console.error(error); process.exitCode = 1;});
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
  nav.focus({address: 'captain', space: 'space'}, context, row, cx,
    {space: 'space', replacing: true, previousPanel: {active: 'files', hidden: true}});
  await pending; publish();
  assert.equal(body.active, 'captain'); assert.equal(panel.hidden, false);
})().catch(error => {console.error(error); process.exitCode = 1;});
"""
        )
        result = app_panel.processes.capture(self.home, ["node", "-e", script], timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
