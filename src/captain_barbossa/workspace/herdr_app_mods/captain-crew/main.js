import { View, div, svg } from "gpui-kit";
import { Input, InputState, TextView, h_flex, v_flex } from "gpui-base";
import { checking, layout, nextCommand, props, shared, theme, window } from "herdr";
import { INLINE, SELECTED, CrewNavigation, PanelBinding, bindingFor, bindingKey, captainTerminals, crewOverview, hideInline, hideReport, inlineCurrent, node, panelData, reconcileInline, reconcileReport } from "./inline.js";
import { CrewOverview, activeSpace } from "./overview.js";

const POLL_MS = 3000;
const REPORT_NOTICES = new Set(["Still running; no report yet.", "No report for this incarnation yet.", "Report unavailable."]);
const crewTitle = (name, captainTitle) => `${name} | ${captainTitle || "Captain"}`;
const present = value => typeof value === "string" && value.length > 0;

function selection() {
  const space = activeSpace()?.id;
  const selected = shared(SELECTED);
  return space && selected?.view === "report" && selected.space === space
    && [selected.session, selected.crew, selected.incarnation].every(present)
    ? selected : null;
}

const identity = selected => selected && JSON.stringify([selected.space, selected.session, selected.crew, selected.incarnation]);
const rowFor = (snapshot, selected) => snapshot.background
  .find(row => row.name === selected.crew && row.incarnation_id === selected.incarnation);

async function bindingForSelection(selected) {
  const candidates = captainTerminals(selected.space).filter(k => k.labels["captain.session"] === selected.session);
  if (candidates.length > 1) return null;
  const binding = await bindingFor(selected.space, candidates[0]?.address);
  return binding?.session === selected.session ? binding : null;
}

function button(id, label, t, click) {
  return div().id(id).px(8).py(4).rounded(5).cursor_pointer().bg(t.raised).hover(el => el.bg(t.hover))
    .on_click(click).child(label);
}

function overviewBack(t, click) {
  const label = "Back to Crew overview";
  return h_flex().id("crew-overview-back").size(24).flex_none().items_center().justify_center()
    .rounded(5).cursor_pointer().hover(el => el.bg(t.hover)).role("button")
    .accessibility_label(label).tooltip(label)
    .on_click(click).child(svg("mods/workspace-chrome/chevron-left.svg").size(12).text_color(t.foreground));
}

export default class Crew extends View {
  init(_props, cx) {
    this.terminalHead = props()?.part === "terminal-head";
    if (this.terminalHead) {
      if (!checking()) cx.timer.every(250, reconcileInline);
      return;
    }
    this.overview = new CrewOverview(() => this.visible() && !selection(), () => this.panelVisible());
    this.search = InputState.new({ placeholder: "Find in report" });
    this.search.on("change", (_e, cx) => this.find(false, cx));
    this.search.on("submit", (_e, cx) => this.find(true, cx));
    this.navigation = new CrewNavigation(() => !checking() && Boolean(window()?.visible),
      (_a, c) => this.navigation.requestContext === c);
    if (!checking()) {
      cx.timer.every(350, cx => this.refresh(cx));
      this.binding = new PanelBinding(cx, activeSpace);
      cx.spawn(async cx => {
        for (;;) {
          await this.navigation.request(await nextCommand(), cx);
          cx.notify();
        }
      });
    }
  }

  panelVisible(panel = node(layout(), "panel")) {
    return Boolean(this.session && window()?.visible && panel && !panel.hidden
      && node(panel, "panel-body")?.active === "captain");
  }

  visible() {
    const panel = node(layout(), "panel");
    return this.panelVisible(panel) && !node(panel, "crew-detail")?.hidden;
  }

  sync(selected) {
    const key = identity(selected);
    if (this.context?.key !== key) {
      this.context = { key, due: 0 };
      this.search.set_value("");
      this.match = null;
    }
    return this.context;
  }

