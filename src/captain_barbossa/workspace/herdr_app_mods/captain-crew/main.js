import { View, div } from "gpui-kit";
import { Input, InputState, TextView, h_flex, v_flex, v_virtual_list } from "gpui-base";
import { checking, layout, props, setShared, shared, theme, window } from "herdr";
import { INLINE, SELECTED, bindingFor, bindingKey, captainTerminals, inlineCurrent, node, panelData, reconcileInline, reconcileReport } from "./inline.js";
import { CrewOverview, activeSpace } from "./overview.js";

const POLL_MS = 3000;
const FONT_SIZE = 12;
const DIFF_PADDING = 8;
const REPORT_NOTICES = new Set(["Still running; no report yet.", "No report for this incarnation yet.", "Report unavailable."]);
const crewTitle = (name, captainTitle) => `${name} | ${captainTitle || "Captain"}`;
const known = Number.isFinite;
const present = value => typeof value === "string" && value.length > 0;

function selection() {
  const space = activeSpace()?.id;
  const selected = shared(SELECTED);
  return space && selected?.space === space && [selected.session, selected.crew, selected.incarnation].every(present)
    ? selected : null;
}

const identity = selected => selected && JSON.stringify([selected.space, selected.session, selected.crew, selected.incarnation]);
const rowFor = (snapshot, selected) => [...snapshot.crew, ...snapshot.background]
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

function diffRow({ kind, spans }, t) {
  const tones = { gutter: t.dim, hunk: t.muted, comment: t.dim, string: t.ansi2, keyword: t.ansi5, number: t.ansi3, call: t.ansi4 };
  return h_flex().h(20).px(DIFF_PADDING).items_center().overflow_hidden()
    .when(kind === "@", el => el.bg(t.raised))
    .when(kind === "+", el => el.bg(t.ansi2 + "18"))
    .when(kind === "-", el => el.bg(t.ansi1 + "18"))
    .children(spans.map(([text, tone]) => div().flex_none().whitespace_nowrap()
      .text_color(Object.hasOwn(tones, tone) ? tones[tone] : t.foreground)
      .when(tone === "word", el => el.font_bold().bg(t.selection)).child(text)));
}

export default class Crew extends View {
  init(_props, cx) {
    this.terminalHead = props()?.part === "terminal-head";
    if (this.terminalHead) {
      if (!checking()) cx.timer.every(250, reconcileInline);
      return;
    }
    this.width = 0;
    this.overview = new CrewOverview(() => this.visible() && !selection(), () => this.panelVisible());
    this.search = InputState.new({ placeholder: "Find in report" });
    this.search.on("change", (_e, cx) => this.find(false, cx));
    this.search.on("submit", (_e, cx) => this.find(true, cx));
    if (!checking()) cx.timer.every(350, cx => this.refresh(cx));
  }

  panelVisible(panel = node(layout(), "panel")) {
    return !checking() && Boolean(window()?.visible && panel && !panel.hidden
      && node(panel, "panel-body")?.active === "captain");
  }

  visible() {
    const panel = node(layout(), "panel");
    return this.panelVisible(panel) && !node(panel, "crew-detail")?.hidden;
  }

  sync(selected) {
    const key = identity(selected);
    if (this.context?.key !== key) {
      this.context = { key, due: 0, view: null };
      this.search.set_value("");
      this.match = null;
    }
    const context = this.context;
    const view = selected?.view === "report" ? "report" : "detail";
    if (context.view !== view) {
      context.view = view;
      context.visit = {};
      context.path = context.extra = context.extraStale = null;
      context.due = 0;
      this.search.set_value("");
      this.match = null;
    }
    return context;
  }

  cells() {
    // The mono font uses about 0.6em per cell; leave room for its fallback and the scroll edge.
    return Math.max(20, Math.min(500, Math.floor((this.width - 2 * DIFF_PADDING - 8) / (FONT_SIZE * 0.65))));
  }

