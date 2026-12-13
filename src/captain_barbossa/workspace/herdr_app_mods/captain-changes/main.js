import { View, div } from "gpui-kit";
import { h_flex, Input, InputState, Scrollbar, v_flex, v_virtual_list } from "gpui-base";
import { appHome, checking, exec, focused, panes, props, readTextFile, settings, spaces, theme, watchFolder, window } from "herdr";

const POLL_MS = 10000;
const MAX_FILES = 1000;
const rowHeight = size => Math.ceil(size * 1.8);
const charWidth = size => size * 0.64;
const fontSize = () => Number(settings().font_size) || 14;

function location() {
  const space = spaces().find(s => s.active);
  const focus = focused();
  const pane = focus?.space === space?.id && focus?.pane ? panes().find(p => p.pane === focus.pane) : null;
  return { space: space?.id, cwd: pane?.cwd || space?.folder, on: space?.machine ?? null };
}

async function panelData({ cwd, on }, kind, args = []) {
  const raw = await readTextFile(`${appHome()}/data/captain-crew/captain.json`);
  if (!raw) throw new Error("Captain Changes is not configured.");
  const { argv } = JSON.parse(raw);
  if (!Array.isArray(argv) || !argv[0] || !argv.every(arg => typeof arg === "string")) {
    throw new Error("Invalid Captain command in the app registry.");
  }
  const result = await exec(argv[0], [...argv.slice(1), "panel-data", kind, ...args], { cwd, on, timeout: 15000 });
  let reply;
  try { reply = JSON.parse(result.stdout); }
  catch { throw new Error(result.stderr.trim() || "Captain did not return panel data."); }
  if (reply?.schema_version !== 1 || reply.kind !== kind || reply.session_id !== null) {
    throw new Error("Unsupported Captain panel-data response.");
  }
  if (result.code !== 0 || reply.ok !== true || !reply.data) {
    throw new Error(reply.error?.message || "Captain panel data is unavailable.");
  }
  return reply;
}

function diffRow({ kind, spans }, t, size) {
  const colors = { gutter: t.dim, hunk: t.muted, comment: t.muted, keyword: t.ansi5, string: t.ansi2, number: t.ansi3, call: t.ansi6 };
  const changed = kind === "+" ? t.ansi2 : t.ansi1;
  return h_flex().h(rowHeight(size)).w_full().flex_none().overflow_hidden().px(8)
    .when(kind === "+" || kind === "-", el => el.bg(changed + "18"))
    .when(kind === "@", el => el.bg(t.raised))
    .children(spans.map(([text, tone]) => div().flex_none().whitespace_nowrap()
      .text_color(colors[tone] ?? t.foreground)
      .when(tone === "word", el => el.bg(changed + "40").font_bold())
      .child(text)));
}

export default class Changes extends View {
  init(_props, cx) {
    this.files = []; this.rows = []; this.width = 80;
    this.input = InputState.new({ placeholder: "Commit message" });
    this.handle = cx.focus_handle();
    this.input.on("change", (_e, cx) => cx.notify());
    this.input.on("submit", (_e, cx) => this.commit(cx));
    this.input.on("focus", (_e, cx) => { this.typing = true; cx.notify(); });
    this.input.on("blur", (_e, cx) => { this.typing = false; cx.notify(); });
    if (!checking()) cx.timer.every(500, cx => this.refreshIfDue(cx));
  }

  current(context) {
    return this.context === context && context.key === JSON.stringify(location());
  }

  visit(place) {
    this.context?.watch?.cancel();
    this.context = { ...place, key: JSON.stringify(place), dirty: false, pollAt: 0, watchAt: 0 };
    this.root = null; this.files = []; this.rows = []; this.count = null;
    this.added = null; this.removed = null; this.open = null; this.closed = false;
    this.error = null; this.diffError = null; this.commitError = null;
    this.input.set_value("");
  }

  refreshIfDue(cx) {
    const context = this.context, active = window()?.active !== false;
    const refocused = active && this.active === false;
    this.active = active;
    if (!context || !this.current(context) || !active) return;
    if (refocused) context.pollAt = 0;
    const now = Date.now();
    if (now >= context.pollAt || (context.dirty && now >= context.watchAt)) this.refresh(context, cx);
  }

  watch(root, context, cx) {
    if (context.on || context.watchRoot === root) return;
    context.watch?.cancel();
    context.watchRoot = root;
    cx.spawn(async cx => {
      try {
        while (this.current(context) && context.watchRoot === root) {
          const watch = context.watch = watchFolder(root);
          const paths = await watch;
          if (paths.length && this.current(context) && context.watch === watch) {
            context.dirty = true;
            this.refreshIfDue(cx);
          }
        }
      } catch {
        if (context.watchRoot === root) context.watchRoot = null;
      }
    });
  }

