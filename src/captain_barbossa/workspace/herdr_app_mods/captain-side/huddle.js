import { div, image, svg } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { agents, checking, layout, setShared, shared, spaces, terminals, window } from "herdr";
import { CrewNavigation, bindingFor, bindingKey, node, panelData, reconcileInline, reconcileReport, spaceMark } from "./inline.js";

const attention = row => ["asked", "grant", "failed", "lost", "unknown"].includes(row.state);
const key = row => JSON.stringify([row.name, row.incarnation_id]);
const age = seconds => !Number.isFinite(seconds) ? "" : seconds < 60 ? "<1m" : seconds < 3600 ? `${Math.floor(seconds / 60)}m` : `${Math.floor(seconds / 3600)}h`;
const status = row => row.state === "failed" ? "Failed" : attention(row) ? "Needs you" : row.execution === "background" && row.state === "done" ? "Report" : ({working: "Working", running: "Working", done: "Done", idle: "Idle"}[row.state] ?? "Unknown");
const tone = row => attention(row) ? "#ffcf91" : row.execution === "background" ? "#c8b8ee" : ["working", "running"].includes(row.state) ? "#9bbcff" : "#bac5d6";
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
    const finished = k.state === "finished" ? (k.reason === "killed" || k.exit_code || k.exit?.code ? "failed" : "done") : null;
    return {name: k.labels?.["captain.crew"] || k.name || k.program?.name,
      terminal_id: k.address, execution: "native", model: k.labels?.["captain.model"],
      state: state === "blocked" || state === "error" ? "asked" : state ?? "idle",
      ...saved, ...(finished ? {state: finished} : {}), program: k.program, terminal: k};
  });
  return [...rows, ...(snapshot?.background ?? [])];
}

function icon(program, size) {
  if (!program?.icon) return div().size(size);
  return program.tint ? svg(program.icon).size(size).text_color("#eeeff2") : image(program.icon).size(size);
}

export class Huddle extends CrewNavigation {
  constructor(cx) {
    super(visible, (a, c) => Boolean(c && this.contexts.get(c.address ?? a.space) === c));
    this.contexts = new Map();
    this.selected = new Map();
    this.foldOverrides = new Set();
    this.visible = false;
    if (!checking()) cx.timer.every(500, cx => this.refresh(cx));
  }

  syncActiveSpace(appSpaces) {
    const active = appSpaces.find(s => s.active)?.id;
    if (active === this.activeSpace) return false;
    this.activeSpace = active;
    this.foldOverrides.clear();
    return true;
  }

