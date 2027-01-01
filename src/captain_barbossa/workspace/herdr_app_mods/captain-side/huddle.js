import { div, image, svg } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { agents, checking, focused, layout, run, shared, spaces, terminals, window } from "herdr";
import { INLINE, SELECTED, CrewNavigation, bindingFor, bindingKey, crewOverview, hideReport, inlineCurrent, node, panelData, reconcileInline, reconcileReport, spaceMark } from "./inline.js";

const bound = (space, captain) => space && captain && !space.ended
  && space.session === captain.session && space.project === captain.project;
const failed = row => row?.state === "failed" || row?.state === "lost";
const key = row => JSON.stringify([row.name, row.incarnation_id]);
const age = seconds => !Number.isFinite(seconds) ? "" : seconds < 60 ? "<1m" : seconds < 3600 ? `${Math.floor(seconds / 60)}m` : `${Math.floor(seconds / 3600)}h`;
const states = {blocked: ["Needs you", "#ffcf91"], working: ["Working", "#9bbcff"], done: ["Done", "#9fd3a8"], idle: ["Idle", "#b8bac5"]};
const reasons = {asked: "Asked a question", grant: "Needs a grant", failed: "Failed", lost: "Was lost"};
const text = (value, size = 11, color = "#b8bac5") => div().min_w(0).truncate().text_size(size).text_color(color).child(String(value ?? ""));

export function visible() {
  if (checking() || !window()?.visible) return false;
  const sidebar = node(layout(), "sidebar"), agents = node(sidebar, "agents");
  return Boolean(sidebar && !sidebar.hidden && agents && !agents.hidden);
}

export function members(snapshot, captain, all) {
  const labels = all.find(k => k.address === captain.address)?.labels ?? captain.labels;
  const terminals = all.filter(k => !k.address.includes("/") && ["live", "finished"].includes(k.state)
    && labels?.["captain.session"] && labels?.["captain.project"] && k.labels?.["captain.crew"]
    && k.labels["captain.session"] === labels["captain.session"]
    && k.labels["captain.project"] === labels["captain.project"] && k.labels["captain.space"] === captain.space);
  const live = new Map(agents().map(a => [a.address, a]));
  const rows = terminals.map(k => {
    const agent = live.get(k.address);
    const state = agent?.status ?? k.status;
    const saved = snapshot?.crew?.find(row => row.terminal_id === k.address
      && row.incarnation_id === k.labels?.["captain.incarnation"]
      && row.name?.toLowerCase() === k.labels?.["captain.crew"]?.toLowerCase());
    const prompt = (state === "blocked" || state === "error") && ["working", "idle", "unknown"].includes(saved?.state);
    const finished = k.state === "finished" ? (k.reason === "killed" || k.exit_code || k.exit?.code ? "failed" : "done") : null;
    return {name: k.labels?.["captain.crew"] || k.name || k.program?.name,
      terminal_id: k.address, execution: "native", model: k.labels?.["captain.model"],
      state: state === "blocked" || state === "error" ? "asked" : state ?? "idle",
      ...saved, ...(prompt ? {state: "asked"} : {}), ...(finished && !failed(saved) ? {state: finished} : {}), program: k.program};
  });
  // A failed owner may no longer have a terminal. Navigation still requires a verified target.
  const missing = snapshot?.crew?.filter(row => failed(row)
    && !rows.some(r => r.name?.toLowerCase() === row.name.toLowerCase())) ?? [];
  return [...rows, ...missing, ...(snapshot?.background ?? [])];
}

function icon(program, size) {
  if (!program?.icon) return div().size(size);
  return program.tint ? svg(program.icon).size(size).text_color("#eeeff2") : image(program.icon).size(size);
}

export class Huddle extends CrewNavigation {
  constructor(cx) {
    super(visible, (a, c) => Boolean(c && this.contexts.get(c.address ?? a.space) === c));
    this.contexts = new Map();
    this.activeSpace = null;
    this.visible = false;
    if (!checking()) cx.timer.every(500, cx => this.refresh(cx));
  }