  refresh(context, cx) {
    if (!context.cwd || context.loading || this.busy) return;
    context.loading = true;
    context.dirty = false;
    const started = Date.now();
    cx.spawn(async cx => {
      try {
        const { data, project_path: root } = await panelData(context, "changes");
        if (!this.current(context)) return;
        if (data.git_error) throw new Error(data.git_error);
        if (typeof root !== "string" || !root || !Array.isArray(data.changes)) {
          throw new Error("Invalid Captain changes response.");
        }
        if (this.root && this.root !== root) {
          this.open = null; this.closed = false;
          this.rows = []; this.diffError = null; this.commitError = null;
          this.input.set_value("");
        }
        this.root = root;
        this.watch(root, context, cx);
        this.count = data.files;
        this.added = data.added; this.removed = data.removed;
        this.files = data.changes.slice(0, MAX_FILES);
        this.error = null;
        if (!this.files.some(f => f.path === this.open)) {
          this.open = this.closed ? null : this.files[0]?.path ?? null;
          this.rows = []; this.diffError = null;
        }
        this.queueDiff(cx, true);
      } catch (error) {
        if (this.current(context)) this.error = String(error.message || error);
      } finally {
        context.loading = false;
        const finished = Date.now(), duration = finished - started;
        const delay = duration < 500 ? 0 : Math.min(60000, 5 * duration);
        context.watchAt = finished + delay;
        context.pollAt = finished + Math.max(POLL_MS, delay);
        cx.notify();
      }
    });
  }

  queueDiff(cx, reload = false) {
    const context = this.context, path = this.open, { width } = this;
    if (!path || !this.root || this.error) { context.diff = null; return; }
    if (!reload && context.diff?.path === path && context.diff.width === width) return;
    context.diff = { path, width, root: this.root };
    this.loadDiff(context, cx);
  }

  loadDiff(context, cx) {
    if (!context.diff || context.diffLoading) return;
    const request = context.diff;
    const { path, width, root } = request;
    context.diffLoading = true;
    this.diffError = null;
    const current = () => this.current(context) && context.diff === request;
    cx.spawn(async cx => {
      try {
        const { data, project_path } = await panelData({ cwd: root, on: context.on }, "diff", [`--path=${path}`, "--width", String(width)]);
        if (!current()) return;
        if (project_path !== root || data.path !== path || data.width !== width || !Array.isArray(data.rows)) {
          throw new Error("Invalid Captain diff response.");
        }
        this.rows = data.rows;
      } catch (error) {
        if (current()) { this.rows = []; this.diffError = String(error.message || error); }
      } finally {
        context.diffLoading = false;
        if (this.current(context) && context.diff !== request) this.loadDiff(context, cx);
        cx.notify();
      }
    });
  }

  measure({ width }, cx) {
    // Size events are in window pixels, not mod pixels. Leave room for padding and scrollbar.
    const measured = (width / (Number(settings().zoom) || 1) - 24) / charWidth(fontSize());
    const columns = Math.max(20, Math.min(500, Math.floor(measured)));
    if (columns !== this.width) { this.width = columns; this.queueDiff(cx); }
  }

  pick(path, cx) {
    this.open = this.open === path ? null : path;
    this.closed = !this.open;
    this.rows = []; this.diffError = null;
    this.queueDiff(cx);
    cx.notify();
  }

  canCommit() {
    return Boolean(this.input.value().trim() && this.root && !this.error && !this.busy && !this.context?.loading);
  }

  commit(cx) {
    const context = this.context;
    if (!context || !this.canCommit() || !this.current(context)) return;
    const root = this.root, message = this.input.value().trim();
    this.busy = true; this.commitError = null;
    cx.spawn(async cx => {
      try {
        // Recheck that the app's cwd still points to the displayed checkout before writing.
        const top = await exec("git", ["rev-parse", "--show-toplevel"], { cwd: context.cwd, on: context.on });
        if (!this.current(context)) return;
        if (top.code !== 0 || top.stdout.replace(/\r?\n$/, "") !== root) {
          throw new Error("The space's Git checkout changed. Refresh before committing.");
        }
        for (const args of [["add", "--all"], ["commit", "-m", message]]) {
          const result = await exec("git", args, { cwd: root, on: context.on });
          if (result.code !== 0) throw new Error((result.stderr || result.stdout).trim());
        }
        if (this.current(context)) this.input.set_value("");
      } catch (error) {
        if (this.current(context)) this.commitError = `Commit failed: ${error.message || error}`;
      } finally {
        this.busy = false;
        if (this.context) this.context.pollAt = 0;
        cx.notify();
      }
    });
    cx.notify();
  }

  fileRow(f, t) {
    const parts = f.path.split("/"), name = parts.pop();
    const status = f.status === "?" ? "A" : f.status;
    const color = status === "A" ? t.ansi2 : status === "D" || status === "U" ? t.ansi1 : t.blocked;
    return h_flex().id(`change-${f.path}`).h(28).flex_none().px(8).gap(8).items_center().rounded(7)
      .cursor_pointer().when(this.open === f.path, el => el.bg(t.selected)).hover(s => s.bg(t.hover))
      .on_click((_e, cx) => this.pick(f.path, cx))
      .child(div().w(14).text_size(11).text_color(color).child(status))
      .child(h_flex().flex_1().min_w(0).child(div().text_color(t.dim).truncate().child(parts.length ? parts.join("/") + "/" : ""))
        .child(div().max_w(260).min_w(0).truncate().child(name)))
      .when(f.added > 0, el => el.child(div().text_size(11).text_color(t.ansi2).child(`+${f.added}`)))
      .when(f.removed > 0, el => el.child(div().text_size(11).text_color(t.ansi1).child(`−${f.removed}`)));
  }