  refresh(cx) {
    const appSpaces = spaces();
    if (this.syncActiveSpace(appSpaces)) cx.notify();
    this.verifyFocus(cx);
    reconcileInline();
    const all = terminals(), roster = {};
    for (const space of appSpaces.filter(s => s.machine === null)) {
      roster[space.id] = all.some(k => !k.address.includes("/") && ["live", "finished"].includes(k.state)
        && k.labels?.["captain.crew"] && (k.labels["captain.space"] ?? k.labels["herdr.space"]) === space.id)
        || [...this.contexts.entries()].some(([id, c]) => !c.binding?.ended && c.snapshot?.background?.length
          && (id === space.id || all.some(k => k.address === id && k.labels?.["herdr.space"] === space.id)));
    }
    if (JSON.stringify(shared("captain.roster")) !== JSON.stringify(roster)) setShared("captain.roster", roster);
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

  choose(a, c, row, cx) {
    this.selected.set(a.address, key(row));
    return super.choose(a, c, row, cx);
  }

  card(t, a, all, title, elapsed) {
    const terminal = all.find(k => k.address === a.address);
    const labels = terminal?.labels ?? a.labels;
    const session = labels?.["captain.session"];
    const space = this.contexts.get(a.space);
    const labeled = this.contexts.get(a.address);
    const sameCaptain = space?.snapshot?.captain_terminal_id === a.address
      && space.binding?.session === session && space.binding?.project === labels?.["captain.project"];
    const c = !session ? space : sameCaptain && labeled?.snapshot?.captain_terminal_id !== a.address ? space : labeled;
    const snapshot = c?.snapshot;
    const captain = !a.address.includes("/") && (session || snapshot?.captain_terminal_id === a.address
      || all.some(k => k.labels?.["captain.parent"] === a.address));
    if (!captain) return null;
    const matched = snapshot?.captain_terminal_id === a.address && (!c.binding?.address
      || (terminal?.pid === c.binding.generation?.[0] && terminal?.created_ms === c.binding.generation?.[1]))
      && (!session || (c.binding?.session === session && c.binding?.project === labels?.["captain.project"]));
    const data = matched ? snapshot : null;
    const appSpaces = spaces();
    this.syncActiveSpace(appSpaces);
    const open = (a.space === this.activeSpace) !== this.foldOverrides.has(a.address);
    const provider = a.program?.name ?? "Captain";
    const card = v_flex().id(`captain-huddle-${a.address}`).my(3).rounded(10).border(1).border_color("#393b44").bg("#222329").overflow_hidden().flex_none()
      .cursor_pointer().on_click((_e, cx) => this.focus(a, c, null, cx, terminal));
    const header = v_flex().px(12).py(5).gap(3)
      .child(h_flex().gap(8).items_center()
        .child(h_flex().w(25).flex_none().items_center().justify_center()
          .child(spaceMark(t, appSpaces.find(s => s.id === a.space) ?? {name: a.space_name})))
        .child(text(a.space_name).flex_1())
        .child(text([a.status === "working" ? "Working" : a.status === "blocked" ? "Needs you" : "Idle", age(elapsed / 1000)].filter(Boolean).join(" · "), 11, a.status === "working" ? "#9bbcff" : "#b8bac5")))
      .child(h_flex().gap(8).items_center()
        .child(icon(a.program, 25).flex_none())
        .child(text(data?.title || title?.detail || title?.label || provider, 14, "#eeeff2").font_semibold().flex_1()
          .id(`captain-title-${a.address}`).cursor_pointer().on_click((_e, cx) => {
            cx.stop_propagation(); this.focus(a, c, null, cx, terminal);
          }))
        .child(h_flex().id(`captain-fold-${a.address}`).h(25).flex_none().items_center().justify_end().cursor_pointer()
          .child(svg(`mods/workspace-chrome/chevron-${open ? "down" : "right"}.svg`).size(13).text_color("#b8bac5"))
          .on_click((_e, cx) => {
            cx.stop_propagation();
            if (!this.foldOverrides.delete(a.address)) this.foldOverrides.add(a.address);
            cx.notify();
          })));
    if (!open) return card.child(header);
    const metadata = [data?.captain_model || labels?.["captain.model"], data?.branch].filter(Boolean).join(" · ");
    if (metadata) header.child(text(metadata).ml(33));
    card.child(header);
    if (c?.stale && matched) card.child(text("Stale · Captain data unavailable").px(12).py(6));
    const rows = members(data, a, all), needs = rows.filter(attention).length;
    const selected = rows.find(row => key(row) === this.selected.get(a.address)) ?? rows.find(attention) ?? rows[0];
    card.child(h_flex().border_t(1).border_color("#393b44").px(10).pt(10).pb(6).gap(8)
      .child(text(`${rows.length} crew`, 10).flex_1())
      .when(Number.isFinite(data?.cost_usd), el => el.child(text(`${data.cost_unknown ? "≥" : ""}$${data.cost_usd.toFixed(2)}`, 10)))
      .child(text(`${needs} needs you`, 10, needs ? "#ffcf91" : "#b8bac5")));
    for (let start = 0; start < rows.length; start += 4) {
      card.child(h_flex().px(6).pt(4).pb(12).gap(2).children(rows.slice(start, start + 4).map(row => {
        const chosen = selected && key(row) === key(selected), color = tone(row);
        const background = row.execution === "background", needsYou = attention(row);
        const available = this.available(a, c, row) && (!background || a.space === this.activeSpace);
        const avatar = v_flex().id(`huddle-crew-${a.address}-${key(row)}`).flex_1().min_w(0).py(5).items_center().rounded(9)
          .border(1).border_color(chosen ? needsYou ? "#65503a" : "#393b44" : "#222329")
          .when(chosen, el => el.bg(needsYou ? "#363029" : "#2a2c34"))
          .when(available, el => el.cursor_pointer())
          .tooltip([row.name, background ? available ? "Background (open report)" : "Background (select its space to open report)" : row.program?.name, row.model, row.text].filter(Boolean).join(" · "))
          .on_click((_e, cx) => {
            cx.stop_propagation();
            if (available) this.activate(a, c, row, cx);
          });
        const portrait = h_flex().relative().size(46).rounded_full().border(2).border_color(color).bg("#1c1d21").items_center().justify_center()
          .child(background ? text("▤", 24, color) : icon(row.program, 28));
        if (needsYou || background) portrait.child(h_flex().absolute().top(-5).right(-5).size(22).rounded_full()
          .border(2).border_color("#1c1d21").bg(needsYou ? "#ffcf91" : "#cdb7ff").items_center().justify_center()
          .child(div().text_size(13).text_color("#17121f").font_bold().child(background ? "B" : "!")));
        return avatar.child(portrait).child(text(row.name, 11, "#eeeff2").mt(7))
          .child(text([status(row), age(row.age_s)].filter(Boolean).join(" · "), 9, color).mt(4));
      })));
    }
    if (c?.focusError) card.child(div().min_w(0).whitespace_normal().text_size(10).text_color("#ffcf91").px(10).pb(8).child(c.focusError));
    return card;
  }
}
