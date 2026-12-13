"""The desktop Crew overview polls the active binding and opens verified rows."""

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from captain_barbossa.workspace import app_panel, panel_notes


class AppCrewOverviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()

    @unittest.skipUnless(shutil.which("node"), "node is required for mod behavior tests")
    def test_crew_overview_polls_active_binding_and_opens_verified_rows(self):
        source = (app_panel.ASSETS / "captain-crew/inline.js").read_text()
        source += (app_panel.ASSETS / "captain-crew/overview.js").read_text()
        source = "\n".join(line for line in source.splitlines() if not line.startswith("import "))
        notes = json.loads((app_panel.ASSETS / "captain-crew/notes.json").read_text())
        self.assertEqual(len(notes), 40)
        self.assertEqual(sum(note["kind"] == "concept" for note in notes), 30)
        self.assertEqual(len({note["title"] for note in notes}), 40)
        self.assertIn("report in Captain", notes[3]["body"])
        # A note observed in the live pool, through the real consuming backend.
        generated = {
            "kind": "concept",
            "topic": "Observability",
            "title": "Log with context",
            "body": "Include request IDs and key fields in log lines. Structured logs make it "
            "possible to trace one request across many services.",
        }
        pool = self.home / "panel-notes/pool.json"
        pool.parent.mkdir()
        pool.write_text(
            json.dumps(
                {
                    "version": 1,
                    "pending": [generated],
                    "recent": [],
                    "retry_at": 99999999999,
                }
            )
        )
        session = SimpleNamespace(meta={"project": str(self.home)}, directory=self.home)
        with (
            mock.patch.object(panel_notes.config, "flag", return_value=True),
            mock.patch.object(panel_notes, "state_storage", return_value=self.home),
        ):
            responses = [panel_notes.take(session), panel_notes.take(session)]
        self.assertEqual(responses[0], {"source": "generated", "note": generated})
        self.assertEqual(responses[1], {"source": "fallback", "note": None})
        self.assertEqual(json.loads(pool.read_text())["recent"], [generated])
        script = (
            "const poolResponses = "
            + json.dumps(responses)
            + ";\n"
            + "const shippedNotes = "
            + json.dumps(notes)
            + ";\n"
            + r"""
const assert = require('node:assert/strict');
const labels = [], backgrounds = [], clicks = new Map(), nodes = new Map(), records = new WeakMap();
const element = () => {
  let id;
  const record = {styles: {}, children: []};
  const el = new Proxy({}, {get: (_target, key) => (...args) => {
    record.styles[key] = args;
    if (key === 'id') { id = args[0]; nodes.set(id, record); }
    if (key === 'child') {
      record.children.push(typeof args[0] === 'string' ? args[0] : records.get(args[0]));
      if (typeof args[0] === 'string') labels.push(args[0]);
    }
    if (key === 'bg') {
      assert.match(args[0], /^#(?:[0-9a-f]{3}|[0-9a-f]{6}|[0-9a-f]{8})$/i);
      backgrounds.push(args[0]);
    }
    if (key === 'when' && args[0]) args[1](el);
    if (key === 'on_click') clicks.set(id, args[0]);
    return el;
  }});
  records.set(el, record);
  return el;
};
const div = element, h_flex = element, v_flex = element, image = element;
const svg = path => element().icon(path);
const renderedMarkdown = [];
const TextView = {markdown(_id, text) {renderedMarkdown.push(text); return element();}};
const state = new Map(), shared = key => state.get(key), setShared = (key, value) => state.set(key, value);
const actions = [];
let visible = false, active = 'space', shown = 'captain', fail = false, dropVisibility = false;
let spaceMarks = 'dot';
const layoutOptions = () => ({space_marks: spaceMarks});
const space = {id: 'space', name: 'Deck', machine: null, color: 'ansi6'};
const palette = {ansi1: '#bb1122', ansi2: '#22bb44', ansi3: '#bbbb00',
  ansi4: '#0033bb', ansi5: '#bb22bb', ansi6: '#2299bb'};
const look = {...palette, colors: {accent: '#cdef12'}, background: '#010101', raised: '#020202',
  border: '#030303', muted: '#a0a0a0'};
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
  'captain.parent': 'old-captain', 'captain.project': '/deck', 'captain.crew': 'jack', 'captain.session': 'session',
  'captain.incarnation': 'j1', 'captain.space': 'space'}};
const other = {...captain, address: 'other-captain', labels: {...captain.labels, 'captain.session': 'other'}};
let inventory = [captain, jack];
const terminals = () => inventory;
const argv = ['/python', '-m', 'captain_barbossa'];
const saved = {session: 'session', project: '/deck', generation: 'g1', ended: false, argv};
let release = {version: '0.63.0', notes: '# Fixed\n- **Clearer** reports.'};
let notesPayload = JSON.stringify(shippedNotes), releaseWait = null, notesWait = null;
let releaseReads = 0, notesReads = 0;
const readTextFile = async path => {
  if (path.endsWith('/release.json')) {
    releaseReads++; if (releaseWait) await releaseWait; return JSON.stringify(release);
  }
  if (path.endsWith('/mods/captain-crew/notes.json')) {
    notesReads++; if (notesWait) await notesWait; return notesPayload;
  }
  if (path.endsWith('/sessions.json')) return JSON.stringify({space: saved});
  assert.ok(path.endsWith('/captain.json'));
  return JSON.stringify({argv});
};
const crew = {name: 'Jack', incarnation_id: 'j1', terminal_id: 'jack', state: 'working', text: 'Fix the mast',
  model: 'gpt-6-astra', age_s: 720, cost_usd: 1.234};
const job = {name: 'Will', incarnation_id: 'w1', execution: 'background', state: 'done', text: 'Read the log',
  model: 'gpt-5-mini', age_s: 30, cost_usd: null};
const snapshot = {captain_terminal_id: 'captain', title: 'The Black Pearl', crew: [crew], background: [job]};
const calls = [];
let noteResponse = {source: 'fallback', note: null}, noteWait = null;
const exec = async (program, args, options) => {
  const kind = args[args.indexOf('panel-data') + 1];
  calls.push(kind);
  assert.equal(program, '/python');
  assert.equal(args[args.indexOf('--session') + 1], 'session');
  assert.equal(options.cwd, '/deck');
  if (fail) throw Error('offline');
  if (dropVisibility) visible = false;
  if (kind === 'terminal') assert.deepEqual(args.slice(-2), ['--crew=Jack', '--incarnation=j1']);
  const data = kind === 'note' ? (noteWait ? await noteWait : noteResponse)
    : kind === 'snapshot' ? snapshot : {name: 'Jack', incarnation_id: 'j1', terminal: {
    host: 'herdr-app', app_socket: '/app/herdr-app.sock', space: 'space', terminal_id: 'jack',
    incarnation: {pid: 2, created_ms: 2}, placement: 'paneless', pane: null, tab: null}};
  return {code: 0, stdout: JSON.stringify({schema_version: 1, session_id: 'session',
    project_path: '/deck', ok: true, kind, data})};
};
let repaint = null, notifications = 0;
const pending = [], cx = {notify() { notifications++; repaint?.(); }, stop_propagation() {}, spawn(fn) {pending.push(fn(cx));}};
const settle = () => Promise.all(pending.splice(0));
"""
            + source.replace("export ", "")
            + """
(async () => {
  assert.equal(releaseSummary('# Added\\n\\n- Built-in `overengineering-review` skill profile for evidence-backed,\\n  concise reviews. More detail.\\n- Second item.'),
    'Built-in overengineering-review skill profile for evidence-backed, concise reviews.');
  assert.equal(releaseSummary('- [Docs](https://example.org) and **clear** text.'), 'Docs and clear text.');
  assert.equal(releaseSummary('- Unfinished fragment,'), 'Unfinished fragment…');
  assert.equal(releaseSummary(null), '');
  const longSummary = releaseSummary('- ' + 'long '.repeat(80) + 'sentence.');
  assert.ok(longSummary.endsWith('…') && longSummary.length <= 160);
  const overview = new CrewOverview(() => visible, () => !panel.hidden);
  const poll = async () => {
    if (overview.context) overview.context.due = 0;
    overview.refresh(cx); await settle();
  };
  const renderOverview = () => { labels.length = backgrounds.length = 0; clicks.clear(); nodes.clear(); overview.render(look); };
  const assertPinnedRelease = () => {
    const root = nodes.get('crew-overview'), footer = nodes.get('crew-release');
    assert.ok(footer && root.children.at(-1) === footer);
    assert.ok('mt_auto' in footer.styles);
  };
  await poll(); assert.deepEqual(calls, []);
  const labeled = (address, labels, state = 'live') => ({...jack, address, state, labels: {...jack.labels, ...labels}});
  inventory.push(labeled('gibbs', {'captain.crew': 'Gibbs'}), labeled('old-jack', {'captain.crew': 'jack'}, 'finished'),
    labeled('other-session', {'captain.session': 'other', 'captain.crew': 'Unrelated'}),
    labeled('remote/crew', {'captain.crew': 'Remote'}), labeled('other-space', {'captain.space': 'other', 'captain.crew': 'Elsewhere'}));
  visible = true; overview.refresh(cx); renderOverview();
  assert.ok(labels.includes('2 crew') && !labels.includes('Loading crew…') && !labels.includes('Jack'));
  const shell = nodes.get('crew-overview-card');
  assert.deepEqual(shell.styles.accessibility_label, ['Loading 2 crew']);
  assert.deepEqual(shell.styles.h, [114]);
  assert.deepEqual(shell.children.map(row => row.styles.h), [[56], [56]]);
  assert.ok(nodes.has('crew-skeleton:0') && nodes.has('crew-skeleton:1') && !nodes.has('crew-skeleton:2'));
  assert.equal(clicks.size, 0);
  inventory = [captain, jack];
  await settle(); assert.deepEqual(calls.splice(0), ['snapshot']);

  // Real host file reads can remain pending: neither optional read gates crew polling.
  let finishRelease, finishNotes;
  releaseWait = new Promise(resolve => { finishRelease = resolve; });
  notesWait = new Promise(resolve => { finishNotes = resolve; });
  const independent = new CrewOverview(() => visible, () => true);
  independent.refresh(cx);
  await pending[0];
  assert.deepEqual(independent.context.snapshot, snapshot);
  assert.equal(independent.busy, false);
  assert.equal(independent.notes, undefined);
  assert.equal(independent.release, undefined);
  const reads = [releaseReads, notesReads];
  independent.context.due = 0; independent.refresh(cx);
  await pending.at(-1);
  assert.deepEqual([releaseReads, notesReads], reads); // No duplicate optional requests.
  assert.deepEqual(calls.splice(0), ['snapshot', 'snapshot']);
  finishNotes(); finishRelease(); await settle();
  assert.equal(independent.notes.length, 40);
  assert.equal(independent.release.version, release.version);
  assert.equal(independent.notesBusy, false);
  assert.equal(independent.releaseBusy, false);
  releaseWait = notesWait = null;

  const cached = overview.context.snapshot;
  visible = false; overview.refresh(cx);
  assert.equal(overview.context.snapshot, cached);
  assert.deepEqual(calls, []);
  snapshot.title = 'Refreshed Captain';
  visible = true; overview.refresh(cx); renderOverview();
  assert.ok(!labels.includes('The Black Pearl') && !labels.includes('Fix the mast'));
  assert.ok(nodes.has('crew-skeleton:0'));
  assert.ok(!clicks.has('crew-overview:["Will","w1"]')); // Cached report is inert until the binding is checked.
  await settle(); renderOverview();
  assert.deepEqual(calls.splice(0), ['snapshot']); // Don't wait for the normal poll interval when reopening.
  assert.ok(labels.includes('Refreshed Captain'));
  assert.ok(clicks.has('crew-overview:["Will","w1"]'));
  visible = false; overview.refresh(cx);
  captain.created_ms++;
  snapshot.title = 'The Black Pearl';
  visible = true; overview.refresh(cx); renderOverview();
  assert.ok(!labels.includes('Refreshed Captain') && nodes.has('crew-skeleton:0'));
  await settle(); assert.deepEqual(calls.splice(0), ['snapshot']);
  renderOverview();
  for (const label of ['Deck', 'The Black Pearl', '2 crew', 'Jack', 'Working · 12m', 'Fix the mast',
    'gpt-6-astra', '$1.23', 'gpt-5-mini', '—',
    'Will', 'Done · <1m', 'Background · Read the log', 'What’s new in Captain 0.63.0', 'Clearer reports.']) {
    assert.ok(labels.includes(label), label);
  }
  assert.equal(backgrounds[0], palette.ansi6);
  const assertPassive = child => {
    if (typeof child === 'string') return;
    for (const action of ['role', 'accessibility_label', 'on_click', 'cursor_pointer', 'hover']) {
      assert.ok(!(action in child.styles), action);
    }
    child.children.forEach(assertPassive);
  };
  for (const [name, incarnation, action, icon] of [
    ['Jack', 'j1', 'terminal', 'terminal'], ['Will', 'w1', 'report', 'file-text'],
  ]) {
    const id = `crew-overview:${JSON.stringify([name, incarnation])}`;
    const row = nodes.get(id), indicator = row.children.at(-1);
    assert.deepEqual(row.styles.role, ['button']);
    assert.deepEqual(row.styles.accessibility_label, [`Open ${name}’s ${action}`]);
    assert.ok(clicks.has(id));
    row.children.forEach(assertPassive);
    assert.deepEqual(indicator.styles.icon, [`mods/workspace-chrome/${icon}.svg`]);
    assert.deepEqual(indicator.styles.text_color, [look.muted]);
    for (const chrome of ['tooltip', 'rounded', 'border', 'bg']) assert.ok(!(chrome in indicator.styles));
  }
  assert.ok(!labels.includes('Terminal') && !labels.includes('Report'));
  job.cost_usd = 0; await poll(); renderOverview();
  assert.ok(labels.includes('$0.00') && !labels.includes('—'));
  job.cost_usd = null;
  assert.ok('border_b' in nodes.get('crew-row-body:Jack').styles);
  assert.ok(!('border_b' in nodes.get('crew-row-body:Will').styles));
  snapshot.background = [];
  await poll(); renderOverview();
  const single = nodes.get('crew-overview-card');
  assert.deepEqual(single.styles.h, [58]); // One 56px row plus the card borders, not all remaining height.
  assert.deepEqual(single.styles.flex_grow, [0]);
  assert.deepEqual(single.styles.flex_shrink, [1]); // Available-height cap still allows internal scrolling.
  assert.ok(!('flex_1' in single.styles));
  assert.ok(!('border_b' in nodes.get('crew-row-body:Jack').styles));
  assertPinnedRelease();
  assert.equal(nodes.get('crew-overview').children.at(-2), single); // Only the margin fills the spare height.
  const oldClick = clicks.get('crew-overview:["Jack","j1"]');
  inventory = [captain]; renderOverview();
  assert.ok(!labels.includes('Jack') && labels.includes('0 crew') && nodes.has('crew-empty'));
  assert.ok(!nodes.has('crew-overview-card')); assertPinnedRelease();
  oldClick(null, cx); await settle();
  assert.equal(shared(INLINE) ?? null, null); // A captured click cannot open a departed row.
  inventory = [captain, {...jack, labels: {...jack.labels, 'captain.incarnation': 'j2'}}];
  renderOverview();
  assert.ok(!labels.includes('Fix the mast') && labels.includes('1 crew'));
  assert.ok(nodes.has('crew-skeleton:0')); // New incarnation waits for its own snapshot.
  snapshot.crew = [{...crew, incarnation_id: 'j2', text: 'Replacement task'}];
  await poll(); renderOverview();
  assert.ok(labels.includes('Replacement task') && !labels.includes('Fix the mast'));
  inventory.push({...jack, address: 'new', labels: {...jack.labels, 'captain.crew': 'Gibbs'}});
  renderOverview();
  assert.ok(labels.includes('2 crew') && nodes.has('crew-skeleton:0')); // Addition beats snapshot polling.
  inventory = [captain, jack]; snapshot.crew = [crew];
  await poll(); renderOverview();
  const states = [
    ['oldest', 'done', 900], ['idle', 'idle', 240], ['working', 'working', 720],
    ['needs', 'asked', 180], ['failed', 'failed', 300], ['newest', 'done', 60],
    ['running', 'running', 120], ['grant', 'grant', 60], ['older', 'done', 540],
    ['recent', 'done', 420], ['error', 'error', 100], ['idle2', 'idle', 300],
  ];
  snapshot.crew = states.map(([name, state, age_s]) => ({...crew, name, terminal_id: name, incarnation_id: name, state, age_s}));
  inventory = [captain, ...states.map(([name]) => ({...jack, address: name,
    labels: {...jack.labels, 'captain.crew': name, 'captain.incarnation': name}}))];
  snapshot.background = [];
  await poll(); renderOverview();
  const rowNames = () => [...nodes.keys()].filter(id => id.startsWith('crew-overview:'))
    .map(id => JSON.parse(id.slice('crew-overview:'.length))[0]);
  assert.deepEqual(rowNames(), ['needs', 'grant', 'failed', 'error', 'working', 'running', 'idle', 'idle2', 'newest', 'recent']);
  assert.ok(labels.includes('12 crew') && labels.includes('2 more completed'));
  assert.deepEqual(snapshot.crew.map(row => row.name), states.map(row => row[0])); // Sorting never mutates the snapshot.
  const root = nodes.get('crew-overview'), card = nodes.get('crew-overview-card');
  assertPinnedRelease();
  assert.ok('overflow_hidden' in root.styles && !('overflow_y_scroll' in root.styles));
  assert.ok(!('flex_1' in card.styles) && 'overflow_y_scroll' in card.styles);
  assert.deepEqual(card.styles.h, [610]);
  assert.deepEqual(card.styles.flex_grow, [0]);
  assert.deepEqual(card.styles.flex_shrink, [1]);
  assert.deepEqual(card.styles.min_h, [0]);
  for (const name of rowNames()) {
    const row = nodes.get(`crew-overview:${JSON.stringify([name, name])}`);
    assert.deepEqual(row.styles.h, [56]); assert.ok('flex_none' in row.styles);
    assert.ok(card.children.includes(row));
  }
  for (const id of ['crew-overview-header', 'crew-release']) {
    assert.ok(root.children.includes(nodes.get(id)) && !card.children.includes(nodes.get(id)));
    assert.ok('flex_none' in nodes.get(id).styles); // Header and release are outside the scrolling card.
  }
  clicks.get('crew-completed-toggle')(null, cx); renderOverview();
  assert.deepEqual(rowNames().slice(-4), ['newest', 'recent', 'older', 'oldest']);
  assert.ok(labels.includes('Show fewer completed'));
  await poll(); renderOverview(); assert.equal(rowNames().length, 12); // Polling preserves the fold.
  clicks.get('crew-completed-toggle')(null, cx); renderOverview(); assert.equal(rowNames().length, 10);
  assert.deepEqual(orderedCrew([{state: 'done', age_s: null}, {state: 'done', age_s: 0}]).map(r => r.age_s), [0, null]);
  snapshot.crew = [crew]; snapshot.background = [job];
  inventory = [captain, jack];
  await poll(); renderOverview(); calls.length = 0;
  assert.ok(!clicks.has('crew-completed-toggle')); // No disclosure when at most two completions exist.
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
  const mark = () => nodes.get('crew-overview-header').children[0].children[0];
  setShared('space.colors', {space: 'ansi4'});
  renderOverview();
  assert.deepEqual(mark().styles.size, [7]);
  assert.deepEqual(mark().children, []);
  spaceMarks = 'letter'; renderOverview();
  assert.deepEqual(mark().styles.size, [18]);
  assert.deepEqual(mark().styles.bg, ['#3f74d9']);
  assert.deepEqual(mark().styles.text_color, ['#ffffff']);
  assert.deepEqual(mark().children, ['D']);
  setShared('space.colors', {space: '#ffffff'});
  space.name = '👩🏽‍💻 Deck'; renderOverview();
  assert.deepEqual(mark().styles.text_color, ['#1b1b1b']);
  assert.deepEqual(mark().children, ['👩🏽‍💻']);
  space.name = 'Deck'; spaceMarks = 'dot';
  release.notes = '# Fixed\\n' + '- More release notes.\\n'.repeat(60);
  await poll(); renderOverview(); calls.length = 0;
  clicks.get('crew-release-toggle')(null, cx); renderOverview();
  assertPinnedRelease();
  assert.deepEqual(renderedMarkdown, [release.notes]);
  const footer = nodes.get('crew-release').styles, notes = nodes.get('crew-release-body').styles;
  assert.ok(!('flex_none' in footer));
  assert.deepEqual(notes.max_h, [260]);
  assert.ok(!('h' in notes)); // Short notes use their natural height.
  for (const styles of [footer, notes]) {
    assert.deepEqual(styles.flex_shrink, [1]);
    assert.deepEqual(styles.min_h, [0]);
  }
  assert.ok('flex_none' in nodes.get('crew-release-toggle').styles);
  assert.ok('overflow_y_scrollbar' in notes);
  assert.deepEqual(notes.mode, ['always']);
  clicks.get('crew-release-toggle')(null, cx); renderOverview();
  assertPinnedRelease();
  assert.ok(!nodes.has('crew-release-body'));
  clicks.get('crew-overview:["Will","w1"]')(null, cx);
  assert.equal(shared(SELECTED).crew, 'Will');
  assert.equal(shared(SELECTED).view, 'report');
  assert.deepEqual(actions.splice(0), [
    ['layout.select', {stack: 'panel-body', child: 'captain'}], ['layout.show', {id: 'panel'}]]);
  const avatar = new CrewNavigation(() => true, () => true);
  avatar.activate({address: 'captain', space: 'space'}, overview.context, job, cx);
  assert.equal(shared(SELECTED), null);
  assert.deepEqual(actions.splice(0), [['layout.select', {stack: 'panel-body', child: 'captain'}]]);
  assert.equal(panel.hidden, false);
  clicks.get('crew-overview:["Jack","j1"]')(null, cx); await settle();
  assert.deepEqual(calls.splice(0), ['terminal']);
  assert.equal(shared(INLINE).terminal, 'jack');
  assert.deepEqual(actions.pop(), ['agent.focus', {terminal: 'jack'}]);
  avatar.activate({address: 'captain', space: 'space'}, overview.context, crew, cx);
  assert.equal(shared(INLINE), null);
  assert.equal(panel.hidden, false);
  fail = true; release = {version: '0.64.0', notes: 4};
  await poll(); renderOverview();
  assert.ok(labels.includes('Stale · Captain data unavailable'));
  assert.ok(labels.includes('Jack'));
  assert.ok(!clicks.has('crew-overview:["Jack","j1"]'));
  assert.ok(!clicks.has('crew-release-toggle'));
  fail = false; inventory.push(other);
  await poll(); assert.equal(overview.context.binding.address, 'captain'); // Registry disambiguates live labels.
  const beforeHidden = overview.context.snapshot;
  snapshot.title = 'Hidden response'; dropVisibility = true;
  await poll();
  const hiddenCalls = calls.length;
  await poll();
  assert.equal(calls.length, hiddenCalls);
  assert.equal(overview.context.snapshot, beforeHidden); // A hidden response cannot replace the cache.
  dropVisibility = false; active = 'other'; visible = true;
  release = {version: '0.64.0', notes: null};
  const before = calls.length;
  await poll(); renderOverview();
  assert.equal(calls.length, before);
  assert.ok(nodes.has('crew-empty') && !labels.includes('Crew unavailable.') && !labels.includes('Jack'));
  assert.ok(!nodes.has('crew-overview-card'));
  assertPinnedRelease();

  active = 'space'; inventory = [captain]; snapshot.crew = []; snapshot.background = [];
  await poll(); renderOverview();
  const note = () => shippedNotes.find(entry => labels.includes(entry.title));
  assert.ok(nodes.has('crew-empty') && labels.includes(note().body));
  assert.ok(labels.includes('0 crew'));
  assertPinnedRelease();
  assert.ok('flex_1' in nodes.get('crew-empty').styles && 'min_h' in nodes.get('crew-empty').styles);
  assert.deepEqual(nodes.get('crew-empty-note').styles.max_w, [318]);
  assert.ok(!nodes.has('crew-overview-card'));
  const tipButton = 'crew-next-tip';
  const {styles: button} = nodes.get(tipButton);
  assert.deepEqual(button.role, ['button']);
  assert.deepEqual(button.accessibility_label, ['Next tip']);
  assert.equal(calls.filter(kind => kind === 'note').length, 0);
  // Native notify schedules another render; rendering must never consume or notify.
  repaint = () => { overview.refresh(cx); renderOverview(); };
  const first = note(), seen = new Set();
  for (let i = 0; i < shippedNotes.length; i++) {
    const previous = note();
    seen.add(previous);
    assert.ok(labels.includes(previous.kind === 'tip' ? 'Captain tip' : previous.topic));
    let notified = false;
    const takes = calls.filter(kind => kind === 'note').length;
    clicks.get(tipButton)(null, {...cx, notify() { notified = true; }});
    assert.ok(notified);
    await settle(); renderOverview();
    assert.equal(calls.filter(kind => kind === 'note').length, takes + 1);
    assert.notEqual(note(), previous);
    assert.ok(labels.includes(note().body));
  }
  assert.equal(seen.size, shippedNotes.length);
  assert.equal(note(), first); // Each entry appears once before wraparound.
  const takesBeforePoll = calls.filter(kind => kind === 'note').length;
  await poll(); renderOverview(); await settle();
  assert.equal(calls.filter(kind => kind === 'note').length, takesBeforePoll);
  assert.equal(note(), first); // Polls and paints do not rotate.
  assertPinnedRelease();
  const reopen = async () => {
    visible = false; overview.refresh(cx);
    visible = true; overview.refresh(cx); await settle(); renderOverview();
  };
  await reopen();
  const beforeBusy = note();
  assert.equal(beforeBusy, first);
  snapshot.background = [job];
  for (let i = 1; i < shippedNotes.length; i++) await reopen();
  assert.ok(labels.includes('Will') && !nodes.has('crew-empty') && !clicks.has(tipButton));
  snapshot.background = []; await reopen();
  assert.equal(note(), beforeBusy); // Re-entering an empty view never consumes or rotates.
  assert.equal(calls.filter(kind => kind === 'note').length, takesBeforePoll);
  const painted = notifications;
  for (let i = 0; i < 100; i++) renderOverview();
  assert.equal(notifications, painted);
  assert.equal(calls.filter(kind => kind === 'note').length, takesBeforePoll);
  fail = true; await poll(); renderOverview();
  assert.ok(labels.includes('Crew unavailable.') && !nodes.has('crew-empty')); // Cached empty is not a successful read.
  visible = false; overview.refresh(cx); visible = true;
  await poll(); renderOverview();
  assert.ok(labels.includes('Crew unavailable.') && !nodes.has('crew-empty')); // Cold failure stays distinct too.
  fail = false; await poll(); renderOverview(); assert.ok(nodes.has('crew-empty'));
  const beforeSwitch = note();
  active = 'other'; await poll(); renderOverview();
  assert.ok(nodes.has('crew-empty') && note() === beforeSwitch); // Space switches do not consume.
  assertPinnedRelease();
  notesPayload = JSON.stringify([first]);
  const singleTip = new CrewOverview(() => visible, () => true);
  singleTip.refresh(cx); await settle();
  labels.length = 0; clicks.clear(); singleTip.render(look);
  assert.equal(note(), first);
  assert.ok(!clicks.has(tipButton)); // No control when there is no alternative.
  overview.notes = []; overview.currentNote = null; renderOverview();
  assert.ok(labels.includes('No crew.') && !labels.includes('Crew unavailable.') && !clicks.has(tipButton));
  // Generated notes use plain children, not the release Markdown renderer.
  active = 'space'; notesPayload = JSON.stringify(shippedNotes); overview.notes = shippedNotes;
  overview.currentNote = first;
  const generated = poolResponses[0].note;
  noteResponse = poolResponses[0];
  assert.ok(generatedNote(generated));
  const takesBeforeVisit = calls.filter(kind => kind === 'note').length;
  await poll(); renderOverview(); await settle(); renderOverview();
  assert.equal(calls.filter(kind => kind === 'note').length, takesBeforeVisit);
  let releaseGenerated;
  noteWait = new Promise(resolve => { releaseGenerated = resolve; });
  const paints = [];
  repaint = () => {
    overview.refresh(cx); renderOverview();
    paints.push(note()?.title ?? (labels.includes(generated.title) ? generated.title : null));
  };
  const once = clicks.get(tipButton);
  once(null, cx); once(null, cx); // A retained click handler cannot dispatch twice.
  assert.equal(note(), first); // No bundled flash while the generated reply is pending.
  assert.deepEqual(paints, [first.title]);
  releaseGenerated(poolResponses[0]); await settle();
  noteWait = null;
  repaint = () => { overview.refresh(cx); renderOverview(); };
  once(null, cx); // Nor after its first request completes.
  assert.equal(calls.filter(kind => kind === 'note').length, takesBeforeVisit + 1);
  assert.deepEqual(paints, [first.title, generated.title]);
  assert.ok(labels.includes(generated.title) && labels.includes(generated.body));
  assert.ok(!renderedMarkdown.includes(generated.body));
  await poll(); renderOverview();
  assert.equal(calls.filter(kind => kind === 'note').length, takesBeforeVisit + 1);
  clicks.get(tipButton)(null, cx); await settle(); renderOverview();
  assert.equal(note(), shippedNotes[1]); // A generated success did not advance the bundled rotation.
  for (const response of [poolResponses[1],
    {source: 'generated', note: {...generated, title: '<script>'}},
    {source: 'generated', note: {...generated, body: 'x'.repeat(160)}},
    {source: 'generated', note: null}]) {
    const previous = overview.currentNote;
    noteResponse = response;
    clicks.get(tipButton)(null, cx);
    assert.equal(overview.currentNote, previous);
    await settle(); renderOverview();
    assert.ok(shippedNotes.includes(overview.currentNote));
    assert.notEqual(overview.currentNote.title, previous.title);
  }
  fail = true;
  const previousOffline = overview.currentNote;
  clicks.get(tipButton)(null, cx);
  assert.equal(overview.currentNote, previousOffline);
  await settle(); renderOverview();
  assert.ok(shippedNotes.includes(overview.currentNote) && overview.currentNote !== previousOffline);
  fail = false;
  const onlyNote = overview.currentNote;
  overview.notes = [onlyNote];
  clicks.get(tipButton)(null, cx); await settle(); renderOverview();
  assert.equal(overview.currentNote, onlyNote); // No different fallback is available.
  overview.notes = shippedNotes;
  let releaseNote;
  noteWait = new Promise(resolve => { releaseNote = resolve; });
  const takesBeforePending = calls.filter(kind => kind === 'note').length;
  clicks.get(tipButton)(null, cx);
  for (let i = 0; i < 100; i++) {
    renderOverview();
    clicks.get(tipButton)(null, cx); // New paints cannot bypass the in-flight guard.
  }
  assert.equal(calls.filter(kind => kind === 'note').length, takesBeforePending + 1);
  const late = settle();
  active = 'other'; await poll(); renderOverview();
  const otherNote = overview.currentNote;
  releaseNote({source: 'generated', note: generated}); await late; renderOverview();
  assert.equal(overview.currentNote, otherNote); // A late response cannot cross spaces/visits.
  noteWait = null; repaint = null;
  for (const invalid of [null, '{}', 'broken', '[null, {"kind":"tip","title":""}]']) {
    notesPayload = invalid;
    assert.deepEqual(await emptyNotes(), []);
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
        )
        result = app_panel.processes.capture(self.home, ["node", "-e", script], timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