  panel(cx) {
    const t = theme(), size = fontSize(), bare = props()?.bare === true, enabled = this.canCommit();
    const previewMessage = this.diffError || (!this.open && this.files.length ? "Select a file to view its changes"
      : this.open && this.context.diffLoading && !this.rows.length ? "Loading diff…" : "");
    const summary = this.error ? (this.root ? `Refresh failed; showing last results: ${this.error}` : this.error)
      : this.count > this.files.length ? (this.files.length ? "Showing the first 1,000 changed files" : "Too many changes to list") : "";
    return v_flex().id("captain-changes").size_full().min_h(0).overflow_hidden().text_color(t.foreground).text_size(13)
      .when(!bare, el => el.rounded(10).bg(t.background).border_1().border_color(t.border))
      .track_focus(this.handle)
      .on_key_down((e, cx) => {
        if (e.key === "escape" && this.typing) { this.typing = false; this.handle.focus(); cx.stop_propagation(); cx.notify(); }
      })
      .child(h_flex().h(bare ? 32 : 42).flex_none().px(14).gap(8).items_center()
        .when(bare, el => el.text_size(12.5)).when(!bare, el => el.border_b(1).border_color(t.border))
        .child((bare ? div().font_medium() : div().font_semibold()).child("Changes"))
        .child(div().px(5).py(1).rounded(4).border_1().border_color(t.border).text_size(10).text_color(t.muted).child(`${this.count ?? "—"} files`))
        .child(div().flex_1())
        .when(this.added != null, el => el.child(div().text_size(11).text_color(t.ansi2).child(`+${this.added}`)))
        .when(this.removed != null, el => el.child(div().text_size(11).text_color(t.ansi1).child(`−${this.removed}`)))
        .child(div().id("changes-refresh").text_size(11).text_color(t.muted).cursor_pointer().child("Refresh")
          .on_click((_e, cx) => { this.refresh(this.context, cx); cx.notify(); })))
      .child(div().flex_1().min_h(44).max_h(this.files.length * 28 + 12).relative().border_b(1).border_color(t.border)
        .child(v_flex().id("changes-list").absolute().inset_0().overflow_y_scroll().p(6).children(this.files.map(f => this.fileRow(f, t))))
        .when(!this.files.length && !summary, el => el.child(div().p(8).text_color(t.dim).child(this.root ? "No uncommitted changes" : "No folder")))
        .child(Scrollbar.vertical("changes-list").absolute().inset_0()))
      .when(Boolean(summary), el => el.child(div().px(12).py(4).text_size(11).text_color(t.muted).child(summary)))
      .child(div().id("changes-viewport").flex_1().min_h(0).relative().font_family(settings().font_family ?? "JetBrains Mono").text_size(size)
        .on_size_change((size, cx) => this.measure(size, cx))
        .child(div().id("changes-diff-x").size_full().overflow_x_scrollbar()
          .child(div().w_full().min_w(this.width * charWidth(size) + 16).h_full()
            .child(v_virtual_list("changes-diff", this.rows.length, rowHeight(size), i => String(i),
              range => this.rows.slice(range.start, range.end).map(row => diffRow(row, t, size)))).size_full()))
        .child(Scrollbar.vertical("changes-diff").viewport_from_layout().absolute().inset_0())
        .when(Boolean(previewMessage), el => el.child(div().absolute().top(6).px(12).text_size(11).text_color(t.dim).child(previewMessage))))
      .when(Boolean(this.commitError), el => el.child(div().px(10).pb(8).text_size(11).text_color(t.ansi1).child(this.commitError)))
      .child(h_flex().flex_none().p(10).gap(8).border_t(1).border_color(t.border)
        .child(div().id("commit-message").flex_1().min_w(0).h(32).px(10).flex().items_center().rounded(8).border_1()
          .border_color(this.typing ? t.accent : t.border).cursor_text().on_mouse_down("left", (_e, cx) => cx.stop_propagation())
          .child(Input.new(this.input).h_full().text_size(12).text_color(t.foreground)))
        .child(div().id("commit").h(32).px(14).flex().items_center().rounded(8).bg(enabled ? t.solid : t.raised)
          .text_color(enabled ? t.solid_foreground : t.dim).text_size(12).when(enabled, el => el.cursor_pointer())
          .on_click((_e, cx) => this.commit(cx)).child(this.busy ? "Committing…" : "Commit")));
  }

  render(cx) {
    const place = location();
    if (this.context?.key !== JSON.stringify(place)) {
      this.visit(place);
      if (!checking()) this.refresh(this.context, cx);
    } else if (!checking()) this.refreshIfDue(cx);
    if (checking() || !this.context.loading || this.root || this.error) return this.panel(cx);
    return div().size_full().p(12).text_color(theme().muted).child("Captain changes loading…");
  }
}