  refresh(cx) {
    const appSpaces = spaces();
    const active = appSpaces.find(s => s.active)?.id;
    if (active !== this.activeSpace) { this.activeSpace = active; cx.notify(); }
    this.verifyFocus(cx);
    reconcileInline();
    if (this.pendingPanel) {
      cx.spawn(this.pendingPanel);
      this.pendingPanel = null;
    }
    const showing = visible();
    if (showing !== this.visible) {
      this.visible = showing;
      this.visit = {};
      for (const c of this.contexts.values()) c.due = 0;
    }
    if (!showing) return;
    const local = new Set(appSpaces.filter(s => s.machine === null).map(s => s.id));
    const targets = new Map([...local].map(space => [space, {space}]));
    for (const k of terminals()) {
      const space = k.labels?.["herdr.space"];
      if (!k.address.includes("/") && k.labels?.["captain.session"] && local.has(space)) {
        targets.set(k.address, {space, address: k.address});
      }
    }
    for (const id of this.contexts.keys()) if (!targets.has(id)) this.contexts.delete(id);
    for (const [id, {space, address}] of targets) {
      if (!this.contexts.has(id)) this.contexts.set(id, {due: 0, address});
      const c = this.contexts.get(id), visit = this.visit;
      if (c.busy || Date.now() < c.due) continue;
      c.busy = true;
      c.due = Date.now() + 3000;
      const current = () => visible() && this.visit === visit && this.contexts.get(id) === c;
      cx.spawn(async cx => {
        try {
          const binding = await bindingFor(space, address);
          if (!current()) return;
          if (bindingKey(binding) !== bindingKey(c.binding)) c.snapshot = null;
          c.binding = binding;
          if (!binding || binding.ended) { c.snapshot = null; c.stale = false; return; }
          const snapshot = await panelData(binding, "snapshot");
          const latest = await bindingFor(space, address);
          if (!current()) return;
          if (bindingKey(binding) !== bindingKey(latest)) { c.snapshot = null; c.due = 0; return; }
          reconcileReport(snapshot, space, binding.session);
          c.snapshot = snapshot;
          c.stale = false;
        } catch { if (current()) c.stale = true; }
        finally { c.busy = false; cx.notify(); }
      });
    }
  }

  tally(a, c, cx) {
    // CrewNavigation queues pane.focus. Wait for verification, then check Herdr's published focus next frame.
    const spawn = verify => {
      const epoch = shared("captain.navigation")?.epoch, binding = c.binding, report = shared(SELECTED);
      cx.spawn(async cx => {
        await verify(cx);
        if (c.focusError || shared("captain.navigation")?.epoch !== epoch
            || JSON.stringify(shared(SELECTED)) !== JSON.stringify(report)) return;
        // Otherwise reconciling the previous space's report would cancel this navigation.
        if (report && report.space !== a.space) hideReport();
        this.pendingPanel = () => this.showPanel(a, c, binding, epoch);
      });
    };
    this.focus(a, c, null, {spawn});
  }

  async showPanel(a, c, binding, epoch) {
    const [space, latest] = await Promise.all([bindingFor(a.space), bindingFor(a.space, c.address)])
      .catch(() => []);
    const focus = focused();
    if (shared("captain.navigation")?.epoch !== epoch || !this.available(a, c)
        || focus?.space !== a.space || focus.terminal !== a.address || !bound(space, binding)
        || bindingKey(latest) !== bindingKey(binding) || bindingKey(c.binding) !== bindingKey(binding)) return;
    crewOverview();
    run("layout.select", {stack: "panel-body", child: "captain"});
    run("layout.show", {id: "panel"});
  }

  sessions(list, all) {
    const sessions = new Map();
    for (const a of list) {
      const session = this.session(a, all);
      if (session) sessions.set(a.address, session);
    }
    const focus = focused(), inline = shared(INLINE);
    // An inline agent can be open over a different session's focused pane.
    const terminal = inline && inlineCurrent(inline) ? inline.captain : focus?.terminal;
    if (terminal) {
      const matches = [...sessions.values()].filter(s => s.a.space === focus.space
        && (s.address === terminal || s.rows.some(row => row.terminal_id === terminal)));
      if (matches.length === 1) matches[0].current = true;
    }
    return sessions;
  }

  session(a, all) {
    const terminal = all.find(k => k.address === a.address);
    const labels = terminal?.labels ?? a.labels;
    const session = labels?.["captain.session"];
    const space = this.contexts.get(a.space);
    const labeled = this.contexts.get(a.address);
    const sameCaptain = space?.snapshot?.captain_terminal_id === a.address
      && space.binding?.session === session && space.binding?.project === labels?.["captain.project"];
    const c = !session ? space : sameCaptain && labeled?.snapshot?.captain_terminal_id !== a.address ? space : labeled;
    const snapshot = c?.snapshot;
    const captain = !a.address.includes("/") && !labels?.["captain.crew"] && (session || snapshot?.captain_terminal_id === a.address
      || all.some(k => k.labels?.["captain.parent"] === a.address));
    if (!captain) return null;
    const matched = snapshot?.captain_terminal_id === a.address && (!c.binding?.address
      || (terminal?.pid === c.binding.generation?.[0] && terminal?.created_ms === c.binding.generation?.[1]))
      && (!session || (c.binding?.session === session && c.binding?.project === labels?.["captain.project"]));
    const data = matched ? snapshot : null;
    const rows = members(data, a, all);
    const needs = rows.filter(row => failed(row) || ["asked", "grant"].includes(row.state));
    const working = rows.filter(row => ["working", "running"].includes(row.state)).length;
    const done = rows.filter(row => row.state === "done").length;
    const status = a.status === "blocked" || needs.length ? "blocked" : a.status === "working" || working ? "working" : a.status === "done" ? "done" : "idle";
    const metadata = [data?.captain_model || labels?.["captain.model"], data?.branch].filter(Boolean).join(" · ");
    return {address: a.address, a, c, data, metadata, status, rows, needs, working, done};
  }

