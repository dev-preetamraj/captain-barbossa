import { div, image, svg } from "gpui-kit";
import { TextView, h_flex, v_flex } from "gpui-base";
import { appHome, readTextFile, spaces, terminals } from "herdr";
import { CrewNavigation, bindingFor, bindingKey, captainTerminals, crewPresent, panelData, spaceMark } from "./inline.js";

const OVERVIEW_POLL_MS = 3000;
const RECENT_COMPLETIONS = 2;
const ROW_HEIGHT = 56;
const completed = row => row.state === "done" || row.state === "cancelled";
const priority = row => ({asked: 0, grant: 0, failed: 1, error: 1, lost: 1, timeout: 1,
  working: 2, running: 2, idle: 3, done: 4, cancelled: 4})[row.state] ?? 1;

function orderedCrew(rows) {
  const age = row => Number.isFinite(row.age_s) ? row.age_s : Infinity;
  return [...rows].sort((a, b) => priority(a) - priority(b)
    || (completed(a) && completed(b) ? age(a) - age(b) : 0));
}
const crewStates = {
  working: ["Working", "#9bbcff"], running: ["Running", "#9bbcff"],
  asked: ["Needs you", "#ffcf91"], grant: ["Needs you", "#ffcf91"],
  done: ["Done", "#c8b8ee"], idle: ["Idle", "#bac5d6"],
  failed: ["Failed", "#ffcf91"], error: ["Error", "#ffcf91"], lost: ["Lost", "#ffcf91"],
  timeout: ["Timed out", "#ffcf91"], cancelled: ["Cancelled", "#bac5d6"],
};

export const activeSpace = () => spaces().find(s => s.active && s.machine === null);

async function activeBinding(space) {
  const candidates = captainTerminals(space);
  if (candidates.length === 1) return bindingFor(space, candidates[0].address);
  const saved = await bindingFor(space);
  if (candidates.length === 0) return saved;
  const bound = candidates.filter(k => k.labels["captain.session"] === saved?.session
    && k.labels["captain.project"] === saved.project);
  return bound.length === 1 ? bindingFor(space, bound[0].address) : null;
}

function cachedCaptain(binding, candidates) {
  return binding?.address && candidates.find(k => k.address === binding.address
    && k.labels["captain.session"] === binding.session && k.labels["captain.project"] === binding.project
    && k.pid === binding.generation[0] && k.created_ms === binding.generation[1]);
}

function labeledCrewCount(all, space, session, project) {
  if (!session || !project) return 0;
  return new Set(all.filter(k => k.address && !k.address.includes("/") && ["live", "finished"].includes(k.state)
    && k.labels?.["captain.space"] === space && k.labels["captain.session"] === session
    && k.labels["captain.project"] === project)
    .map(k => k.labels["captain.crew"]?.toLowerCase?.()).filter(Boolean)).size;
}

async function releaseInfo() {
  try {
    const data = JSON.parse(await readTextFile(`${appHome()}/data/captain-crew/release.json`));
    return typeof data?.version === "string" && data.version.trim()
      && (data.notes === null || typeof data.notes === "string") ? data : null;
  } catch { return null; }
}

async function emptyNotes() {
  try {
    const notes = JSON.parse(await readTextFile(`${appHome()}/mods/captain-crew/notes.json`));
    return Array.isArray(notes) ? notes.filter(note => ["concept", "tip"].includes(note?.kind)
      && [note.topic, note.title, note.body].every(value => typeof value === "string" && value.trim())) : [];
  } catch { return []; }
}

