"""The desktop Huddle renders, polls, and navigates among crew."""

import shutil
import tempfile
import unittest
from pathlib import Path

from captain_barbossa.workspace import app_panel


class AppHuddleTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()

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
let activeSpace = 'space', spaceMarks = 'dot';
const layoutOptions = () => ({space_marks: spaceMarks});
const spaces = () => ['space', 'other'].map(id => ({id, name: id === 'space' ? 'project' : 'Other',
  machine: null, color: 'ansi4', active: id === activeSpace}));
const appHome = () => '/temp/app';
let inline = null, navigation = null;
const shared = key => key === 'captain.inline' ? inline
  : key === 'captain.navigation' ? navigation : selected;
const setShared = (key, value) => {
  if (key === 'captain.inline') inline = value;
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
    labels: {'captain.model': 'captain-model', 'herdr.space': 'space',
      'captain.session': 'session', 'captain.project': '/project'}},
  {address: 'jack', pid: 2, created_ms: 2, state: 'live', program,
    labels: {'captain.parent': 'old-captain', 'captain.crew': 'Jack',
      'captain.space': 'space', 'captain.session': 'session', 'captain.project': '/project', 'captain.incarnation': 'i1'}}];
const terminals = () => all;
const agents = () => [{address: 'jack', status: 'working'}];
let paneless = false, focusAgent = false, gainedPane = false, shown = 'captain';
const focused = () => ({space: activeSpace, agent: shown});
const panes = () => gainedPane ? [{terminal: 'jack'}] : [];
const snapshot = {captain_terminal_id: 'captain', title: 'Rollout', branch: 'feat/test',
  crew: [row], background: [background], cost_usd: 8.694, cost_unknown: true,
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
  if (kind === 'terminal' && all[1]?.state !== 'live') throw Error('Terminal unavailable');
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
  assert.ok(!rendered.includes('P'));
  spaceMarks = 'letter'; backgrounds.length = rendered.length = 0;
  h.card({ansi4: '#123456'}, a, all, {}, 60000);
  assert.ok(rendered.includes('P') && backgrounds.includes('#3f74d9') && !backgrounds.includes('#123456'));
  spaceMarks = 'dot';
  assert.ok(rendered.includes('Jack'));
  assert.ok(rendered.includes('Working'));
  assert.ok(rendered.includes('1 crew'));
  assert.ok(!rendered.some(s => s.includes('?') || s.includes('Loading')));
  clicks.get('captain-huddle-captain')(null, cx);
  clicks.get('captain-title-captain')(null, cx);
  clicks.get('huddle-crew-captain-["Jack",null]')(null, cx);
  assert.equal(navigated.length, 0); // No binding/snapshot: never fall back to pane.focus.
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
  showing = true; h.refresh(cx); await settle(); assert.equal(calls, 2);
  const c = h.contexts.get('captain');
  assert.deepEqual(members(snapshot, a, all).map(r => r.name), ['Jack', 'Gibbs']);
  assert.deepEqual(members(snapshot, a, []).map(r => r.name), ['Gibbs']);
  assert.equal(h.card({}, {...a, address: 'unrelated'}, all, {}, 1000), null);
  h.card({}, a, all, {}, 60000);
  for (const value of ['Rollout', 'captain-model · feat/test',
    '2 crew', '≥$8.69', '1 needs you', 'Jack', '!', 'Needs you · 2m', 'Gibbs', 'B', 'Report · 2m']) {
    assert.ok(rendered.includes(value), value);
  }
  for (const value of ['Jack · pi · astra', 'Retry policy?', 'Answer', 'Focus',
    'captain-model', 'feat/test', 'pi · captain-model', '≥$8.69 · 1.4M tokens', 'Background']) {
    assert.ok(!rendered.includes(value), value);
  }
  assert.ok(tooltips.get('huddle-crew-captain-["Gibbs","i2"]').includes('Background (open report)'));
  showing = false; h.refresh(cx); await settle();
  snapshot.title = 'Refreshed Huddle';
  showing = true; h.refresh(cx);
  rendered.length = 0; h.card({}, a, all, {}, 60000);
  assert.ok(rendered.includes('Rollout') && rendered.includes('Gibbs')); // Keep the last snapshot while polling.
  await settle();
  rendered.length = 0; h.card({}, a, all, {}, 60000);
  assert.ok(rendered.includes('Refreshed Huddle'));
  snapshot.title = 'Rollout'; c.due = 0; h.refresh(cx); await settle();
  const savedBranch = c.snapshot.branch;
  c.snapshot.branch = '';
  rendered.length = 0; h.card({}, a, all, {}, 60000);
  assert.deepEqual(rendered.filter(value => value.startsWith('captain-model')), ['captain-model']);
  c.snapshot.branch = savedBranch;
  const savedCost = c.snapshot.cost_usd;
  c.snapshot.cost_usd = 0; c.snapshot.cost_unknown = false;
  rendered.length = 0; h.card({}, a, all, {}, 60000);
  assert.ok(rendered.includes('$0.00'));
  c.snapshot.cost_usd = null;
  rendered.length = 0; h.card({}, a, all, {}, 60000);
  assert.ok(!rendered.some(value => value.includes('$')));
  c.snapshot.cost_usd = savedCost; c.snapshot.cost_unknown = true;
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
  // A space switch during verification cancels both pane and inline navigation.
  for (const inlineTarget of [false, true]) {
    paneless = inlineTarget;
    race = () => { activeSpace = 'other'; reconcileInline(); };
    h.activate(a, c, row, cx); await settle();
    assert.equal(activeSpace, 'other');
    assert.deepEqual(navigated.splice(0), []);
    assert.equal(inline, null);
    activeSpace = 'space';
  }
  paneless = false;
  activeSpace = 'other';
  h.activate(a, c, row, cx); await settle(); // Intentional cross-space clicks still dispatch.
  assert.deepEqual(navigated.splice(0), [['pane.focus', {pane: 'pane'}]]);
  activeSpace = 'space';
  const clickGibbs = () => clicks.get('huddle-crew-captain-["Gibbs","i2"]')(null, cx);
  all[1].state = 'finished';
  const beforeFinished = calls;
  h.focus(a, c, row, cx); await settle();
  assert.ok(calls > beforeFinished); // Authoritative panel-data rejects the finished terminal.
  assert.equal(navigated.length, 0);
  all[1].state = 'live';
  const savedCrew = c.snapshot.crew;
  c.snapshot.crew = [];
  h.activate(a, c, row, cx); await settle();
  assert.equal(navigated.length, 0); // A dismissed row's old click cannot navigate.
  c.snapshot.crew = savedCrew;
  for (const field of ['crew', 'background']) {
    const saved = snapshot[field]; snapshot[field] = {};
    c.due = 0; h.refresh(cx); await settle();
    assert.equal(c.stale, true);
    h.activate(a, c, row, cx); await settle(); assert.equal(navigated.length, 0);
    snapshot[field] = saved; c.due = 0; h.refresh(cx); await settle();
    assert.equal(c.stale, false);
  }
  activeSpace = 'other'; body.active = 'files'; panel.hidden = false;
  expanded(a); fold(a); expanded(a); // Manually expand the inactive-space card.
  const beforeOther = panelState();
  clickGibbs(); await settle();
  assert.equal(selected, null);
  assert.deepEqual(panelState(), beforeOther);
  assert.equal(navigated.length, 0);
  assert.ok(tooltips.get('huddle-crew-captain-["Gibbs","i2"]').includes('select its space'));
  activeSpace = 'space'; expanded(a);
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
  assert.equal(selected, null); // Dismissal returns to the overview, not the pre-Captain panel.
  assert.deepEqual(navigated.splice(0), []);
  assert.equal(body.active, 'captain'); assert.equal(panel.hidden, false);
  snapshot.background = [background]; c.due = 0; h.refresh(cx); await settle();
  clickGibbs(); // Opening and toggling a report preserves the visible overview.
  assert.deepEqual(navigated.splice(0), openReport);
  assert.deepEqual(selected.previousPanel, {hidden: false, active: 'captain', detailHidden: false});
  clickGibbs();
  assert.equal(selected, null);
  assert.deepEqual(navigated.splice(0), [['layout.select', {stack: 'panel-body', child: 'captain'}]]);
  assert.equal(panel.hidden, false); assert.equal(body.active, 'captain');
  assert.ok(live.hidden && !detail.hidden);
  paneless = true;
  const oldLabels = all[1].labels;
  all[1].labels = {'captain.parent': 'captain', 'captain.crew': 'jack', 'captain.space': 'space',
    'captain.incarnation': 'i1', 'captain.session': 'session', 'captain.project': '/project'};
  all[1].labels['captain.parent'] = 'old-captain'; // Survives same-space A-to-B resume.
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
    ['layout.select', {stack: 'panel-body', child: active}],
    ...(hidden ? [['layout.hide', {id: 'panel'}]] : []),
  ];
  for (const hidden of [false, true]) {
    for (const active of ['captain', 'files', 'changes']) {
      panel.hidden = hidden; body.active = active;
      await clickJack(); // Failed focus must restore the panel without drawing the captain.
      assert.deepEqual(navigated.splice(0), [...activate, ...closeInline, ...restore(hidden, active)]);
      assert.equal(panel.hidden, hidden); assert.equal(body.active, active);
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
      assert.equal(row.state, 'asked'); // Needs-you avatars use the same toggle.
      const beforeToggle = calls;
      clicks.get('huddle-crew-captain-["Jack","i1"]')(null, cx); await settle();
      assert.equal(calls, beforeToggle); // Toggle never requests focus again.
      assert.equal(inline, null);
      assert.deepEqual(navigated.splice(0), [...closeInline, ...restore(hidden, active)]);
      assert.equal(panel.hidden, hidden); assert.equal(body.active, active);
      assert.ok(live.hidden && !detail.hidden);
      focusAgent = false;
    }
  }
  focusAgent = true;
  const requested = new CrewNavigation(() => showing, (_a, c) => requested.requestContext === c);
  const payload = {terminal: 'jack', space: 'space', session: 'session', incarnation: 'i1', pid: 2, created_ms: 2};
  const request = async (value = payload) => {
    await requested.request('focus/' + encodeURIComponent(JSON.stringify(value)), cx);
    await settle(); requested.verifyFocus(cx);
  };
  for (const hidden of [false, true]) {
    for (const active of ['captain', 'files', 'changes']) {
      panel.hidden = hidden; body.active = active;
      const before = calls;
      await request();
      assert.ok(calls >= before + 2); // Snapshot plus authoritative terminal verification.
      assert.deepEqual(navigated.splice(0), activate);
      assert.equal(inline.name, 'Jack'); assert.equal(inline.captainTitle, 'Rollout');
      assert.deepEqual(inline.previousPanel, {hidden, active, detailHidden: false});
      assert.ok(liveVisible()); assertNoCaptainFallback();
      await request(); // Repeated CLI focus opens idempotently, never toggles closed.
      assert.deepEqual(navigated.splice(0), [...closeInline, ...activate]);
      assert.deepEqual(inline.previousPanel, {hidden, active, detailHidden: false});
      clicks.get('huddle-crew-captain-["Jack","i1"]')(null, cx);
      assert.deepEqual(navigated.splice(0), [...closeInline, ...restore(hidden, active)]);
      assert.equal(inline, null);
    }
  }
  for (const changed of [{pid: 99}, {created_ms: 99}, {incarnation: 'replacement'}, {session: 'other'}, {space: 'other'}]) {
    await request({...payload, ...changed});
    assert.equal(navigated.length, 0); assert.equal(inline, null);
  }
  race = () => { all[1].pid++; };
  await request();
  assert.equal(navigated.length, 0); assert.equal(inline, null);
  all[1].pid = 2;
  race = () => { requested.begin(); };
  await request(); // A newer navigation cancels an in-flight focus request.
  assert.equal(navigated.length, 0);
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
  snapshot.background = []; c.due = h.contexts.get('space').due = 0; h.refresh(cx); await settle();
  assert.equal(selected, null);
  assert.deepEqual(navigated.splice(0), []);
  assert.equal(body.active, 'captain');
  panel.hidden = false; body.active = 'files';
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
    assert.deepEqual(navigated.splice(0), closeInline);
    assert.equal(inline, null);
    assert.equal(panel.hidden, false); assert.equal(body.active, 'captain');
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
      ['layout.show', {id: 'crew-detail'}]]);
    assert.equal(inline, null);
    gainedPane = false; all[1].state = 'live';
  }
  paneless = false; all[1].labels = oldLabels;
  fail = true; c.due = 0; h.refresh(cx); await settle();
  assert.equal(c.stale, true); assert.deepEqual(c.snapshot, snapshot);
  fail = false;
  h.focus(a, c, row, cx); await settle(); assert.equal(navigated.length, 0); // Stale is disabled.
  c.due = 0; h.refresh(cx); await settle();
  h.choose(a, c, row, cx); h.focus(a, c, row, cx); await settle();
  assert.deepEqual(navigated.pop(), ['pane.focus', {pane: 'pane'}]);
  h.focus(a, c, null, cx); await settle(); assert.equal(navigated.length, 1); navigated.length = 0;
  race = () => { selected = {...selected, incarnation: 'replacement'}; };
  h.focus(a, c, row, cx); await settle(); assert.equal(navigated.length, 0);
  race = () => { all[0].pid++; };
  h.focus(a, c, row, cx); await settle(); assert.equal(navigated.length, 0);
  all[0].labels = {...all[0].labels, 'captain.session': 'session',
    'captain.project': '/project', 'herdr.space': 'space'};
  rendered.length = 0; h.card({}, a, [all[0]], {}, 60000);
  assert.ok(rendered.includes('0 crew') && !rendered.includes('Gibbs')); // Replaced captain invalidates cached background rows.
  race = null; c.due = 0; h.refresh(cx); await settle();
  rendered.length = 0; h.card({}, a, [all[0]], {}, 60000);
  assert.ok(rendered.includes('1 crew') && rendered.includes('Gibbs'));
  all[0].labels['captain.session'] = 'other';
  rendered.length = 0; h.card({}, a, [all[0]], {}, 60000);
  assert.ok(rendered.includes('0 crew') && !rendered.includes('Gibbs'));
  all[0].labels['captain.session'] = 'session';
  binding = {...binding, ended: true}; c.due = h.contexts.get('space').due = 0; h.refresh(cx); await settle();
  assert.equal(h.contexts.get('space').snapshot, null);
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
  race = () => { all[0].labels['captain.session'] = 'replacement'; };
  h.focus(a, labeled, null, cx); await settle(); assert.equal(navigated.length, 0);
  const before = calls; showing = false; c.due = 0; h.refresh(cx); await settle();
  assert.equal(calls, before);
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
        )
        result = app_panel.processes.capture(self.home, ["node", "-e", script], timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