  card(t, session, title, elapsed) {
    const {a, c, data, metadata, status, needs, working, done} = session;
    const [label, color] = states[status], appSpaces = spaces();
    const provider = a.program?.name ?? "Captain";
    const border = session.current ? "#858b9c" : null;
    const card = v_flex().id(`captain-huddle-${a.address}`).my(3).rounded(10).border(1).border_color(border ?? "#393b44").bg("#222329").overflow_hidden().flex_none()
      .when(Boolean(metadata), el => el.tooltip(metadata))
      .hover(el => el.border_color(border ?? "#4a4d59").bg("#27282f"))
      .cursor_pointer().on_click((_e, cx) => this.focus(a, c, null, cx));
    const header = v_flex().px(12).py(5).gap(3)
      .child(h_flex().h(18).gap(8).items_center()
        .child(h_flex().w(25).flex_none().items_center().justify_center()
          .child(spaceMark(t, appSpaces.find(s => s.id === a.space) ?? {name: a.space_name})))
        .child(text(a.space_name).flex_1())
        .child(text([label, age(elapsed / 1000)].filter(Boolean).join(" · "), 11, color).flex_none()))
      .child(h_flex().h(25).gap(8).items_center()
        .child(icon(a.program, 25).flex_none())
        .child(text(data?.title || title?.detail || title?.label || provider, 14, "#eeeff2").font_semibold().flex_1()
          .id(`captain-title-${a.address}`).cursor_pointer().on_click((_e, cx) => {
            cx.stop_propagation(); this.focus(a, c, null, cx);
          })));
    const row = needs[0];
    if (row || working || done) {
      const news = h_flex().h(17).ml(33).gap(8).items_center().font_medium().hover(el => el.bg("#ffffff08"));
      if (row) {
        const background = row.execution === "background";
        const available = this.available(a, c, row) && (!background || appSpaces.some(s => s.active && s.id === a.space));
        const source = background ? available ? "Background (open report)" : "Background (select its space to open report)" : row.program?.name;
        const tooltip = [[row.name, source, row.model, row.text].filter(Boolean).join(" · ")];
        const extra = needs.length - 1;
        if (extra) {
          const limit = 5;
          tooltip.push("Also needs you:");
          for (const other of needs.slice(1, limit + 1)) tooltip.push(`${other.name} · ${reasons[other.state]}`);
          if (extra > limit) tooltip.push(`and ${extra - limit} more`);
        }
        news.id(`huddle-crew-${a.address}-${key(row)}`)
          .when(available, el => el.cursor_pointer().role("button")
            .accessibility_label(`Open ${row.name}’s ${background ? "report" : "terminal"}`))
          .tooltip(tooltip.join("\n"))
          .on_click((_e, cx) => {
            cx.stop_propagation();
            if (available) this.activate(a, c, row, cx);
          })
          .child(text(`! ${row.name} ${reasons[row.state].toLowerCase()}`, 11, "#ffcf91"))
          .when(extra > 0, el => el.child(text(`+${extra}`, 11, "#ffcf91").flex_none()));
      } else {
        const space = this.contexts.get(a.space);
        const action = !space?.stale && bound(space?.binding, c?.binding) ? "Show Captain"
          : "Focus only: this session is not bound to the space’s Captain panel";
        news.id(`captain-tally-${a.address}`).cursor_pointer().role("button").accessibility_label(action)
          .tooltip(action)
          .on_click((_e, cx) => {
            cx.stop_propagation();
            this.tally(a, c, cx);
          }).child(text(`${working} working · ${done} done`));
      }
      header.child(news);
    }
    card.child(header);
    if (c?.stale && data) card.child(text("Stale · Captain data unavailable").px(12).py(6));
    if (c?.focusError) card.child(div().min_w(0).whitespace_normal().text_size(10).text_color("#ffcf91").px(10).pb(8).child(c.focusError));
    return card;
  }
}