function generatedNote(note) {
  return note && Object.keys(note).sort().join() === "body,kind,title,topic"
    && ["concept", "tip"].includes(note.kind)
    && [[note.topic, 39], [note.title, 39], [note.body, 159]].every(([text, max]) =>
      typeof text === "string" && text.length > 0 && [...text].length <= max && text === text.trim()
      && !/[\p{C}\p{Zl}\p{Zp}—<>`*_\[\]{}\\\\]/u.test(text) && !text.includes("://"));
}

const noteKey = text => text?.toLowerCase().replace(/[^\p{L}\p{N}]/gu, "");
const sameNote = (a, b) => a && b && (noteKey(a.title) === noteKey(b.title) || noteKey(a.body) === noteKey(b.body));

function releaseSummary(notes) {
  const lines = [];
  for (const line of (notes ?? "").split("\n")) {
    const text = line.trim();
    if (!text || text.startsWith("#")) { if (lines.length) break; else continue; }
    if (lines.length && /^(?:[-*+] |\d+\. )/.test(text)) break;
    lines.push(text.replace(/^(?:[-*+] |\d+\. )/, ""));
  }
  const plain = lines.join(" ").replace(/!?\[([^\]]+)\]\([^)]*\)/g, "$1")
    .replace(/[`*_~]/g, "").replace(/<[^>]*>/g, "").replace(/\s+/g, " ").trim();
  const sentence = plain.match(/^.*?[.!?](?:\s|$)/)?.[0]?.trim();
  if (sentence && sentence.length <= 160) return sentence;
  if (!plain) return "";
  const clipped = plain.length > 157 ? plain.slice(0, 157).replace(/\s+\S*$/, "") : plain;
  return clipped.replace(/[,;:]$/, "") + "…";
}

const chevron = (direction, color) => svg(`mods/workspace-chrome/chevron-${direction}.svg`)
  .size(12).flex_none().text_color(color);

function crewStatus(row) {
  const [state, color] = Object.hasOwn(crewStates, row.state) ? crewStates[row.state] : ["Unknown", "#bac5d6"];
  const age = !Number.isFinite(row.age_s) ? "" : row.age_s < 60 ? "<1m"
    : row.age_s < 3600 ? `${Math.floor(row.age_s / 60)}m` : `${Math.floor(row.age_s / 3600)}h`;
  return {label: [state, age].filter(Boolean).join(" · "), color};
}

function overviewCard(t, height) {
  return v_flex().id("crew-overview-card").h(height + 2).flex_grow(0).flex_shrink(1).min_h(0)
    .rounded(10).border(1).border_color(t.border).bg(t.raised).overflow_y_scroll();
}

function skeletonRows(t, count) {
  const card = overviewCard(t, count * ROW_HEIGHT).accessibility_label(`Loading ${count} crew`);
  const line = width => div().w(width).max_w_full().h(7).rounded(3).bg(t.border);
  for (let i = 0; i < count; i++) {
    card.child(h_flex().id(`crew-skeleton:${i}`).h(ROW_HEIGHT).flex_none().px(12).gap(10).items_center()
      .child(div().size(28).flex_none().rounded_full().bg(t.border))
      .child(v_flex().flex_1().min_w(0).gap(6).child(line(60)).child(line(140)))
      .child(v_flex().w(80).max_w_1_2().min_w(0).gap(6).items_end().child(line(36)).child(line(80))));
  }
  return card;
}

function overviewRow(row, program, t, open, divider) {
  const {label, color} = crewStatus(row);
  const background = row.execution === "background";
  const cost = Number.isFinite(row.cost_usd) ? `$${row.cost_usd.toFixed(2)}` : "—";
  const model = row.model || "Model unknown";
  const action = `Open ${row.name}’s ${background ? "report" : "terminal"}`;
  const icon = background ? div().text_size(18).text_color(color).child("▤")
    : program?.icon ? (program.tint ? svg(program.icon).text_color(t.foreground) : image(program.icon)).size(17)
      : div().text_size(13).text_color(t.foreground).child(row.name.slice(0, 1));
  return h_flex().id(`crew-overview:${JSON.stringify([row.name, row.incarnation_id])}`)
    .h(ROW_HEIGHT).flex_none().px(12).gap(10).items_center().overflow_hidden()
    .when(Boolean(open), el => el.role("button").accessibility_label(action)
      .cursor_pointer().hover(el => el.bg(t.hover)).on_click(open))
    .child(h_flex().size(28).flex_none().rounded_full().border(1).border_color(color)
      .bg(t.background).items_center().justify_center().child(icon))
    .child(h_flex().id(`crew-row-body:${row.name}`).flex_1().min_w(0).h_full().gap(8).items_center()
      .when(divider, el => el.border_b(1).border_color(t.border))
      .child(v_flex().flex_1().min_w(0).gap(2)
        .child(h_flex().min_w(0).gap(6).items_center()
          .child(div().min_w(0).truncate().font_semibold().child(row.name))
          .child(div().flex_none().text_size(11).text_color(color).child(label)))
        .child(div().truncate().text_size(12).text_color(t.muted)
          .child(`${background ? "Background · " : ""}${row.text || "No assignment"}`)))
      .child(v_flex().w(166).max_w_1_2().min_w(0).flex_shrink(1).gap(2).items_end()
        .child(div().text_size(12).child(cost))
        .child(div().max_w_full().truncate().text_size(11).text_color(t.muted).tooltip(model).child(model))))
    .child(svg(`mods/workspace-chrome/${background ? "file-text" : "terminal"}.svg`)
      .size(16).flex_none().text_color(open ? t.muted : t.dim));
}

