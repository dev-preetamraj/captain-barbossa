"""Desktop crew reports, terminal headers, and Back to the overview."""

import shutil
import tempfile
import unittest
from pathlib import Path

from captain_barbossa.workspace import app_panel


class AppCrewViewsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()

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
let part = 'terminal-head';
const props = () => ({part}), checking = () => false;
const window = () => ({visible: true});
let deliverCommand;
const nextCommand = () => new Promise(resolve => {deliverCommand = resolve;});
const InputState = {new() {return {on() {}, set_value() {}, value() {return '';}};}};
const theme = () => ({selection: '#abc123'});
let picked = {space: 'space', session: 'session', crew: 'Elizabeth',
  incarnation: 'i1', view: 'report'};
let inline;
// Herdr serializes shared state across separate mod instances; reads are fresh objects.
const copy = value => value == null ? value : JSON.parse(JSON.stringify(value));
const otherShared = new Map();
const shared = key => copy(key === 'captain.inline' ? inline : key === 'captain.selected' ? picked : otherShared.get(key));
const setShared = (key, value) => {
  if (key === 'captain.inline') inline = copy(value);
  else if (key === 'captain.selected') picked = copy(value);
  else otherShared.set(key, copy(value));
};
const spaces = () => [{id: 'space', active: true, machine: null}];
const panes = () => [];
const focused = () => ({space: 'space', agent: 'elizabeth'});
const layout = () => ({id: 'root', children: [{id: 'crew-live', hidden: !inline}, {id: 'crew-detail', hidden: Boolean(inline)}]});
const actions = [], run = (...args) => actions.push(args);
const headerText = [], controls = [], clicks = new Map(), accessible = new Map();
const div = () => {
  let id;
  const element = new Proxy({}, {get: (_target, method) => (...args) => {
    if (method === 'when' && args[0]) args[1](element);
    if (method === 'id') id = args[0];
    if (method === 'accessibility_label') accessible.set(id, args[0]);
    if (method === 'on_click') { controls.push(args[0]); clicks.set(id, args[0]); }
    if (method === 'child' && typeof args[0] === 'string') headerText.push(args[0]);
    return element;
  }});
  return element;
};
const h_flex = div, v_flex = div, svg = div;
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
const snapshot = {captain_terminal_id: 'captain', crew: [],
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
  assert.ok(['snapshot', 'report'].includes(kind), kind);
  const data = kind === 'snapshot' ? snapshot : {name: 'Elizabeth', incarnation_id: 'i1', text: reportText};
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
  crew.overview = {refresh() {}, render() {return div().child('Overview');}};
  crew.search = {set_value(value) {query = value;}, value() {return query;}};
  const refresh = async () => {
    if (crew.context) crew.context.due = 0;
    crew.refresh(cx);
    await pending;
    return calls.splice(0);
  };
  assert.deepEqual(await refresh(), ['snapshot', 'report']);
  assert.equal(crew.context.extra.text, 'Background result');
  const savedSelection = picked;
  picked = {...savedSelection, view: 'detail'}; // A selection left by a previous mod build.
  crew.render(cx);
  assert.deepEqual(headerText.splice(0), ['Overview']);
  assert.deepEqual(calls, []);
  assert.equal(picked, null);
  picked = savedSelection;
  snapshot.captain_terminal_id = 'different';
  assert.deepEqual(await refresh(), ['snapshot']);
  assert.equal(crew.context.snapshot, null);
  assert.equal(picked, null);
  picked = savedSelection;
  snapshot.captain_terminal_id = 'captain';
  race = () => { captain.created_ms++; };
  assert.deepEqual(await refresh(), ['snapshot', 'report']);
  assert.equal(crew.context.snapshot, null);
  assert.equal(crew.context.extra, null);
  race = null;
  all.push({...captain, address: 'duplicate'});
  const beforeAmbiguous = picked;
  assert.deepEqual(await refresh(), []);
  assert.equal(picked, null); // A lost binding returns to the overview.
  picked = beforeAmbiguous;
  all = [];
  registry = {space: {session: 'session', project: '/project', generation: 'g1', ended: false, argv}};
  assert.deepEqual(await refresh(), ['snapshot', 'report']);
  assert.equal(crew.context.extra.text, 'Background result');
  picked.captainTitle = 'Rollout';
  reportText = 'Still running; no report yet.';
  assert.deepEqual(await refresh(), ['snapshot', 'report']);
  crew.render(cx);
  assert.deepEqual(headerText.splice(0), ['Elizabeth | Rollout', reportText]);
  const savedReport = picked, reportBack = clicks.get('crew-overview-back');
  assert.equal(accessible.get('crew-overview-back'), 'Back to Crew overview');
  assert.deepEqual(controls.splice(0), [reportBack]);
  assert.equal(markdown.length, 0);
  picked = {...picked, incarnation: 'replacement'};
  reportBack(null, cx);
  assert.equal(picked.incarnation, 'replacement'); assert.equal(picked.view, 'report');
  picked = savedReport;
  reportBack(null, cx);
  assert.equal(picked, null);
  crew.render(cx); assert.ok(headerText.includes('Overview'));
  assert.deepEqual(actions, []); // Back stays on Crew; it does not restore Files/Changes.
  picked = savedReport;
  await refresh();
  headerText.length = controls.length = 0;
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
    assert.equal(controls.length, 2);
    controls.length = 0;
    return clicks.get('crew-find-next');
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
    'captain.incarnation': 'i1', 'captain.session': 'session', 'captain.project': '/project'}};
  const pickedTerminal = {terminal: 'elizabeth', captain: 'captain', space: 'space', session: 'session', project: '/project',
    name: 'Elizabeth', incarnation: 'i1', pid: 2, created_ms: 2};
  all = [captain, terminal];
  inline = {...pickedTerminal, captainTitle: 'Rollout', previousPanel: {hidden: true, active: 'changes'}};
  const header = new Crew(), timers = [];
  header.init(undefined, {timer: {every(ms, fn) {timers.push([ms, fn]);}}});
  assert.equal(header.terminalHead, true); // Layout props come from herdr.props(), not init.
  assert.equal(timers[0][0], 250);
  header.render({});
  assert.deepEqual(headerText.splice(0), ['Elizabeth | Rollout']);
  assert.equal(accessible.get('crew-overview-back'), 'Back to Crew overview');
  const oldInline = inline, inlineBack = clicks.get('crew-overview-back');
  assert.deepEqual(controls.splice(0), [inlineBack]);
  assert.notEqual(shared(INLINE), shared(INLINE)); // Separate header VM receives serialized values.
  inline = {...inline, incarnation: 'replacement'};
  inlineBack(null, cx);
  assert.equal(inline.incarnation, 'replacement'); assert.deepEqual(actions, []);
  inline = oldInline;
  inlineBack(null, cx);
  assert.equal(inline, null); assert.equal(picked, null);
  assert.deepEqual(actions.splice(0), [['layout.hide', {id: 'crew-live'}], ['layout.show', {id: 'crew-detail'}]]);
  crew.render(cx); assert.ok(headerText.includes('Overview'));
  headerText.length = controls.length = 0;
  inline = oldInline;
  terminal.created_ms++;
  header.render({});
  assert.deepEqual(headerText, []); // A replacement terminal does not get a title.
  timers[0][1]();
  assert.deepEqual(actions, [['layout.hide', {id: 'crew-live'}], ['layout.show', {id: 'crew-detail'}]]);
  assert.equal(inline, null);
  part = null;
  const listener = new Crew(), delivered = [], listenerTimers = [];
  const originalRequest = CrewNavigation.prototype.request;
  CrewNavigation.prototype.request = async command => delivered.push(command);
  listener.init(undefined, {notify() {}, timer: {every(ms, fn) {listenerTimers.push([ms, fn]);}},
    spawn(fn) {void fn({notify() {}});}});
  deliverCommand('focus/request');
  await Promise.resolve(); await Promise.resolve();
  assert.deepEqual(delivered, ['focus/request']);
  CrewNavigation.prototype.request = originalRequest;
  assert.equal(listenerTimers[0][0], 350);
  assert.equal(listener.visible(), false);
  assert.equal(listener.navigation.canNavigate(), true); // Hidden panel still receives CLI requests.
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
        )
        result = app_panel.processes.capture(self.home, ["node", "-e", script], timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
