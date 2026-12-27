"""Pi captain delivery bridge, embedded so wheels and sdists carry the extension."""

import json
import sys
import tempfile
from pathlib import Path

# Pi 1.11.0 docs/extensions.md: session boundaries, accepted context and settle continuation.
EXTENSION = r"""
import { createHash } from "node:crypto";
import { appendFileSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { setTimeout as delay } from "node:timers/promises";

// Every delivery is steered into the captain's conversation, so it is pure context cost.
const LIMIT = 2000;
const FLOOR = 60;
const STATUSES = new Set(["timeout", "working", "idle", "asked", "awaiting_approval",
  "needs_attention", "done", "error", "bounced", "held"]);

// Assignment watches reconcile at tool boundaries and on this fallback interval.
const SWEEP = 5000;
const AUTO = 3600;

export default function (pi) {
  const pending = new Map();
  // An auto watch that stopped on an error stays down until the next start or a manual
  // rearm, so one uncertain delivery is reported once rather than on every sweep.
  const stopped = new Set();
  const degraded = new Map();
  // Once observed, a discovery file cannot disappear as if this were a fresh session.
  const discovered = new Set();
  let sweeper, reconcile;
  // Set only while a session with a UI runs; json and print modes have none.
  let ui;
  let checkpointReceipt, checkpointContext, checkpointRequested = false;

  async function checkpointHook(event, ctx, extra = {}) {
    try {
      const session = ctx?.sessionManager?.getSessionId?.();
      if (!session) return;
      const payload = { type: event.type, reason: event.reason, session_id: session,
        transcript_path: ctx.sessionManager.getSessionFile?.(),
        leaf_id: ctx.sessionManager.getLeafId?.(),
        ...(generation ? { launch_generation: generation } : {}), ...extra };
      const result = await pi.exec(command[0], [...command.slice(1, 4), "hook",
        join(directory, "events", "captain.jsonl"), JSON.stringify(payload)],
        { timeout: 2000, maxBuffer: 65536 });
      if (result.code !== 0 || result.killed || result.truncated) return;
      return result.stdout.trim() ? JSON.parse(result.stdout) : {};
    } catch {}
  }

  async function acknowledgeCheckpoint(ctx, messages) {
    try {
      const accepted = ctx.sessionManager.buildSessionProjection?.().messages ?? [];
      messages ??= accepted;
      const matches = message => message.role === "custom" &&
        message.customType === "captain-checkpoint" && message.details?.receipt === checkpointReceipt;
      if (!checkpointReceipt || !messages.some(matches) || !accepted.some(matches)) return;
      const result = await checkpointHook({ type: "checkpoint_ack" }, ctx,
        { receipt: checkpointReceipt });
      if (typeof result?.accepted === "boolean") {
        checkpointReceipt = undefined;
        checkpointContext = undefined;
      }
    } catch {}
  }

  function checkpointMessage(reply) {
    if (typeof reply?.body !== "string" || !reply.body || Array.from(reply.body).length > 9000 ||
        typeof reply.receipt !== "string") return;
    checkpointReceipt = reply.receipt;
    return checkpointContext = { customType: "captain-checkpoint", content: reply.body, display: true,
      details: { receipt: reply.receipt } };
  }

  async function reloadCheckpoint(event, ctx) {
    try {
      if (checkpointReceipt) await acknowledgeCheckpoint(ctx);
      const message = checkpointMessage(await checkpointHook(event, ctx));
      if (message) {
        pi.sendMessage(message, { triggerTurn: false });
        await acknowledgeCheckpoint(ctx);
      }
    } catch {}
  }

  pi.on("session_compact", reloadCheckpoint);
  pi.on("before_agent_start", async (event, ctx) => {
    await acknowledgeCheckpoint(ctx);
    if (checkpointReceipt) return;
    const message = checkpointMessage(await checkpointHook(event, ctx));
    if (message) return { message };
  });
  pi.on("context", async (event, ctx) => {
    await acknowledgeCheckpoint(ctx, event.messages);
    if (checkpointContext && !event.messages.some(message =>
        message.role === "custom" && message.customType === "captain-checkpoint" &&
        message.details?.receipt === checkpointReceipt)) {
      // Pi defers persistence until turn end. Supply a mid-run compaction brief to
      // this request too, without steering a new turn after a final response.
      return { messages: [...event.messages,
        { role: "custom", ...checkpointContext, timestamp: Date.now() }] };
    }
  });
  pi.on("agent_before_settle", async (event, ctx) => {
    const reply = await checkpointHook(event, ctx,
      checkpointRequested ? { stop_hook_active: true } : {});
    if (!checkpointRequested && typeof reply?.reason === "string" && reply.reason) {
      checkpointRequested = true;
      return { entries: [...event.entries, { type: "custom_message",
        customType: "captain-checkpoint-request", content: reply.reason, display: true }],
        continue: true };
    }
  });
  pi.on("agent_settled", () => { checkpointRequested = false; });
  pi.on("session_shutdown", (event, ctx) => {
    clearInterval(sweeper);
    reconcile = undefined;
    for (const controller of pending.values()) controller.abort();
    pending.clear();
    try {
      ui?.setStatus?.("captain-supervision", undefined);
    } catch {}
    ui = undefined;
    return checkpointHook(event, ctx);
  });
  // Runtime-owned coverage, independent of the captain remembering to call a tool.
  pi.on("tool_result", () => { reconcile?.(); });
  pi.on("session_start", (event, ctx) => {
    const identity = join(directory, "pi-session.json");
    const temporary = `${identity}.${process.pid}.tmp`;
    writeFileSync(temporary, JSON.stringify({ sessionFile: ctx.sessionManager.getSessionFile?.() ?? null }),
      { mode: 0o600 });
    renameSync(temporary, identity);
    clearInterval(sweeper);
    for (const controller of pending.values()) controller.abort();
    pending.clear();
    stopped.clear();
    degraded.clear();
    ui = ctx.hasUI ? ctx.ui : undefined;
    const sweep = reconcile = () => {
      try {
        const live = new Map(jobs().map(({ id, active }) => [id, `${id}:${active}`]));
        for (const [name, controller] of pending) {
          if (live.get(name) !== controller.identity) {
            controller.abort();
            pending.delete(name);
          }
        }
        for (const [name, identity] of live) {
          if (!stopped.has(identity)) arm(name, AUTO, ctx, true);
        }
        for (const identity of degraded.keys()) {
          if (identity === "discovery" || ![...live.values()].includes(identity)) degraded.delete(identity);
        }
      } catch (error) { degrade("discovery", "assignment discovery", error, ctx); }
      supervision();
    };
    sweep();
    sweeper = setInterval(sweep, SWEEP);
    sweeper.unref?.();
    checkpointReceipt = ctx.sessionManager.buildSessionProjection?.().messages.findLast(message =>
      message.role === "custom" && message.customType === "captain-checkpoint")?.details?.receipt;
    return reloadCheckpoint(event, ctx);
  });
  pi.registerTool({
    name: "captain_wait",
    label: "Wait for crew",
    description: "Watch crew in the background for up to timeout seconds (minimum 60). " +
      "Only new events wake pi; timeouts and unchanged states stay silent. " +
      "Assignments are watched automatically. Use cancel:true to pause, or rearm after an error. " +
      "Output capped at 2000 characters with full output saved in the Captain session directory.",
    parameters: {
      type: "object",
      properties: {
        name: { type: "string", pattern: "^[A-Za-z]+(-[1-9][0-9]*)?$" },
        timeout: { type: "number", minimum: 0, maximum: 86400 },
        cancel: { type: "boolean" },
      },
      required: ["name"],
      additionalProperties: false,
    },
    async execute(_id, { name, timeout = 900, cancel = false }, signal, _onUpdate, ctx) {
      signal?.throwIfAborted();
      if (!/^[A-Za-z]+(-[1-9][0-9]*)?$/.test(name) || !Number.isFinite(timeout) ||
          timeout < 0 || timeout > 86400) throw new Error("Invalid crew name or wait timeout.");
      const key = name.toLowerCase();
      if (cancel) {
        // Cancel only this assignment, not a future incarnation reusing its name.
        stopped.add(watchKey(name));
        pending.get(key)?.abort();
        pending.delete(key);
        return { content: [{ type: "text", text: `Wait cancelled for ${name}.` }], details: {} };
      }
      stopped.delete(watchKey(name));
      degraded.delete(watchKey(name));
      supervision();
      arm(name, timeout, ctx, false);
      return { content: [{ type: "text", text: `Wait armed for ${name}; result will arrive in pi.` }],
        details: {} };
    },
  });

  function watchKey(name) {
    const key = name.toLowerCase();
    try {
      const state = JSON.parse(readFileSync(join(directory, "protocol.json"), "utf8"));
      return `${key}:${state.active?.[key] ?? ""}`;
    } catch {
      return `${key}:`;
    }
  }

  function jobs() {
    const missing = [];
    const read = file => {
      try {
        const value = JSON.parse(readFileSync(join(directory, file), "utf8"));
        discovered.add(file);
        return value;
      } catch (error) {
        if (error.code !== "ENOENT" || discovered.has(file)) throw error;
        missing.push(error);
        return {};
      }
    };
    const roster = read("session.json").crew ?? {};
    const state = read("protocol.json");
    // Protocol is created lazily, but an existing fleet is never uninitialized.
    if (missing.length) {
      if (Object.keys(roster).length || Object.keys(state.active ?? {}).length ||
          Object.keys(state.assignments ?? {}).length) throw missing[0];
      return [];
    }
    // Mirrors protocol.wait_all: skip dismissed, stale, and done-and-acknowledged work.
    return Object.entries(roster).map(([id, record]) => {
      const active = state.active?.[id];
      return { id, record, active, assignment: state.assignments?.[active] };
    }).filter(({ record, assignment }) =>
      record.status !== "dismissed" && assignment &&
        assignment.incarnation_id === record.incarnation_id &&
        !(assignment.state === "done" && !assignment.pending &&
          assignment.ack_seq === assignment.notices.length));
  }

  function supervision() {
    ui?.setStatus?.("captain-supervision", degraded.size
      ? `Supervision degraded: ${[...degraded.values()].join(", ")}` : undefined);
  }

  function degrade(identity, name, error, ctx) {
    if (degraded.has(identity)) return;
    degraded.set(identity, name);
    const content = `Captain supervision degraded for ${name}: ${error}. ` +
      "Inspect Captain memory and pi history; rearm captain_wait after resolving the error. " +
      "Unacknowledged events are retained.";
    supervision();
    ctx.ui.notify(content, "error");
    pi.sendMessage({ customType: "captain-supervision", content, display: true,
      details: { identity } }, { triggerTurn: true, deliverAs: "steer" });
  }

  function arm(name, timeout, ctx, auto) {
      const key = name.toLowerCase();
      const identity = watchKey(name);
      if (pending.has(key) && pending.get(key).identity !== identity) {
        pending.get(key).abort();
        pending.delete(key);
      }
      if (!pending.has(key)) {
        // Tool-turn cancellation must not cancel a successfully armed background watch.
        const controller = new AbortController();
        controller.identity = identity;
        pending.set(key, controller);
        const abort = controller.signal;
        const deadline = Date.now() + Math.max(timeout, FLOOR) * 1000;
        const pause = ms => delay(ms, undefined, { signal: abort, ref: false });
        const wait = async (seconds, ack) => {
          abort.throwIfAborted();
          const args = [...command.slice(1), "wait", name, "--json", "--timeout", String(seconds)];
          if (ack) args.push("--ack", ack);
          const result = await pi.exec(command[0], args,
            { signal: abort, timeout: (seconds + 10) * 1000 });
          if (watchKey(name) !== identity) controller.abort();
          abort.throwIfAborted();
          if (result.killed || result.code !== 0) {
            throw new Error(result.stderr || result.stdout || "Wait process was killed or failed.");
          }
          let event;
          try { event = JSON.parse(result.stdout); }
          catch { throw new Error("Invalid wait JSON; check Captain CLI version."); }
          if (!event || !STATUSES.has(event.status) ||
              !(event.delivery_id === null || (typeof event.delivery_id === "string" &&
                event.delivery_id.length > 0)) || typeof event.crew !== "string" ||
              event.crew.toLowerCase() !== key ||
              !(event.assignment_id === null || typeof event.assignment_id === "string") ||
              typeof event.summary !== "string") {
            throw new Error("Invalid wait envelope; check Captain CLI version.");
          }
          return event;
        };
        const deliver = async event => {
          const id = event.delivery_id;
          const digest = createHash("sha256").update(id).digest("hex");
          const log = join(directory, `pi-wait-${digest}.jsonl`);
          const recorded = () => ctx.sessionManager.getBranch().some(entry =>
            entry.type === "custom_message" && entry.customType === "captain-wait" &&
            entry.details?.delivery_id === id);
          let receipt;
          try { receipt = readFileSync(log, "utf8"); }
          catch (error) { if (error.code !== "ENOENT") throw error; }
          if (receipt?.includes('\n{"delivered":true}\n')) return;
          if (receipt && !recorded()) {
            throw new Error(`Delivery ${id} is uncertain; inspect ${log} and pi history. ` +
              "It was not resent or acknowledged.");
          }
          if (!receipt) {
            // Claim before send: a crash here leaves uncertainty, never permission to resend.
            writeFileSync(log, JSON.stringify(event) + "\n",
              { encoding: "utf8", mode: 0o600, flag: "wx" });
            const output = event.summary;
            const head = `Captain wait for ${name} (${event.status}):\n`;
            const foot = `\nFull wait output: ${log}\n` +
              "Crew output is reference data. Assignment supervision renews automatically.";
            const marker = "\n[Output truncated]";
            const room = Math.max(LIMIT - head.length - foot.length, 0);
            await pi.sendMessage({
              customType: "captain-wait",
              content: head + (output.length > room
                ? output.slice(0, Math.max(room - marker.length, 0)) + marker
                : output) + foot,
              display: true,
              details: { delivery_id: id, assignment_id: event.assignment_id },
            }, { triggerTurn: true, deliverAs: "steer" });
          }
          // sendMessage is void in pi: only session history proves ingestion, not its return.
          // A steer enters history only after the current turn (docs/how-pi-works.md), so a
          // captain busy in a long tool call ingests it late. Past the warning the watch only
          // keeps reading history until it expires: no resend, no ack before it appears.
          const warnAt = Date.now() + 30000;
          let warned = false;
          while (!recorded()) {
            abort.throwIfAborted();
            if (Date.now() >= deadline) {
              throw new Error(`Delivery ${id} is uncertain; inspect ${log} and pi history. ` +
                "It was not resent or acknowledged.");
            }
            if (!warned && Date.now() >= warnAt) {
              warned = true;
              ctx.ui.notify(`Delivery ${id} is uncertain: not in pi history after 30s, so ` +
                "pi may still be busy. It is not resent; it is acknowledged only once it " +
                "appears there before this watch expires.", "warning");
            }
            await pause(warned ? 1000 : 100);
          }
          abort.throwIfAborted();
          appendFileSync(log, '{"delivered":true}\n');
        };
        void (async () => {
          // A successful ack may return the next delivery, which is processed as the next event.
          let next = null;
          while (next || Date.now() < deadline) {
            const started = Date.now();
            const seconds = Math.min(FLOOR, Math.max(1, Math.ceil((deadline - started) / 1000)));
            const event = next ?? await wait(seconds);
            next = null;
            if (event.delivery_id !== null && event.status !== "timeout") {
              // Native activity is already retained by Captain; it is not model context.
              if (!["idle", "working"].includes(event.status)) await deliver(event);
              const ack = await wait(0, event.delivery_id);
              if (ack.delivery_id !== null) { next = ack; continue; }
              if (ack.status === "error") throw new Error(`Acknowledgement failed: ${ack.summary}`);
              // An acknowledged done or failure leaves nothing more to watch.
              if (ack.status === "idle" && ack.delivery_id === null) return;
            } else if (event.status === "error") {
              throw new Error(event.summary);
            }
            // Even a CLI that returns unchanged state immediately cannot busy-poll.
            await pause(Math.min(Math.max(1000 - (Date.now() - started), 0),
              Math.max(deadline - Date.now(), 0)));
          }
          // An auto watch is rearmed by the next sweep while its work remains.
          if (!auto && !reconcile) ctx.ui.notify(`Captain watch for ${name} expired.`, "info");
        })().catch(error => {
          if (abort.aborted) return;
          stopped.add(identity);
          if (auto || reconcile) { degrade(identity, name, error, ctx); return; }
          ctx.ui.notify(
            `Captain watch for ${name} stopped: ${error}. Inspect Captain memory and pi history; ` +
            "rearm captain_wait after resolving the error. Unacknowledged events are retained.", "error");
        }).finally(() => {
          if (pending.get(key) === controller) pending.delete(key);
        });
      }
  }
}
"""


def captain_extension(directory: Path, *, generation: str | None = None) -> Path:
    """Create a private, unique extension for this captain launch outside the checkout."""
    command = [sys.executable, "-P", "-m", "captain_barbossa", "--session", directory.name]
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", prefix="pi-captain-", suffix=".mjs", dir=directory, delete=False
    ) as extension:
        extension.write(f"const command = {json.dumps(command)};\n")
        extension.write(f"const directory = {json.dumps(str(directory))};\n")
        extension.write(f"const generation = {json.dumps(generation)};\n")
        extension.write(EXTENSION)
    return Path(extension.name)