export class CrewOverview {
  constructor(visible, canNavigate) {
    this.visible = visible;
    this.navigation = new CrewNavigation(canNavigate,
      (a, c) => this.context === c && activeSpace()?.id === a.space,
      a => activeBinding(a.space));
  }

  refresh(cx) {
    this.navigation.verifyFocus(cx);
    const space = activeSpace();
    if (this.context?.space !== space?.id) this.context = space ? {space: space.id, due: 0} : null;
    const c = this.context, showing = Boolean(c && this.visible());
    if (showing !== this.showing || (showing && this.shownContext !== c)) {
      this.showing = showing;
      this.shownContext = c;
      this.visit = {};
      if (showing) {
        c.due = 0; c.reopening = true; c.snapshot = null; c.empty = false;
      }
    }
    if (!showing || this.busy || Date.now() < c.due) return;
    this.busy = true;
    c.due = Date.now() + OVERVIEW_POLL_MS;
    const visit = this.visit;
    const current = () => this.context === c && this.visit === visit && this.visible() && activeSpace()?.id === c.space;
    cx.spawn(async cx => {
      try {
        const binding = await activeBinding(c.space);
        if (!current()) return;
        if (bindingKey(binding) !== bindingKey(c.binding)) {
          c.snapshot = null;
          c.focusError = null;
          c.stale = c.unavailable = false;
          this.completedFor = null;
        }
        c.binding = binding;
        c.reopening = false;
        c.empty = !binding || binding.ended;
        if (c.empty) { c.snapshot = null; c.stale = c.unavailable = false; return; }
        const snapshot = await panelData(binding, "snapshot");
        if (!current()) return;
        if (typeof snapshot.captain_terminal_id !== "string" || !snapshot.captain_terminal_id
            || snapshot.captain_terminal_id.includes("/")
            || (binding.address && snapshot.captain_terminal_id !== binding.address)) throw new Error("Invalid captain snapshot");
        const latest = await activeBinding(c.space);
        if (!current()) return;
        if (bindingKey(latest) !== bindingKey(binding)) {
          c.snapshot = null;
          c.unavailable = true;
          c.due = 0;
          return;
        }
        c.snapshot = snapshot;
        c.stale = c.unavailable = false;
      } catch {
        if (current()) { c.stale = Boolean(c.snapshot); c.unavailable = !c.snapshot; }
      } finally {
        this.busy = false;
        cx.notify();
      }
    });
    // Optional footer and tips must not hold up the live crew snapshot.
    if (!this.releaseBusy) {
      this.releaseBusy = true;
      cx.spawn(async cx => {
        try {
          const release = await releaseInfo();
          if (current()) this.release = release;
        } finally { this.releaseBusy = false; cx.notify(); }
      });
    }
    if (!this.notes && !this.notesBusy) {
      this.notesBusy = true;
      cx.spawn(async cx => {
        try {
          const notes = await emptyNotes();
          if (!current()) return;
          this.notes = notes;
          if (!this.currentNote && notes.length) {
            this.noteIndex = 0;
            this.currentNote = notes[0];
          }
        } finally { this.notesBusy = false; cx.notify(); }
      });
    }
  }

