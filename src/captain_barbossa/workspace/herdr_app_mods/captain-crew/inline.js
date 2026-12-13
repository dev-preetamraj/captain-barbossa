import { appHome, exec, focused, layout, panes, readTextFile, run, setShared, shared, terminals } from "herdr";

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

export function spaceDotColor(theme, space) {
  return resolveColor(theme, shared("space.colors")?.[space?.id])
    ?? resolveColor(theme, space?.color) ?? resolveColor(theme, "ansi6") ?? "#8dcec6";
}

export function captainTerminals(space) {
  return terminals().filter(k => k.address && !k.address.includes("/") && k.state === "live"
    && k.labels?.["herdr.space"] === space && k.labels?.["captain.session"]);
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
      || !Number.isInteger(target.pid) || !Number.isFinite(target.created_ms)) return false;
  const all = terminals();
  const matches = all.filter(k => k.address === target.terminal);
  if (matches.length !== 1 || !all.some(k => k.address === target.captain && k.state === "live"
      && k.labels?.["herdr.space"] === target.space)) return false;
  const [terminal] = matches;
  const labels = terminal.labels ?? {};
  return terminal.state === "live" && terminal.pid === target.pid && terminal.created_ms === target.created_ms
    && labels["captain.parent"] === target.captain && labels["captain.space"] === target.space
    && labels["captain.session"] === target.session && labels["captain.incarnation"] === target.incarnation
    && labels["captain.crew"]?.toLowerCase?.() === target.name.toLowerCase()
    && !("herdr.space" in labels || "herdr.tab" in labels)
    && !panes().some(pane => pane.terminal === target.terminal);
}

export function inlineCurrent(target) {
  const focus = focused();
  return Boolean(target && focus?.space === target.space && focus.agent === target.terminal && paneLess(target));
}

export function reconcileInline() {
  const live = node(layout(), "crew-live");
  if (live && !live.hidden && !inlineCurrent(shared(INLINE))) hideInline(true);
}

export function panelState() {
  const tree = layout(), panel = node(tree, "panel"), body = node(tree, "panel-body"), detail = node(tree, "crew-detail");
  if (!panel || !body || !detail) return null;
  return {hidden: panel.hidden, active: body.active, detailHidden: detail.hidden};
}

export function restorePanel(previous, space) {
  if (!space || focused()?.space !== space) return;
  const active = previous?.active;
  if (active === "files" || active === "changes") {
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
  if (selected?.view === "report" && selected.space === space && selected.session === session
      && selected.captain === snapshot.captain_terminal_id
      && !snapshot.background.some(row => row.name === selected.crew && row.incarnation_id === selected.incarnation)) {
    hideReport(true);
  }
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

  activate(a, c, row, cx) {
    const inline = shared(INLINE);
    if (row.execution !== "background" && inline?.captain === a.address && inline.name === row.name
        && inline.incarnation === row.incarnation_id && inlineCurrent(inline)) {
      this.begin();
      hideInline(true);
      cx.notify();
      return;
    }
    const origin = this.choose(a, c, row, cx);
    if (row.execution !== "background") this.focus(a, c, row, cx, row.terminal, origin);
  }

  choose(a, c, row, cx) {
    const selected = shared(SELECTED), inline = shared(INLINE);
    // Carry the first view's return state across crew switches, including pending focus.
    const prior = [selected, inline, shared(NAVIGATION)?.origin].find(view => view?.space === a.space);
    const origin = {space: a.space, previousPanel: prior ? prior.previousPanel : panelState(),
      replacing: prior?.replacing ?? Boolean(prior)};
    this.begin();
    const session = c?.binding?.session;
    const background = row.execution === "background";
    if (background && selected?.space === a.space && selected.captain === a.address && selected.session === session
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

  focus(a, c, row, cx, terminal = row?.terminal, origin = null) {
    if (!row) {
      const pending = shared(NAVIGATION)?.origin;
      this.begin();
      hideInline(true);
      if (pending?.replacing) restorePanel(pending.previousPanel, pending.space);
    }
    if (!c?.binding || (row && !row.incarnation_id)) {
      if (origin?.replacing) restorePanel(origin.previousPanel, a.space);
      const latest = terminals().find(k => k.address === terminal?.address);
      if (!this.canNavigate() || !latest || latest.address.includes("/")
          || !Number.isInteger(terminal.pid) || !Number.isFinite(terminal.created_ms)
          || latest.pid !== terminal.pid || latest.created_ms !== terminal.created_ms
          || latest.labels?.["herdr.space"] !== a.space
          || JSON.stringify(latest.labels) !== JSON.stringify(terminal.labels)) return;
      run("pane.focus", {terminal: latest.address});
      return;
    }
    const binding = c.binding, epoch = this.begin(origin), selection = JSON.stringify(shared(SELECTED));
    const ownsNavigation = () => shared(NAVIGATION)?.epoch === epoch;
    const sameNavigation = () => ownsNavigation() && JSON.stringify(shared(SELECTED)) === selection;
    const current = () => this.canNavigate() && sameNavigation() && this.ownsContext(a, c)
      && bindingKey(c.binding) === bindingKey(binding);
    cx.spawn(async cx => {
      let previousPanel, openingInline = false, step = "read binding";
      const restoreReplaced = () => {
        if (origin?.replacing && sameNavigation() && node(layout(), "panel-body")?.active === "captain") {
          restorePanel(origin.previousPanel, a.space);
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
          const inline = {terminal: target.terminal_id, captain: a.address, space: a.space, session: binding.session,
            incarnation: row.incarnation_id, name: row.name, captainTitle: c.snapshot?.title || a.title || "Captain",
            pid: target.incarnation.pid, created_ms: target.incarnation.created_ms};
          step = "verify inline terminal";
          if (!node(layout(), "crew-live")) throw new Error("crew-live missing from layout");
          if (!paneLess(inline)) throw new Error("Pane-less terminal identity unavailable");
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
