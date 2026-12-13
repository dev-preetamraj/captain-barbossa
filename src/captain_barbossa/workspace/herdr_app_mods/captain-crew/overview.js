import { div, image, svg } from "gpui-kit";
import { TextView, h_flex, v_flex } from "gpui-base";
import { appHome, readTextFile, spaces, terminals } from "herdr";
import { CrewNavigation, bindingFor, bindingKey, captainTerminals, panelData, spaceDotColor } from "./inline.js";

const OVERVIEW_POLL_MS = 3000;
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

async function releaseInfo() {
  try {
    const data = JSON.parse(await readTextFile(`${appHome()}/data/captain-crew/release.json`));
    return typeof data?.version === "string" && data.version.trim()
      && (data.notes === null || typeof data.notes === "string") ? data : null;
  } catch { return null; }
}

const chevron = (direction, color) => svg(`mods/workspace-chrome/chevron-${direction}.svg`)
  .size(12).flex_none().text_color(color);

function overviewRow(row, program, t, open) {
  const [state, color] = Object.hasOwn(crewStates, row.state) ? crewStates[row.state] : ["Unknown", "#bac5d6"];
  const background = row.execution === "background";
  const icon = background ? div().text_size(18).text_color(color).child("▤")
    : program?.icon ? (program.tint ? svg(program.icon).text_color(t.foreground) : image(program.icon)).size(17)
      : div().text_size(13).text_color(t.foreground).child(row.name.slice(0, 1));
  return h_flex().id(`crew-overview:${JSON.stringify([row.name, row.incarnation_id])}`)
    .px(14).py(14).gap(12).items_center()
    .when(Boolean(open), el => el.cursor_pointer().hover(el => el.bg(t.hover)).on_click(open))
    .child(h_flex().size(34).flex_none().rounded_full().border(2).border_color(color)
      .bg(t.background).items_center().justify_center().child(icon))
    .child(v_flex().flex_1().min_w(0).gap(2)
      .child(h_flex().gap(8).items_center()
        .child(div().truncate().font_semibold().child(row.name))
        .child(div().flex_none().text_size(11).text_color(color).child(state)))
      .child(div().truncate().text_size(12).text_color(t.muted).child(row.text || "No assignment")))
    .child(h_flex().gap(4).flex_none().items_center().text_size(11).text_color(open ? t.foreground : t.dim)
      .child(background ? "Report" : "Terminal").child(chevron("right", t.muted)));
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
    const space = this.visible() ? activeSpace() : null;
    if (this.context?.space !== space?.id) this.context = space ? {space: space.id, due: 0} : null;
    const c = this.context;
    if (!c || this.busy || Date.now() < c.due) return;
    this.busy = true;
    c.due = Date.now() + OVERVIEW_POLL_MS;
    const current = () => this.context === c && this.visible() && activeSpace()?.id === c.space;
    cx.spawn(async cx => {
      try {
        const release = await releaseInfo();
        if (!current()) return;
        this.release = release;
        const binding = await activeBinding(c.space);
        if (!current()) return;
        if (bindingKey(binding) !== bindingKey(c.binding)) {
          c.snapshot = null;
          c.focusError = null;
        }
        c.binding = binding;
        if (!binding || binding.ended) { c.snapshot = null; c.unavailable = true; return; }
        const snapshot = await panelData(binding, "snapshot");
        if (!current()) return;
        if (!Array.isArray(snapshot.crew) || !Array.isArray(snapshot.background)
            || typeof snapshot.captain_terminal_id !== "string" || !snapshot.captain_terminal_id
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
  }

  releaseDisclosure(t) {
    const release = this.release;
    if (!release) return div();
    const open = this.openRelease === release.version;
    const summary = release.notes?.split("\n").map(line => line.trim()).find(line => line && !line.startsWith("#"));
    const heading = h_flex().id("crew-release-toggle").gap(4).items_center().cursor_pointer()
      .text_color(t.muted).text_size(12).font_semibold()
      .on_click((_e, cx) => { this.openRelease = open ? null : release.version; cx.notify(); })
      .child(`What’s new in Captain ${release.version}`).child(chevron(open ? "down" : "right", t.muted));
    const section = v_flex().px(2).gap(4).flex_none().child(heading);
    if (open) {
      return section.child(release.notes?.trim()
        ? TextView.markdown("captain-release-notes", release.notes).raw_html(false).selectable(true)
          .on_link_click((url, cx) => cx.open_url(url))
        : div().text_size(11).text_color(t.muted).child("Release notes unavailable."));
    }
    return summary ? section.child(div().truncate().text_size(11).text_color(t.muted)
      .child(summary.replace(/^[-*+]\s+/, ""))) : section;
  }

  render(t, space = activeSpace()) {
    const c = this.context?.space === space?.id ? this.context : null;
    const snapshot = c?.snapshot;
    const captain = space && snapshot && {address: snapshot.captain_terminal_id, space: space.id};
    const body = v_flex().id("crew-overview").size_full().min_h(0).overflow_y_scroll().px(12).py(16).gap(14)
      .text_size(13).text_color(t.foreground);
    if (space) {
      body.child(v_flex().px(2).gap(4).flex_none()
        .child(h_flex().gap(7).items_center().text_size(11).text_color(t.muted)
          .child(div().size(7).flex_none().rounded(2).bg(spaceDotColor(t, space)))
          .child(div().truncate().child(space.name)))
        .child(div().truncate().text_size(16).font_semibold().child(snapshot?.title || "Captain")));
    }
    if (c?.stale || c?.focusError) body.child(div().text_size(11).text_color(t.muted)
      .child(c.focusError || "Stale · Captain data unavailable"));
    const rows = snapshot ? [...snapshot.crew, ...snapshot.background] : [];
    if (rows.length) {
      const byTerminal = new Map(terminals().filter(k => k.address && !k.address.includes("/")).map(k => [k.address, k]));
      const card = v_flex().flex_none().rounded(10).border(1).border_color(t.border).bg(t.raised).overflow_hidden();
      rows.forEach((row, i) => {
        if (i) card.child(div().ml(62).h(1).bg(t.border));
        const terminal = byTerminal.get(row.terminal_id);
        const available = !c.stale && row.incarnation_id && (row.execution === "background" || row.terminal_id);
        card.child(overviewRow(row, terminal?.program, t, available ? (_e, cx) => {
          if (this.context === c && c.snapshot === snapshot && !c.stale && this.visible() && activeSpace()?.id === space.id) {
            this.navigation.activate(captain, c, {...row, terminal}, cx);
          }
        } : null));
      });
      body.child(card);
    } else {
      body.child(div().text_color(t.muted).child(!space || c?.unavailable || snapshot ? "Crew unavailable." : "Loading crew…"));
    }
    return body.child(this.releaseDisclosure(t));
  }
}