  nextNote(cx) {
    if (this.noteRequest || !this.visible()) return;
    this.noteRevision = (this.noteRevision ?? 0) + 1;
    const fallback = () => {
      const count = this.notes?.length ?? 0;
      for (let i = 1; i <= count; i++) {
        const index = ((this.noteIndex ?? -1) + i) % count;
        const note = this.notes[index];
        if (!sameNote(note, this.currentNote)) {
          this.noteIndex = index;
          this.currentNote = note;
          return;
        }
      }
    };
    const c = this.context, visit = this.visit, binding = c?.binding, request = {};
    if (!binding || !cx?.spawn) { fallback(); return; }
    this.noteRequest = request;
    const current = () => this.noteRequest === request && this.context === c && this.visit === visit
      && this.visible() && activeSpace()?.id === c.space && bindingKey(c.binding) === bindingKey(binding);
    try { cx.spawn(async cx => {
      try {
        const data = await panelData(binding, "note").catch(() => null);
        if (!current()) return;
        if (data?.source === "generated" && generatedNote(data.note) && !sameNote(data.note, this.currentNote)) {
          this.currentNote = data.note;
        } else fallback();
      } finally {
        if (this.noteRequest === request) this.noteRequest = null;
        cx.notify();
      }
    }); } catch {
      if (current()) fallback();
      if (this.noteRequest === request) this.noteRequest = null;
    }
  }

  emptyState(t) {
    const count = this.notes?.length ?? 0;
    // Rendering is read-only: only the Next tip click consumes a pool entry.
    const note = this.currentNote, c = this.context, visit = this.visit;
    const revision = this.noteRevision ?? 0, snapshot = c?.snapshot;
    if (!note) return div().text_color(t.muted).child("No crew.");
    const accent = t.ansi6 ?? "#89cdc5";
    return v_flex().id("crew-empty").flex_1().min_h(0).items_center().justify_center().overflow_hidden()
      .child(v_flex().id("crew-empty-note").w_full().max_w(318).flex_shrink(1).min_h(0).pb(48).gap(7)
        .items_center().text_center().overflow_y_scroll()
        .child(image("mods/captain-crew/empty-tip.svg").w(108).h(56).flex_none().mb(6))
        .child(div().flex_none().text_size(12).font_medium().text_color(accent)
          .child(note.kind === "tip" ? "Captain tip" : note.topic))
        .child(div().flex_none().text_size(16).font_semibold().whitespace_normal().child(note.title))
        .child(div().flex_none().text_size(13).text_color(t.muted).whitespace_normal().child(note.body))
        .when(count > 1 || Boolean(this.context?.binding), el => el.child(h_flex().id("crew-next-tip").flex_none().items_center().gap(4)
          .px(7).py(4).rounded(5).text_size(11).text_color(t.muted)
          .role("button").accessibility_label("Next tip").cursor_pointer().hover(el => el.bg(t.hover))
          .on_click((_e, cx) => {
            if ((this.noteRevision ?? 0) !== revision || this.context !== c || this.visit !== visit
                || c?.snapshot !== snapshot || !this.visible() || activeSpace()?.id !== c?.space) return;
            this.nextNote(cx); cx.notify();
          })
          .child("Next tip").child(chevron("right", t.muted)))));
  }

  releaseDisclosure(t) {
    const release = this.release;
    if (!release) return div();
    const open = this.openRelease === release.version;
    const heading = h_flex().id("crew-release-toggle").flex_none().gap(4).items_center().cursor_pointer()
      .text_color(t.muted).text_size(12).font_semibold()
      .on_click((_e, cx) => { this.openRelease = open ? null : release.version; cx.notify(); })
      .child(`What’s new in Captain ${release.version}`).child(chevron(open ? "down" : "right", t.muted));
    const section = v_flex().id("crew-release").mt_auto().px(2).gap(4).child(heading);
    if (open) {
      return section.flex_shrink(1).min_h(0)
        .child(div().id("crew-release-body").flex_shrink(1).min_h(0).max_h(260).pr(12)
          .overflow_y_scrollbar().mode("always").child(release.notes?.trim()
            ? TextView.markdown("captain-release-notes", release.notes).raw_html(false).selectable(true)
              .on_link_click((url, cx) => cx.open_url(url))
            : div().text_size(11).text_color(t.muted).child("Release notes unavailable.")));
    }
    const summary = releaseSummary(release.notes);
    return section.flex_none().when(Boolean(summary), el => el.child(div().truncate().text_size(11)
      .text_color(t.muted).child(summary)));
  }