  refresh(cx) {
    this.session = this.binding?.current(cx);
    this.navigation?.verifyFocus(cx);
    reconcileInline();
    this.overview.refresh(cx);
    const selected = selection(), context = this.sync(selected);
    const visible = this.visible();
    if (visible !== this.visibility?.visible) {
      this.visibility = { visible };
      context.due = 0;
      context.snapshot = context.extra = null;
    }
    if (!selected || !visible || this.busy || Date.now() < context.due) return;
    const visibility = this.visibility;
    const current = () => this.context === context && this.visibility === visibility && this.visible()
      && identity(selection()) === context.key;
    const discard = () => { context.snapshot = context.extra = context.stale = context.extraStale = null; };
    this.busy = true;
    context.due = Date.now() + POLL_MS;
    cx.spawn(async cx => {
      try {
        const binding = await bindingForSelection(selected);
        if (!current()) return;
        if (!binding || binding.ended) {
          discard();
          crewOverview();
          return;
        }
        const generation = bindingKey(binding);
        if (context.generation !== generation) {
          discard();
          context.generation = generation;
        }
        const snapshot = await panelData(binding, "snapshot");
        if (!current()) return;
        const captain = selected.captain ?? binding.address;
        if (captain && snapshot.captain_terminal_id !== captain) {
          discard();
          crewOverview();
          return;
        }
        const row = rowFor(snapshot, selected);
        let extra, extraStale;
        if (row?.execution === "background") {
          try {
            extra = await panelData(binding, "report", [`--crew=${selected.crew}`, `--incarnation=${selected.incarnation}`]);
            if (extra.name !== selected.crew || extra.incarnation_id !== selected.incarnation || typeof extra.text !== "string") {
              throw new Error("Invalid report identity");
            }
          } catch { extra = null; extraStale = true; }
        }
        if (!current()) return;
        const latest = await bindingForSelection(selected);
        if (!current()) return;
        if (bindingKey(latest) !== generation) { discard(); context.due = 0; return; }
        reconcileReport(snapshot, selected.space, selected.session);
        if (!current()) return;
        context.snapshot = snapshot;
        context.stale = false;
        context.extraStale = extraStale;
        if (!extraStale) {
          const oldText = context.extra?.text;
          context.extra = extra;
          if (extra?.text !== oldText) this.find(false, cx);
        }
      } catch {
        if (current()) context.stale = true;
      } finally {
        this.busy = false;
        cx.notify();
      }
    });
  }

  find(next, cx) {
    const query = this.search.value(), text = this.context?.extra?.text;
    const from = next ? this.match?.end ?? 0 : 0;
    this.match = null;
    if (query && text && !REPORT_NOTICES.has(text)) {
      const pattern = new RegExp(query.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "giu");
      pattern.lastIndex = from;
      let found = pattern.exec(text);
      if (!found && from) {
        pattern.lastIndex = 0;
        found = pattern.exec(text);
      }
      this.match = found ? { start: found.index, end: found.index + found[0].length } : null;
    }
    cx.notify();
  }

  report(context, t) {
    const text = context.extra?.text;
    if (!text || REPORT_NOTICES.has(text)) {
      const notice = text || (context.stale || context.extraStale ? "Report unavailable." : "Loading report…");
      return div().px(8).text_color(t.muted).child(notice);
    }
    const body = TextView.markdown("crew-report", text).raw_html(false).selectable(true).scrollable(true)
      .on_link_click((url, cx) => cx.open_url(url));
    if (this.match) body.highlight_range(this.match.start, this.match.end, t.selection);
    return v_flex().flex_1().min_h(0).gap(6).px(8).pb(8)
      .child(h_flex().gap(6).items_center()
        .child(div().flex_1().min_w(0).child(Input.new(this.search)))
        .child(button("crew-find-next", "Next", t, (_e, cx) => this.find(true, cx))))
      .when(Boolean(this.search.value() && !this.match), el => el.child(div().text_color(t.muted).child("No matches")))
      .child(div().flex_1().min_h(0).child(body.size_full()));
  }

  terminalHeader(t) {
    const inline = shared(INLINE);
    const head = h_flex().size_full().px(8).items_center().text_size(13).text_color(t.foreground);
    if (!inlineCurrent(inline)) return head;
    // shared() crosses the host boundary and returns a fresh object on every read.
    const current = () => inlineCurrent(inline) && JSON.stringify(shared(INLINE)) === JSON.stringify(inline);
    return head.gap(6)
      .child(overviewBack(t, (_e, cx) => {
        if (!current()) return;
        hideInline();
        hideReport();
        cx.notify();
      }))
      .child(div().flex_1().min_w(0).truncate().font_semibold().child(crewTitle(inline.name, inline.captainTitle)));
  }

  render(cx) {
    const t = theme();
    if (this.terminalHead) return this.terminalHeader(t);
    this.refresh(cx);
    if (!this.visible()) return div();
    const selected = selection(), context = this.sync(selected);
    if (!selected) return this.overview.render(t);
    const row = context.snapshot ? rowFor(context.snapshot, selected) : null;
    const title = crewTitle(selected.crew, context.snapshot?.title || selected.captainTitle);
    const stale = context.stale || context.extraStale;
    return v_flex().id("captain-crew").size_full().min_h(0).overflow_hidden().text_size(13).text_color(t.foreground)
      .child(h_flex().h(44).flex_none().px(12).gap(8).items_center()
        .child(overviewBack(t, (_e, cx) => {
          if (identity(selection()) !== identity(selected)) return;
          hideReport();
          this.refresh(cx);
          cx.notify();
        }))
        .child(div().flex_1().min_w(0).truncate().font_semibold().child(title))
        .when(Boolean(stale), el => el.child(div().text_color(t.blocked).child("Stale"))))
      .child(row ? this.report(context, t) : div().px(8).text_color(t.muted).child(context.snapshot
        ? "Selected crew incarnation is no longer present." : stale ? "Crew data unavailable." : "Loading crew…"));
  }
}
