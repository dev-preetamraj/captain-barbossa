import { div } from "gpui-kit";
import { appHome, exec, focused, layout, layoutOptions, panes, readTextFile, run, setShared, shared, terminals } from "herdr";

export const INLINE = "captain.inline";
export const SELECTED = "captain.selected";
const NAVIGATION = "captain.navigation";
const validArgv = argv => Array.isArray(argv) && argv.every(arg => typeof arg === "string") && argv[0]?.startsWith("/");

const hexColor = value => typeof value === "string" && /^#(?:[0-9a-f]{3}|[0-9a-f]{6}|[0-9a-f]{8})(?![\s\S])/i.test(value);

function resolveColor(theme, value) {
  if (hexColor(value)) return value;
  if (typeof value !== "string") return null;
  return [theme?.[value], theme?.colors?.[value]].find(hexColor) ?? null;
}

// Match the letter palette and leading emoji in Herdr's sheet-side Spaces list.
const LETTER_COLORS = {ansi6: "#1b8a7e", ansi3: "#c8653a", ansi4: "#3f74d9", ansi5: "#7461e0", ansi2: "#2f8f55", ansi1: "#c24f84"};
const LEADING_EMOJI = /^(?:[#*0-9]\uFE0F?\u20E3|\p{Regional_Indicator}{2}|(?:\p{Emoji_Presentation}|(?=[\u{1F000}-\u{1FFFF}])\p{Extended_Pictographic}|\p{Extended_Pictographic}(?=\uFE0F)|\p{Emoji_Modifier_Base}(?=\p{Emoji_Modifier}))\uFE0F?[\p{Emoji_Modifier}\u{E0020}-\u{E007F}]*(?:\u200D\p{Extended_Pictographic}\uFE0F?\p{Emoji_Modifier}?)*)(?![\p{Grapheme_Extend}\p{Emoji_Modifier}\u200D])/u;

function markForeground(fill) {
  if (!/^#[0-9a-f]{6}$/i.test(fill) || Object.values(LETTER_COLORS).includes(fill)) return "#ffffff";
  const [r, g, b] = [1, 3, 5].map(i => parseInt(fill.slice(i, i + 2), 16) / 255)
    .map(c => c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4);
  return 0.2126 * r + 0.7152 * g + 0.0722 * b > 0.18 ? "#1b1b1b" : "#ffffff";
}

export function spaceMark(theme, space) {
  const saved = shared("space.colors")?.[space?.id];
  const fill = resolveColor(theme, saved) ?? resolveColor(theme, space?.color)
    ?? resolveColor(theme, "ansi6") ?? "#8dcec6";
  if (layoutOptions().space_marks !== "letter") return div().size(7).flex_none().rounded(2).bg(fill);
  const color = saved ?? space?.color ?? "ansi6";
  const strong = typeof color === "string" && Object.hasOwn(LETTER_COLORS, color) ? LETTER_COLORS[color] : fill;
  const name = space?.name ?? "";
  return div().flex().size(18).flex_none().rounded(5).bg(strong).items_center().justify_center()
    .text_size(10.5).font_bold().text_color(markForeground(strong))
    .child(LEADING_EMOJI.exec(name)?.[0] ?? ([...name][0]?.toUpperCase() ?? "?"));
}

export function captainTerminals(space, all = terminals()) {
  return all.filter(k => k.address && !k.address.includes("/") && k.state === "live"
    && k.labels?.["herdr.space"] === space && k.labels?.["captain.session"]);
}

// A terminal and its labels can outlive the command inside it.
export function liveCaptains(space, allPanes = panes()) {
  if (!space || space.machine !== null) return [];
  return captainTerminals(space.id).filter(k => !k.labels["captain.crew"]
    && space.tabs.some(tab => tab.id === k.labels["herdr.tab"])
    && allPanes.some(p => p.terminal === k.address && p.tab === k.labels["herdr.tab"] && p.program?.agent));
}

export class PanelBinding {
  constructor(cx, active) {
    this.active = active;
    cx.timer.every(1500, cx => this.current(cx, true));
  }

  // Herdr restores the saved panel only on a space change. A binding can
  // arrive later (including at launch), or end without a space change.
  sync(tabs, space, now, stored, available, cx) {
    const returning = available && !this.available && stored === "captain";
    this.available = available;
    if (tabs.space !== undefined && tabs.space !== space.id) return false;
    if (!available && now === "captain") {
      tabs.space = space.id;
      if (!tabs.pending || tabs.pending.want === "captain") {
        tabs.savePanel(space.id, now);
        tabs.showPanel(null, cx);
      }
      return true;
    }
    // The registry read can finish before Herdr publishes the queued hide.
    if (returning && tabs.space === space.id && !tabs.pending?.want
        && (now === null || tabs.pending?.want === null)) {
      tabs.showPanel("captain", cx);
      return true;
    }
    return false;
  }

  current(cx, poll = false) {
    const space = this.active(), candidates = liveCaptains(space);
    const key = candidates.length && JSON.stringify([space.id, ...candidates.map(k =>
      [k.address, k.pid, k.created_ms, k.labels["captain.session"], k.labels["captain.project"]])]);
    if (key !== this.visit?.key) this.visit = {key};
    const visit = this.visit;
    if (key && !visit.busy && (poll || visit.session === undefined)) {
      visit.busy = true;
      cx.spawn(async cx => {
        const binding = await bindingFor(space.id).catch(() => null);
        if (visit !== this.visit) return;
        visit.busy = false;
        const matches = binding && !binding.ended && candidates.filter(k =>
          k.labels["captain.session"] === binding.session && k.labels["captain.project"] === binding.project);
        const session = matches?.length === 1 ? binding.session : null;
        if (session !== visit.session) { visit.session = session; cx.notify(); }
      });
    }
    return visit.session;
  }
}

export function crewPresent(row, space, session, project, all = terminals()) {
  if (row.execution === "background") return true;
  return all.some(k => k.address === row.terminal_id && !k.address.includes("/")
    && ["live", "finished"].includes(k.state) && k.labels?.["captain.space"] === space
    && k.labels["captain.session"] === session && k.labels["captain.project"] === project
    && k.labels["captain.incarnation"] === row.incarnation_id
    && k.labels["captain.crew"]?.toLowerCase?.() === row.name.toLowerCase());
}

export async function bindingFor(space, address = null) {
  if (address) {
    const matches = captainTerminals(space).filter(k => k.address === address);
    if (matches.length !== 1) return null;
    const [terminal] = matches;
    const raw = await readTextFile(`${appHome()}/data/captain-crew/captain.json`);
    const config = raw === null ? null : JSON.parse(raw);
    const project = terminal.labels["captain.project"], session = terminal.labels["captain.session"];
    if (typeof session !== "string" || !project?.startsWith?.("/") || !validArgv(config?.argv)) {
      throw new Error("Invalid Captain labels");
    }
    return {session, project, argv: config.argv, address, generation: [terminal.pid, terminal.created_ms]};
  }
  const raw = await readTextFile(`${appHome()}/data/captain-crew/sessions.json`);
  const registry = raw === null ? {} : JSON.parse(raw);
  if (!registry || typeof registry !== "object" || Array.isArray(registry)) throw new Error("Invalid session registry");
  const binding = Object.hasOwn(registry, space) ? registry[space] : null;
  if (!binding) return null;
  if (!binding.project?.startsWith?.("/") || typeof binding.session !== "string" || !binding.session
      || typeof binding.generation !== "string" || !binding.generation || typeof binding.ended !== "boolean"
      || !validArgv(binding.argv)) throw new Error("Invalid Captain binding");
  return binding;
}

export const bindingKey = b => b && JSON.stringify([b.address, b.session, b.project, b.generation, b.ended, b.argv]);

export async function panelData(binding, kind, args = []) {
  const [program, ...prefix] = binding.argv;
  const result = await exec(program, [...prefix, "--session", binding.session, "panel-data", kind, ...args], {
    cwd: binding.project, timeout: 15000,
  });
  const envelope = JSON.parse(result.stdout);
  if (result.code !== 0 || envelope?.schema_version !== 1 || envelope.kind !== kind || envelope.session_id !== binding.session
      || envelope.project_path !== binding.project || envelope.ok !== true || !envelope.data) throw new Error("Captain data unavailable");
  if (kind === "snapshot" && (!Array.isArray(envelope.data.crew) || !Array.isArray(envelope.data.background))) {
    throw new Error("Invalid snapshot");
  }
  return envelope.data;
}

export function node(root, id) {
  if (root?.id === id) return root;
  for (const child of root?.children ?? []) {
    const found = node(child, id);
    if (found) return found;
  }
  return null;
}

export function paneLess(target) {
  if (!target?.terminal || target.terminal.includes("/") || target.terminal === target.captain
      || !target.project || !target.session || !target.incarnation
      || !Number.isInteger(target.pid) || !Number.isFinite(target.created_ms)) return false;
  const all = terminals();
  const matches = all.filter(k => k.address === target.terminal);
  if (matches.length !== 1 || !all.some(k => k.address === target.captain && k.state === "live"
      && k.labels?.["herdr.space"] === target.space && k.labels?.["captain.session"] === target.session
      && k.labels?.["captain.project"] === target.project)) return false;
  const [terminal] = matches;
  const labels = terminal.labels ?? {};
  return terminal.state === "live" && terminal.pid === target.pid && terminal.created_ms === target.created_ms
    && labels["captain.project"] === target.project && labels["captain.space"] === target.space
    && labels["captain.session"] === target.session && labels["captain.incarnation"] === target.incarnation
    && labels["captain.crew"]?.toLowerCase?.() === target.name.toLowerCase()
    && !("herdr.space" in labels || "herdr.tab" in labels)
    && !panes().some(pane => pane.terminal === target.terminal);
}

export function inlineCurrent(target) {
  const focus = focused();
  return Boolean(target && focus?.space === target.space && focus.agent === target.terminal && paneLess(target));
}

export function crewOverview() {
  const navigation = shared(NAVIGATION);
  setShared(NAVIGATION, {epoch: (navigation?.epoch ?? 0) + 1});
  hideInline();
  hideReport();
}

export function reconcileInline() {
  const inline = shared(INLINE), selected = shared(SELECTED), space = focused()?.space;
  if ((inline && inline.space !== space) || (selected && (selected.space !== space || selected.view !== "report"))) {
    crewOverview();
    return;
  }
  const live = node(layout(), "crew-live");
  if (inline && !paneLess(inline)) crewOverview();
  else if (live && !live.hidden && !inlineCurrent(inline)) hideInline(true);
}

export function panelState() {
  const tree = layout(), panel = node(tree, "panel"), body = node(tree, "panel-body"), detail = node(tree, "crew-detail");
  if (!panel || !body || !detail) return null;
  return {hidden: panel.hidden, active: body.active, detailHidden: detail.hidden};
}

export function restorePanel(previous, space) {
  if (!space || focused()?.space !== space) return;
  const active = previous?.active;
  if (active === "captain" || active === "files" || active === "changes") {
    if (previous.detailHidden) run("layout.hide", {id: "crew-detail"});
    run("layout.select", {stack: "panel-body", child: active});
    if (!previous.hidden) return;
  }
  run("layout.hide", {id: "panel"});
}

export function hideReport(restore = false) {
  const selected = shared(SELECTED);
  if (!selected) return;
  setShared(SELECTED, null);
  if (restore) restorePanel(selected.previousPanel, selected.space);
}

export function reconcileReport(snapshot, space, session) {
  const selected = shared(SELECTED);
  if (selected && selected.space === space && selected.session === session
      && selected.captain === snapshot.captain_terminal_id
      && !snapshot.background.some(row => row.name === selected.crew && row.incarnation_id === selected.incarnation)) {
    crewOverview();
  }
  const inline = shared(INLINE);
  if (inline?.space === space && inline.session === session && inline.captain === snapshot.captain_terminal_id
      && !snapshot.crew.some(row => row.name === inline.name && row.incarnation_id === inline.incarnation)) crewOverview();
}

export function hideInline(restore = false) {
  const inline = shared(INLINE);
  const tree = layout();
  const live = node(tree, "crew-live");
  if (live && !live.hidden) run("layout.hide", {id: "crew-live"});
  if (node(tree, "crew-detail")?.hidden) run("layout.show", {id: "crew-detail"});
  if (inline) setShared(INLINE, null);
  if (restore) restorePanel(inline?.previousPanel, inline?.space);
}

function requestedTerminal(request) {
  const matches = terminals().filter(k => k.address === request.terminal && k.state === "live"
    && k.pid === request.pid && k.created_ms === request.created_ms
    && k.labels?.["captain.space"] === request.space && k.labels?.["captain.session"] === request.session
    && k.labels?.["captain.incarnation"] === request.incarnation);
  return matches.length === 1 ? matches[0] : null;
}

export class CrewNavigation {
  constructor(canNavigate, ownsContext, resolveBinding = (a, c) => bindingFor(a.space, c.address)) {
    this.canNavigate = canNavigate;
    this.ownsContext = ownsContext;
    this.resolveBinding = resolveBinding;
  }

  begin(origin = null) {
    const epoch = (shared(NAVIGATION)?.epoch ?? 0) + 1;
    this.checkFocus = null;
    setShared(NAVIGATION, {epoch, origin});
    return epoch;
  }

  verifyFocus(cx) {
    const check = this.checkFocus;
    this.checkFocus = null;
    if (check) { check(); cx.notify(); }
  }

  async request(command, cx) {
    if (!command.startsWith("focus/")) return;
    const epoch = this.begin();
    try {
      const request = JSON.parse(decodeURIComponent(command.slice(6)));
      if (!request || ![request.terminal, request.space, request.session, request.incarnation].every(value =>
        typeof value === "string" && value.length) || !Number.isInteger(request.pid)
          || !Number.isFinite(request.created_ms) || focused()?.space !== request.space) return;
      const terminal = requestedTerminal(request);
      if (!terminal) return;
      const candidates = captainTerminals(request.space).filter(k => k.labels["captain.session"] === request.session
        && k.labels["captain.project"] === terminal.labels["captain.project"]);
      if (candidates.length !== 1) return;
      const a = {address: candidates[0].address, space: request.space};
      const c = {address: a.address, request};
      this.requestContext = c;
      const current = () => this.requestContext === c && shared(NAVIGATION)?.epoch === epoch
        && this.canNavigate() && focused()?.space === a.space && requestedTerminal(request);
      c.binding = await this.resolveBinding(a, c);
      if (!current() || !c.binding || c.binding.ended || c.binding.session !== request.session) return;
      c.snapshot = await panelData(c.binding, "snapshot");
      if (!current()) return;
      const row = c.snapshot.crew.find(row => row.terminal_id === request.terminal
        && row.incarnation_id === request.incarnation);
      if (!row || !this.available(a, c, row)) return;
      // Requests open idempotently; only avatar clicks toggle an already open terminal.
      const origin = this.choose(a, c, row, cx);
      this.focus(a, c, row, cx, origin);
    } catch {
      // Invalid/stale requests never fall back to unverified agent.focus.
    }
  }

  available(a, c, row = null) {
    return this.canNavigate() && this.ownsContext(a, c) && c?.binding && !c.binding.ended && !c.stale
      && c.snapshot?.captain_terminal_id === a.address && (!c.request || requestedTerminal(c.request))
      && (!row || Boolean(row.incarnation_id && crewPresent(row, a.space, c.binding.session, c.binding.project)
        && [...c.snapshot.crew, ...c.snapshot.background].some(saved =>
        saved.name === row.name && saved.incarnation_id === row.incarnation_id)));
  }

  activate(a, c, row, cx) {
    if (!this.available(a, c, row) || (row.execution === "background" && focused()?.space !== a.space)) return;
    const inline = shared(INLINE);
    if (row.execution !== "background" && inline?.captain === a.address && inline.name === row.name
        && inline.incarnation === row.incarnation_id && inlineCurrent(inline)) {
      this.begin();
      hideInline(true);
      cx.notify();
      return;
    }
    const origin = this.choose(a, c, row, cx);
    if (row.execution !== "background") this.focus(a, c, row, cx, origin);
  }

  choose(a, c, row, cx) {
    if (!this.available(a, c, row) || (row.execution === "background" && focused()?.space !== a.space)) return null;
    const selected = shared(SELECTED), inline = shared(INLINE);
    // Carry the first view's return state across crew switches, including pending focus.
    const prior = [selected, inline, shared(NAVIGATION)?.origin].find(view => view?.space === a.space);
    const origin = {space: a.space, previousPanel: prior ? prior.previousPanel : panelState(),
      replacing: prior?.replacing ?? Boolean(prior)};
    this.begin();
    const session = c?.binding?.session;
    const background = row.execution === "background";
    if (background && selected?.view === "report" && selected.space === a.space && selected.captain === a.address && selected.session === session
        && selected.crew === row.name && selected.incarnation === row.incarnation_id) {
      hideReport(true);
    } else {
      hideInline();
      if (background && session && row.incarnation_id) {
        setShared(SELECTED, {space: a.space, captain: a.address, session, crew: row.name,
          incarnation: row.incarnation_id, view: "report", previousPanel: origin.previousPanel,
          captainTitle: c.snapshot?.title || a.title || "Captain"});
        run("layout.select", {stack: "panel-body", child: "captain"});
        run("layout.show", {id: "panel"});
      } else {
        hideReport();
        if (background && origin.replacing) restorePanel(origin.previousPanel, a.space);
      }
    }
    cx.notify();
    return origin;
  }

  focus(a, c, row, cx, origin = null) {
    if (!this.available(a, c, row)) return;
    if (!row) {
      const pending = shared(NAVIGATION)?.origin;
      this.begin();
      hideInline(true);
      if (pending?.replacing) restorePanel(pending.previousPanel, pending.space);
    }
    const binding = c.binding, epoch = this.begin(origin), selection = JSON.stringify(shared(SELECTED));
    const initiatingSpace = focused()?.space;
    let dispatched = false;
    const ownsNavigation = () => shared(NAVIGATION)?.epoch === epoch;
    const sameNavigation = () => ownsNavigation() && JSON.stringify(shared(SELECTED)) === selection
      && (dispatched || focused()?.space === initiatingSpace);
    const current = () => this.available(a, c, row) && sameNavigation()
      && bindingKey(c.binding) === bindingKey(binding);
    cx.spawn(async cx => {
      let previousPanel, openingInline = false, step = "read binding";
      const restoreReplaced = () => {
        if (origin?.replacing && sameNavigation() && node(layout(), "panel-body")?.active === "captain") {
          if (row && !crewPresent(row, a.space, binding.session, binding.project)) crewOverview();
          else restorePanel(origin.previousPanel, a.space);
        }
        origin = null;
      };
      const focusRun = (command, args) => { step = `${command} ${JSON.stringify(args)}`; return run(command, args); };
      const failed = error => {
        if (!current()) return;
        c.focusError = `Focus unavailable at ${step}: ${error?.message ?? String(error)}`;
        hideInline();
        if (openingInline) restorePanel(previousPanel, a.space);
      };
      try {
        const latest = await this.resolveBinding(a, c);
        if (!current() || latest?.ended || bindingKey(latest) !== bindingKey(binding)) return;
        step = "panel-data terminal";
        const result = await panelData(binding, row ? "terminal" : "captain", row ? [`--crew=${row.name}`, `--incarnation=${row.incarnation_id}`] : []);
        step = "recheck binding";
        const after = await this.resolveBinding(a, c);
        if (!current() || bindingKey(after) !== bindingKey(binding)) return;
        step = "verify terminal identity";
        if (row && (result.name !== row.name || result.incarnation_id !== row.incarnation_id)) throw new Error("Crew changed");
        const target = result.terminal;
        if (target?.host !== "herdr-app" || target.space !== a.space
            || target.app_socket !== `${appHome()}/herdr-app.sock` || !target.incarnation
            || target.terminal_id !== (row ? row.terminal_id : a.address)) throw new Error("Terminal identity changed");
        if (row && target.placement === "paneless" && target.pane === null && target.tab === null) {
          const inline = {terminal: target.terminal_id, captain: a.address, space: a.space, session: binding.session, project: binding.project,
            incarnation: row.incarnation_id, name: row.name, captainTitle: c.snapshot?.title || a.title || "Captain",
            pid: target.incarnation.pid, created_ms: target.incarnation.created_ms};
          step = "verify inline terminal";
          if (!node(layout(), "crew-live")) throw new Error("crew-live missing from layout");
          if (!paneLess(inline)) throw new Error("Pane-less terminal identity unavailable");
          dispatched = true;
          if (focused()?.space !== a.space) focusRun("space.select", {id: a.space});
          step = "find inline panel";
          const panel = panelState();
          if (!panel) throw new Error("Inline panel unavailable");
          previousPanel = origin ? origin.previousPanel : panel;
          inline.previousPanel = previousPanel;
          openingInline = true;
          // Herdr clears the shown agent under hidden or inactive ancestors too.
          focusRun("layout.show", {id: "panel"});
          focusRun("layout.select", {stack: "panel-body", child: "captain"});
          focusRun("layout.hide", {id: "crew-detail"});
          focusRun("layout.show", {id: "crew-live"});
          focusRun("agent.focus", {terminal: inline.terminal});
          setShared(INLINE, inline);
          // run queues commands; focused() is the last published snapshot.
          this.checkFocus = () => {
            if (!current() || inlineCurrent(inline)) return;
            step = "verify inline focus";
            const focus = focused();
            failed(new Error(`Expected ${inline.space}/${inline.terminal}; got ${focus?.space}/${focus?.agent}; pane-less identity ${paneLess(inline) ? "valid" : "changed"}`));
          };
        } else if (target.pane && target.tab && (!row || target.placement === "pane")) {
          restoreReplaced();
          dispatched = true;
          focusRun("pane.focus", {pane: target.pane});
        } else throw new Error("Terminal placement changed");
        c.focusError = null;
      } catch (error) {
        failed(error);
      }
      finally {
        if (!openingInline) restoreReplaced();
        if (ownsNavigation()) setShared(NAVIGATION, {epoch});
        cx.notify();
      }
    });
  }
}