  render(t, space = activeSpace()) {
    const c = this.context?.space === space?.id ? this.context : null;
    const all = space ? terminals() : [];
    const candidates = captainTerminals(space?.id, all), cached = cachedCaptain(c?.binding, candidates);
    const snapshot = (c?.binding?.address ? cached : !candidates.length) ? c?.snapshot : null;
    const captain = space && snapshot && {address: snapshot.captain_terminal_id, space: space.id};
    const rows = orderedCrew(snapshot ? [...snapshot.crew, ...snapshot.background]
      .filter(row => crewPresent(row, space.id, c.binding?.session, c.binding?.project, all)) : []);
    const labels = (candidates.length === 1 ? candidates[0] : cached)?.labels;
    const saved = !candidates.length && !c?.binding?.address && c?.binding;
    const count = labeledCrewCount(all, space?.id,
      labels?.["captain.session"] ?? saved?.session, labels?.["captain.project"] ?? saved?.project)
      + (snapshot?.background.length ?? 0);
    const body = v_flex().id("crew-overview").size_full().min_h(0).overflow_hidden().px(12).py(16).gap(14)
      .text_size(13).text_color(t.foreground);
    if (space) {
      body.child(v_flex().id("crew-overview-header").px(2).gap(4).flex_none()
        .child(h_flex().gap(7).items_center().text_size(11).text_color(t.muted)
          .child(spaceMark(t, space))
          .child(div().truncate().child(space.name)))
        .child(h_flex().gap(8).items_baseline()
          .child(div().flex_1().min_w(0).truncate().text_size(16).font_semibold().child(snapshot?.title || "Captain"))
          .when(Boolean(snapshot || count || c?.empty), el => el.child(div().flex_none().text_size(12).text_color(t.muted).child(`${count} crew`)))));
    }
    if (snapshot && (c.stale || c.focusError)) body.child(div().text_size(11).text_color(t.muted)
      .child(c.focusError || "Stale · Captain data unavailable"));
    if (rows.length) {
      const byTerminal = new Map(all.filter(k => k.address && !k.address.includes("/")).map(k => [k.address, k]));
      const completions = rows.filter(completed);
      const older = Math.max(0, completions.length - RECENT_COMPLETIONS);
      const expanded = this.completedFor === c;
      const visibleRows = expanded ? rows : rows.filter(row => !completed(row) || completions.indexOf(row) < RECENT_COMPLETIONS);
      const card = overviewCard(t, visibleRows.length * ROW_HEIGHT + (older ? 48 : 0));
      visibleRows.forEach((row, index) => {
        const terminal = byTerminal.get(row.terminal_id);
        const available = !c.stale && !c.reopening && row.incarnation_id && (row.execution === "background" || row.terminal_id);
        card.child(overviewRow(row, terminal?.program, t, available ? (_e, cx) => {
          if (this.context !== c || c.snapshot !== snapshot || c.stale || c.reopening
              || !this.visible() || activeSpace()?.id !== space.id
              || !crewPresent(row, space.id, c.binding.session, c.binding.project)) return;
          const current = captainTerminals(space.id);
          if (c.binding?.address ? !cachedCaptain(c.binding, current) : current.length) return;
          this.navigation.activate(captain, c, {...row, terminal}, cx);
        } : null, index < visibleRows.length - 1));
      });
      if (older) card.child(h_flex().id("crew-completed-toggle").h(48).flex_none().gap(6).items_center().justify_center()
        .role("button").accessibility_label(expanded ? "Show fewer completed crew" : `${older} more completed`)
        .cursor_pointer().hover(el => el.bg(t.hover)).on_click((_e, cx) => {
          if (this.context !== c) return;
          this.completedFor = expanded ? null : c;
          cx.notify();
        }).child(expanded ? "Show fewer completed" : `${older} more completed`)
        .child(chevron(expanded ? "down" : "right", t.muted)));
      body.child(card);
      if (count > rows.length) body.child(skeletonRows(t, count - rows.length));
    } else if (count && !c?.unavailable) {
      body.child(skeletonRows(t, count));
    } else if ((snapshot || c?.empty) && !c.stale && !c.unavailable) {
      body.child(this.emptyState(t));
    } else {
      body.child(div().text_color(t.muted).child(!space || c?.unavailable || c?.stale ? "Crew unavailable." : "Loading crew…"));
    }
    return body.child(this.releaseDisclosure(t));
  }
}