  refresh(cx) {
    this.overview.refresh(cx);
    const selected = selection(), context = this.sync(selected);
    const visible = this.visible();
    if (visible !== this.visibility?.visible) {
      this.visibility = { visible };
      context.due = 0;
    }
    if (!selected || !visible || this.busy || Date.now() < context.due) return;
    const visibility = this.visibility, { view, path, visit, preview } = context, cells = this.cells();
    const current = () => {
      const latest = selection();
      return this.context === context && context.visit === visit && this.visibility === visibility && this.visible()
        && identity(latest) === context.key && (latest?.view === "report" ? "report" : "detail") === view;
    };
    const sameExtra = () => current() && context.preview === preview;
    const discard = () => { context.snapshot = context.extra = context.stale = context.extraStale = null; };
    this.busy = true;
    context.due = Date.now() + POLL_MS;
    cx.spawn(async cx => {
      try {
        const binding = await bindingForSelection(selected);
        if (!current()) return;
        if (!binding || binding.ended) {
          discard();
          context.notice = binding?.ended ? "Captain session ended." : "Selected Captain session is no longer bound to this space.";
          return;
        }
        context.notice = null;
        const generation = bindingKey(binding);
        if (context.generation !== generation) {
          discard();
          context.generation = generation;
        }
        const snapshot = await panelData(binding, "snapshot");
        if (!current()) return;
        if (![snapshot.crew, snapshot.background, snapshot.changes].every(Array.isArray)) throw new Error("Invalid snapshot");
        const captain = selected.captain ?? binding.address;
        if (captain && snapshot.captain_terminal_id !== captain) {
          discard();
          context.notice = "Selected Captain session is no longer bound to this space.";
          return;
        }
        const row = rowFor(snapshot, selected);
        let extra, extraStale;
        if (row && sameExtra()) {
          try {
            if (view === "report" && row.execution === "background") {
              extra = await panelData(binding, "report", [`--crew=${selected.crew}`, `--incarnation=${selected.incarnation}`]);
              if (extra.name !== selected.crew || extra.incarnation_id !== selected.incarnation || typeof extra.text !== "string") {
                throw new Error("Invalid report identity");
              }
            } else if (path) {
              if (snapshot.git_error || (!snapshot.changes.length && snapshot.files > 0)) throw new Error("Changes unavailable");
              if (snapshot.changes.some(file => file.path === path)) {
                extra = await panelData(binding, "diff", [`--path=${path}`, `--width=${cells}`]);
                if (extra.path !== path || extra.width !== cells || !Array.isArray(extra.rows)) throw new Error("Invalid diff");
              } else {
                extra = { missing: true };
              }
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
        if (!sameExtra()) return;
        context.extraStale = extraStale;
        if (!extraStale) {
          const oldText = context.extra?.text;
          context.extra = extra;
          if (view === "report" && extra?.text !== oldText) this.find(false, cx);
        }
      } catch {
        if (current()) context.stale = true;
      } finally {
        this.busy = false;
        cx.notify();
      }
    });
  }

  choose(selected, view, cx) {
    if (identity(selection()) !== identity(selected)) return;
    setShared(SELECTED, { ...selected, view });
    this.refresh(cx);
    cx.notify();
  }

  pick(context, path, cx) {
    if (this.context !== context || identity(selection()) !== context.key) return;
    context.path = path;
    context.preview = {};
    context.extra = context.extraStale = null;
    context.due = 0;
    this.refresh(cx);
    cx.notify();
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

  diff(context, t) {
    const diff = context.extra;
    const empty = diff?.missing ? "This file is no longer in the changed-file list."
      : diff ? "No text diff." : context.stale || context.extraStale ? "Diff unavailable." : "Loading diff…";
    return v_flex().flex_1().min_h(0).overflow_hidden()
      .child(div().px(8).pb(4).truncate().child(context.path))
      .when(Boolean(diff?.truncated), el => el.child(div().px(8).text_color(t.muted).child("Diff truncated")))
      .child(diff?.rows?.length ? div().flex_1().min_h(0).font_family("JetBrains Mono").text_size(FONT_SIZE)
        .child(v_virtual_list("crew-diff", diff.rows.length, 20, i => String(i),
          ({ start, end }) => diff.rows.slice(start, end).map(row => diffRow(row, t))).size_full())
        : div().px(8).text_color(t.muted).child(empty));
  }

  detail(context, selected, row, t) {
    const { snapshot } = context;
    const pct = known(row.context) && known(row.limit) && row.limit > 0 ? Math.round(100 * row.context / row.limit) : null;
    const states = ["grant", "asked", "working", "running", "idle", "done", "failed", "lost", "timeout", "cancelled", "error"];
    const status = context.stale || !states.includes(row.state) ? "unknown" : row.state;
    const files = snapshot.changes;
    return v_flex().flex_1().min_h(0).gap(8).px(8).pb(8)
      .child(v_flex().id("crew-metadata").max_h(180).overflow_y_scroll().gap(3)
        .child(div().child(`${row.execution === "background" ? "Background · " : ""}${status}${known(row.age_s) && !context.stale ? ` · ${Math.floor(row.age_s)}s` : ""}`))
        .child(div().text_color(t.muted).child(`Model: ${row.model || "unknown"} · Cost: ${known(row.cost_usd) ? `$${row.cost_usd.toFixed(3)}` : "unknown"}`))
        .child(div().text_color(pct >= 95 ? t.ansi1 : pct >= 80 ? t.blocked : t.muted)
          .child(`Context: ${pct === null ? "unknown" : `${row.context.toLocaleString()}/${row.limit.toLocaleString()} (${pct}%)`}`))
        .child(div().font_semibold().child("Assignment"))
        .child(div().child(row.text || "No assignment")))
      .when(row.execution === "background" && !context.stale, el => el.child(h_flex()
        .child(button("crew-open-report", "View report", t, (_e, cx) => this.choose(selected, "report", cx)))))
      .child(div().font_semibold().child("Checkout changes"))
      .when(Boolean(snapshot.git_error), el => el.child(div().text_color(t.blocked).child(snapshot.git_error)))
      .child(files.length ? div().flex_1().min_h(28)
        .child(v_virtual_list("crew-files", files.length, 26, i => files[i].path,
          ({ start, end }) => files.slice(start, end).map(file => h_flex().id(`crew-file:${file.path}`).h(26).gap(5).items_center()
            .when(!context.stale && !snapshot.git_error, el => el.cursor_pointer().hover(el => el.bg(t.hover))
              .on_click((_e, cx) => this.pick(context, file.path, cx)))
            .child(div().flex_1().min_w(0).truncate().child(file.path))
            .when(file.status === "?", el => el.child(div().text_color(t.muted).child("untracked")))
            .when(known(file.added), el => el.child(div().text_color(t.ansi2).child(`+${file.added}`)))
            .when(known(file.removed), el => el.child(div().text_color(t.ansi1).child(`−${file.removed}`))))).size_full())
        : div().text_color(t.muted).child(snapshot.files === 0 && !snapshot.git_error ? "No checkout changes." : "File list unavailable."));
  }

  terminalHeader(t) {
    const inline = shared(INLINE);
    const head = h_flex().size_full().px(8).items_center().text_size(13).text_color(t.foreground);
    if (!inlineCurrent(inline)) return head;
    return head.child(div().flex_1().min_w(0).truncate().font_semibold()
      .child(crewTitle(inline.name, inline.captainTitle)));
  }

  render(cx) {
    const t = theme();
    if (this.terminalHead) return this.terminalHeader(t);
    const selected = selection(), context = this.sync(selected);
    this.refresh(cx);
    if (!selected) return this.overview.render(t);
    const row = context.snapshot ? rowFor(context.snapshot, selected) : null;
    const report = context.view === "report";
    const title = report ? crewTitle(selected.crew, selected.captainTitle) : selected?.crew ?? "Crew";
    const stale = context.stale || context.extraStale;
    return v_flex().id("captain-crew").size_full().min_h(0).overflow_hidden().text_size(13).text_color(t.foreground)
      .on_size_change(({ width }, cx) => {
        const previous = this.cells();
        this.width = width;
        if (this.context?.path && previous !== this.cells()) {
          this.context.preview = {};
          this.context.due = 0;
          this.refresh(cx);
        }
      })
      .child(h_flex().h(32).flex_none().px(8).gap(8).items_center()
        .when(!report && Boolean(context.path), el => el.child(button("crew-back", "← Back", t, (_e, cx) => this.pick(context, null, cx))))
        .child(div().flex_1().min_w(0).truncate().font_semibold().child(title))
        .when(Boolean(stale), el => el.child(div().text_color(t.blocked).child("Stale"))))
      .child(!row || context.notice ? div().px(8).text_color(t.muted).child(context.notice ?? (context.snapshot
        ? "Selected crew incarnation is no longer present." : stale ? "Crew data unavailable." : "Loading crew…"))
        : row.execution !== "background" ? div().px(8).text_color(t.muted).child("Select a crew avatar to open its terminal.")
          : report ? this.report(context, t) : context.path ? this.diff(context, t) : this.detail(context, selected, row, t));
  }
}
