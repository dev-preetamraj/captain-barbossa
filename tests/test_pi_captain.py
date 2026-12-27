"""Run the shipped pi extension with Node, without a model or Herdr session."""

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from captain_barbossa import cli
from captain_barbossa.commands import launch
from captain_barbossa.foundation import runtime, sessions
from captain_barbossa.native import instructions as instruction_prompts
from captain_barbossa.native import models
from captain_barbossa.native import pane as panes
from captain_barbossa.native.pane import Pane
from captain_barbossa.native.pi_captain import captain_extension
from tests.home_isolation import HERDR, SessionCase

HARNESS = r"""
import assert from "node:assert/strict";
import { readFileSync, readdirSync, statSync } from "node:fs";
import { dirname, join } from "node:path";
import { pathToFileURL } from "node:url";
import { mock } from "node:test";
mock.timers.enable({ apis: ["setTimeout", "setInterval", "Date"] });
const path = process.argv[2];
const { default: extension } = await import(pathToFileURL(path));
const calls = [], messages = [], notices = [];
const history = [];
let recordMessages = true;
let tool, shutdown, start, toolResult;
const checkpointHandlers = new Map();
const pi = {
  on(event, handler) {
    if (event === "session_start") start = handler;
    else if (event === "tool_result") toolResult = handler;
    else if (event === "session_shutdown") shutdown = handler;
    else {
      assert.ok(["session_compact", "before_agent_start", "context", "agent_before_settle", "agent_settled"].includes(event));
      checkpointHandlers.set(event, handler);
    }
  },
  registerTool(value) { tool = value; },
  exec(command, args, options) {
    return new Promise((resolve, reject) => calls.push({ command, args, options, resolve, reject }));
  },
  sendMessage(message, options) {
    messages.push({ message, options });
    if (recordMessages) history.push({ type: "custom_message", ...message });
  },
};
extension(pi);
assert.equal(tool.name, "captain_wait");
assert.equal(calls.length, 0);
const turn = new AbortController();
const arm = (name = "Jack", timeout, cancel = false) => tool.execute("id", { name, timeout, cancel },
  turn.signal, undefined, { ui: { notify: (...args) => notices.push(args) },
    sessionManager: { getBranch: () => history } });
const flush = () => new Promise(resolve => setImmediate(resolve));
const result = (summary = "focused tests passed", status = "done", delivery_id = "d1", crew = "Jack",
  assignment_id = "a1") => ({ stdout: JSON.stringify({ status, delivery_id, crew, assignment_id,
    summary }), stderr: "", code: 0 });
const tick = async (ms = 1000) => { mock.timers.tick(ms); await flush(); };
const ack = async () => { calls.at(-1).resolve(result("", "timeout", null)); await flush(); };
"""


# Background crew in each state.
JOBS = r"""
const { writeFileSync } = await import("node:fs");
const ctx = { hasUI: true, ui: { notify: (...args) => notices.push(args) },
  sessionManager: { getBranch: () => history } };
const crew = name => ({ name, incarnation_id: "i1", execution: "background", status: "started" });
const job = (state, extra = {}) => ({ incarnation_id: "i1", state, pending: null, ack_seq: 0,
  notices: [], original_task: "Find the\nslow path " + "x".repeat(80), ...extra });
const save = assignments => {
  writeFileSync(join(dirname(path), "session.json"), JSON.stringify({ crew: {
    jack: crew("Jack"), will: crew("Will"), gibbs: crew("Gibbs"), cotton: crew("Cotton"),
    elizabeth: { ...crew("Elizabeth"), execution: undefined } } }));
  writeFileSync(join(dirname(path), "protocol.json"), JSON.stringify({
    active: Object.fromEntries(Object.keys(assignments).map(id => [id, id])), assignments }));
};
save({ jack: job("working"), will: job("done", { notices: [{}] }),
  gibbs: job("done", { outcome: "lost", notices: [{}] }), cotton: job("done", { ack_seq: 1,
    notices: [{}] }), elizabeth: job("working") });
"""


@unittest.skipUnless(shutil.which("node"), "Node is required to execute pi extensions")
class PiCaptainTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.extension = captain_extension(self.directory)

    def run_js(self, script):
        result = subprocess.run(
            [shutil.which("node"), "--input-type=module", "-", str(self.extension)],
            input=HARNESS + script,
            cwd=self.directory,
            text=True,
            capture_output=True,
            timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_session_start_records_exact_native_identity_and_replacement(self):
        self.run_js(r"""
const identity = join(dirname(path), "pi-session.json");
for (const sessionFile of ["/tmp/first.jsonl", "/tmp/resumed.jsonl", undefined]) {
  start({}, { hasUI: false, sessionManager: { getSessionFile: () => sessionFile } });
  assert.deepEqual(JSON.parse(readFileSync(identity, "utf8")),
    { sessionFile: sessionFile ?? null });
  assert.equal(statSync(identity).mode & 0o777, 0o600);
  shutdown();
}
""")

    def test_checkpoint_compaction_reaches_next_context_without_starting_a_turn(self) -> None:
        self.run_js(r"""
const ctx = { hasUI: false, sessionManager: {
  getSessionId: () => "native", getSessionFile: () => "/tmp/native.jsonl",
  getLeafId: () => "leaf", getBranch: () => history,
  buildSessionProjection: () => ({ messages: history.map(entry => ({ ...entry, role: "custom" })) }),
} };
recordMessages = false;
const compact = checkpointHandlers.get("session_compact");
assert.equal(typeof compact, "function");
const delivery = compact({ type: "session_compact", reason: "threshold", secret: "never forward" }, ctx);
assert.equal(calls.length, 1);
const event = JSON.parse(calls[0].args.at(-1));
assert.deepEqual(event, { type: "session_compact", reason: "threshold", session_id: "native",
  transcript_path: "/tmp/native.jsonl", leaf_id: "leaf" });
assert.equal(calls[0].options.timeout, 2000);
calls[0].resolve({ code: 0, stdout: JSON.stringify({ body: "Bounded brief", receipt: "r1" }) });
await delivery;
assert.equal(calls.length, 1); // Queued is not accepted.
assert.equal(messages.length, 1);
assert.deepEqual(messages[0].options, { triggerTurn: false });
assert.equal(messages[0].message.customType, "captain-checkpoint");
const immediate = await checkpointHandlers.get("context")({ messages: [] }, ctx);
assert.equal(immediate.messages[0].content, "Bounded brief");
assert.equal(calls.length, 1); // Transient context is not a persisted receipt either.
const accepted = { role: "custom", ...messages[0].message };
history.push({ type: "custom_message", ...messages[0].message });
const context = checkpointHandlers.get("context")({ messages: [accepted] }, ctx);
assert.equal(calls.length, 2);
assert.equal(JSON.parse(calls[1].args.at(-1)).receipt, "r1");
calls[1].resolve({ code: 0, stdout: '{"accepted":true}' });
await context;
await checkpointHandlers.get("context")({ messages: [accepted] }, ctx);
assert.equal(calls.length, 2);
""")

    def test_pre_prompt_compaction_does_not_offer_a_second_unaccepted_brief(self) -> None:
        self.run_js(r"""
const ctx = { sessionManager: {
  getSessionId: () => "native", getSessionFile: () => "/tmp/native.jsonl",
  getLeafId: () => "leaf",
  buildSessionProjection: () => ({ messages: history.map(entry => ({ ...entry, role: "custom" })) }),
} };
let busy = false, pending = true;
const queued = [], events = [];
pi.sendMessage = (message, options) => {
  messages.push({ message, options });
  const entry = { type: "custom_message", ...message };
  (busy ? queued : history).push(entry);
};
pi.exec = async (_command, args) => {
  const event = JSON.parse(args.at(-1));
  events.push(event.type);
  const reply = event.type === "session_compact"
    ? { body: "Refined brief", receipt: "brief" }
    : event.type === "before_agent_start" && pending
      ? { body: "Duplicate late summary", receipt: "late" }
      : event.type === "checkpoint_ack" ? { accepted: true } : {};
  if (event.type === "checkpoint_ack") pending = false;
  return { code: 0, stdout: JSON.stringify(reply) };
};
async function runPrompt(compact) {
  // Pi _startRun marks busy before _prepareRun compacts and emits before_agent_start.
  busy = true;
  if (compact) await checkpointHandlers.get("session_compact")(
    { type: "session_compact", reason: "threshold" }, ctx);
  const prepared = await checkpointHandlers.get("before_agent_start")(
    { type: "before_agent_start" }, ctx);
  // _startRun flushes queued custom messages only after _prepareRun has returned.
  history.push(...queued.splice(0));
  const starting = prepared?.message ? [{ role: "custom", ...prepared.message }] : [];
  const request = [...ctx.sessionManager.buildSessionProjection().messages, ...starting];
  const result = await checkpointHandlers.get("context")({ messages: request }, ctx);
  busy = false;
  return result?.messages ?? request;
}
const request = await runPrompt(true);
assert.deepEqual(request.map(message => message.content), ["Refined brief"]);
assert.deepEqual(events, ["session_compact", "checkpoint_ack"]);
assert.equal(messages.length, 1);
assert.deepEqual(messages[0].options, { triggerTurn: false });
await runPrompt(false);
assert.deepEqual(events, ["session_compact", "checkpoint_ack", "before_agent_start"]);
assert.equal(pending, false);
""")

    def test_checkpoint_brief_limit_counts_unicode_code_points(self) -> None:
        self.run_js(r"""
const ctx = { sessionManager: {
  getSessionId: () => "native", getSessionFile: () => "/tmp/native.jsonl",
  buildSessionProjection: () => ({ messages: history.map(entry => ({ ...entry, role: "custom" })) }),
} };
for (const length of [9000, 9001]) {
  const body = "🐙".repeat(length);
  pi.exec = async (_command, args) => ({ code: 0, stdout: JSON.stringify(
    JSON.parse(args.at(-1)).type === "checkpoint_ack"
      ? { accepted: true } : { body, receipt: String(length) }) });
  await checkpointHandlers.get("session_compact")({ type: "session_compact" }, ctx);
  assert.equal(messages.length, 1);
}
assert.equal(Array.from(messages[0].message.content).length, 9000);
""")

    def test_checkpoint_request_continues_once_and_hook_failure_leaves_pi_running(self) -> None:
        self.run_js(r"""
const ctx = { sessionManager: { getSessionId: () => "native",
  getSessionFile: () => "/tmp/native.jsonl", getLeafId: () => "leaf" } };
const settle = checkpointHandlers.get("agent_before_settle");
assert.equal(typeof settle, "function");
const prior = { type: "custom", customType: "other", data: {} };
const first = settle({ type: "agent_before_settle", entries: [prior] }, ctx);
calls[0].resolve({ code: 0, stdout: '{"reason":"Save now"}' });
const response = await first;
assert.equal(response.continue, true);
assert.deepEqual(response.entries[0], prior);
assert.equal(response.entries[1].content, "Save now");
const second = settle({ type: "agent_before_settle", entries: [] }, ctx);
calls[1].resolve({ code: 0, stdout: '{"reason":"Must not loop"}' });
assert.equal(await second, undefined);
assert.equal(JSON.parse(calls[1].args.at(-1)).stop_hook_active, true);
checkpointHandlers.get("agent_settled")();
const failed = settle({ type: "agent_before_settle", entries: [] }, ctx);
calls[2].reject(new Error("hook unavailable"));
assert.equal(await failed, undefined);
assert.equal(messages.length, 0);
""")

    def test_wait_returns_immediately_deduplicates_and_delivers_to_pi(self):
        self.run_js(r"""
const armed = await arm();
assert.match(armed.content[0].text, /Wait armed/);
assert.equal(messages.length, 0);
await arm("jack");
await arm("Will", 7);
assert.equal(calls.length, 2);
assert.deepEqual(calls[0].args.slice(0, 4), ["-P", "-m", "captain_barbossa", "--session"]);
assert.deepEqual(calls[0].args.slice(-5), ["wait", "Jack", "--json", "--timeout", "60"]);
assert.deepEqual(calls[1].args.slice(-5), ["wait", "Will", "--json", "--timeout", "60"]);
assert.equal(calls[1].options.timeout, 70000);
turn.abort();
assert.equal(calls[0].options.signal.aborted, false);
calls[0].resolve(result());
await flush();
assert.equal(messages.length, 1);
assert.equal(messages[0].message.customType, "captain-wait");
assert.equal(messages[0].message.display, true);
assert.match(messages[0].message.content, /focused tests passed/);
assert.deepEqual(messages[0].options, { triggerTurn: true, deliverAs: "steer" });
assert.deepEqual(calls[2].args.slice(-4), ["--timeout", "0", "--ack", "d1"]);
shutdown();
assert.equal(calls[1].options.signal.aborted, true);
calls[1].resolve({ stdout: "late result", stderr: "", code: 0 });
await flush();
assert.equal(messages.length, 1);
assert.deepEqual(notices, []);
""")

    def test_blocked_followup_timeout_and_failure_can_each_be_rearmed(self):
        self.run_js(r"""
for (const [status, summary] of [["awaiting_approval", "permission needed"],
  ["done", "follow-up finished"]]) {
  await arm();
  calls.at(-1).resolve(result(summary, status, status));
  await flush();
  assert.ok(messages.at(-1).message.content.includes(summary));
  await ack();
  await arm("Jack", undefined, true);
}
assert.match(messages[0].message.content, /permission needed/);
assert.match(messages[1].message.content, /follow-up finished/);
for (const output of [{ stdout: "", stderr: "CLI failed", code: 1 },
  { stdout: "", stderr: "", code: 1, killed: true },
  { stdout: "not JSON", stderr: "", code: 0 }, result("", "bogus"),
  result("", "done", "id", "Will")]) {
  await arm();
  calls.at(-1).resolve(output);
  await flush();
  assert.equal(messages.length, 2);
  assert.match(notices.at(-1)[0], /stopped.*rearm captain_wait/);
}
await arm();
calls.at(-1).reject(new Error("spawn failed"));
await flush();
assert.match(notices.at(-1)[0], /spawn failed/);
await arm();
shutdown();
shutdown();
calls.at(-1).reject(new Error("cancelled"));
await flush();
assert.equal(messages.length, 2);
assert.equal(notices.length, 6);
""")

    def test_full_output_is_preserved_privately_and_context_is_bounded(self):
        self.run_js(r"""
const output = "crew report\n" + "x".repeat(20000) + "final line";
await arm();
calls[0].resolve(result(output));
await flush();
// The whole steered message, wrapper included, is what costs the captain context.
assert.ok(messages[0].message.content.length <= 2000);
assert.match(messages[0].message.content, /crew report/);
assert.match(messages[0].message.content, /Output truncated/);
const [log] = readdirSync(dirname(path)).filter(name => name.startsWith("pi-wait-"));
const logPath = join(dirname(path), log);
assert.equal(JSON.parse(readFileSync(logPath, "utf8").split("\n")[0]).summary, output);
assert.equal(statSync(logPath).mode & 0o777, 0o600);
assert.ok(messages[0].message.content.includes(logPath));
""")

    def test_a_background_wait_shorter_than_the_floor_is_raised_to_it(self):
        self.run_js(r"""
for (const [crew, timeout] of [["Jack", 0], ["Will", 5], ["Gibbs", 60], ["Cotton", 120]]) {
  await arm(crew, timeout);
  const armed = Number(calls.at(-1).args.at(-1));
  assert.equal(armed, 60);
  assert.equal(calls.at(-1).options.timeout, 70000);
}
""")

    def test_short_output_is_delivered_whole_without_a_truncation_marker(self):
        self.run_js(r"""
await arm();
calls[0].resolve(result("reported: done", "done"));
await flush();
assert.match(messages[0].message.content, /reported: done/);
assert.doesNotMatch(messages[0].message.content, /Output truncated/);
""")

    def test_cancelled_tool_does_not_start_a_wait(self):
        self.run_js(r"""
turn.abort();
await assert.rejects(arm(), /abort/i);
assert.equal(calls.length, 0);
""")

    def test_timeouts_and_unchanged_states_rearm_without_model_turns(self):
        self.run_js(r"""
await arm("Jack", 60);
for (const status of ["timeout", "working", "idle", "done"]) {
  const before = calls.length;
  calls.at(-1).resolve(result("unchanged", status, null));
  await flush();
  assert.equal(calls.length, before);
  await tick();
  assert.equal(calls.length, before + 1);
  assert.equal(messages.length, 0);
}
await tick(60000);
calls.at(-1).resolve(result("", "timeout", null));
await flush();
await tick();
assert.equal(messages.length, 0);
assert.match(notices.at(-1)[0], /expired/);
const before = calls.length;
await arm();
assert.equal(calls.length, before + 1);
await arm("Jack", undefined, true);
assert.equal(calls.at(-1).options.signal.aborted, true);
calls.at(-1).resolve(result());
await flush();
assert.equal(messages.length, 0);
""")

    def test_ack_waits_for_ingestion_and_duplicate_ids_survive_reload(self):
        self.run_js(r"""
recordMessages = false;
await arm();
calls[0].resolve(result());
await flush();
assert.equal(messages.length, 1);
assert.equal(calls.length, 1); // Queued is not delivered.
history.push({ type: "custom_message", ...messages[0].message });
await tick(100);
assert.deepEqual(calls.at(-1).args.slice(-2), ["--ack", "d1"]);
await ack();
shutdown();
extension(pi); // New extension state, same private delivery journal.
await arm();
calls.at(-1).resolve(result());
await flush();
assert.equal(messages.length, 1);
assert.deepEqual(calls.at(-1).args.slice(-2), ["--ack", "d1"]);
await ack();
await tick();
recordMessages = true;
calls.at(-1).resolve(result("new assignment done", "done", "d2", "Jack", "a2"));
await flush();
assert.equal(messages.length, 2);
assert.equal(messages[1].message.details.assignment_id, "a2");
""")

    def test_activity_events_are_acknowledged_without_messages_or_model_turns(self):
        self.run_js(r"""
recordMessages = false; // Telemetry never depends on pi history ingestion.
await arm();
for (const status of ["working", "working", "idle", "idle"]) {
  calls.at(-1).resolve(result("native activity only", status, status));
  await flush();
  assert.equal(messages.length, 0);
  assert.equal(messages.filter(entry => entry.options.triggerTurn).length, 0);
  assert.deepEqual(calls.at(-1).args.slice(-2), ["--ack", status]);
  await ack();
  await tick();
}
assert.deepEqual(history, []);
assert.equal(readdirSync(dirname(path)).some(name => name.startsWith("pi-wait-")), false);
assert.deepEqual(notices, []);
""")

    def test_bounced_and_held_notices_are_delivered_and_acknowledged(self):
        self.run_js(r"""
await arm();
calls[0].resolve(result("Mail to Jack bounced (m1): no route", "bounced", "d1"));
await flush();
assert.equal(messages.length, 1);
assert.match(messages[0].message.content, /Captain wait for Jack \(bounced\)/);
assert.deepEqual(calls.at(-1).args.slice(-2), ["--ack", "d1"]);
await ack();
await tick();
calls.at(-1).resolve(result("Mail to Jack (m2) has waited about 5 min", "held", "d2"));
await flush();
assert.equal(messages.length, 2);
assert.match(messages[1].message.content, /Captain wait for Jack \(held\)/);
assert.deepEqual(calls.at(-1).args.slice(-2), ["--ack", "d2"]);
await ack();
assert.deepEqual(notices, []);
await tick();
calls.at(-1).resolve(result("unknown", "bogus", "d3"));
await flush();
assert.match(notices.at(-1)[0], /Invalid wait envelope/);
assert.equal(messages.length, 2);
""")

    def test_unknown_send_is_retained_without_resend_or_ack(self):
        self.run_js(r"""
recordMessages = false;
await arm();
calls[0].resolve(result());
await flush();
await tick(30000);
assert.equal(messages.length, 1);
assert.equal(calls.length, 1);
assert.match(notices.at(-1)[0], /uncertain/);
shutdown();
extension(pi);
await arm();
calls.at(-1).resolve(result());
await flush();
assert.equal(messages.length, 1);
assert.equal(calls.some(call => call.args.includes("--ack")), false);
const [log] = readdirSync(dirname(path)).filter(name => name.startsWith("pi-wait-"));
assert.equal(JSON.parse(readFileSync(join(dirname(path), log), "utf8")).delivery_id, "d1");
assert.match(notices.at(-1)[0], /not resent or acknowledged/);
""")

    def test_an_ack_returning_the_next_error_delivery_is_delivered_and_acknowledged(self):
        self.run_js(r"""
await arm("Jack", 60);
calls[0].resolve(result("first", "done", "d1"));
await flush();
assert.deepEqual(calls.at(-1).args.slice(-2), ["--ack", "d1"]);
calls.at(-1).resolve(result("queued question", "error", "d2"));
await flush();
assert.equal(messages.length, 2);
assert.match(messages[1].message.content, /Captain wait for Jack \(error\):\nqueued question/);
assert.deepEqual(calls.at(-1).args.slice(-2), ["--ack", "d2"]);
await ack();
assert.equal(notices.filter(([, level]) => level === "error").length, 0);
""")

    def test_an_error_ack_without_a_delivery_still_stops_the_watch(self):
        self.run_js(r"""
await arm("Jack", 60);
calls[0].resolve(result("first", "done", "d1"));
await flush();
calls.at(-1).resolve(result("ack broke", "error", null));
await flush();
assert.equal(messages.length, 1);
assert.match(notices.at(-1)[0], /Acknowledgement failed: ack broke/);
assert.equal(notices.at(-1)[1], "error");
""")

    def test_send_throw_and_ack_failure_do_not_cause_redelivery(self):
        self.run_js(r"""
pi.sendMessage = () => { throw new Error("notification failed"); };
await arm();
calls[0].resolve(result());
await flush();
assert.equal(calls.length, 1);
assert.match(notices.at(-1)[0], /notification failed/);
await arm();
calls.at(-1).resolve(result());
await flush();
assert.equal(calls.length, 2);
assert.match(notices.at(-1)[0], /uncertain/);
pi.sendMessage = (message, options) => {
  messages.push({ message, options });
  history.push({ type: "custom_message", ...message });
};
await arm();
calls.at(-1).resolve(result("next", "done", "d2"));
await flush();
calls.at(-1).reject(new Error("ack timeout"));
await flush();
assert.match(notices.at(-1)[0], /ack timeout/);
await arm();
calls.at(-1).resolve(result("next", "done", "d2"));
await flush();
assert.equal(messages.length, 1);
assert.deepEqual(calls.at(-1).args.slice(-2), ["--ack", "d2"]);
""")

    def test_cancel_during_receipt_wait_retains_unknown_outcome(self):
        self.run_js(r"""
recordMessages = false;
await arm();
calls[0].resolve(result());
await flush();
await arm("Jack", undefined, true);
await flush();
await tick(30000);
assert.equal(messages.length, 1);
assert.equal(calls.length, 1);
assert.deepEqual(notices, []);
await arm();
calls.at(-1).resolve(result());
await flush();
assert.equal(messages.length, 1);
assert.match(notices.at(-1)[0], /uncertain/);
""")

    def test_all_crew_watches_arm_themselves_and_survive_reconnect(self):
        self.run_js(r"""
const { writeFileSync } = await import("node:fs");
const ctx = { ui: { notify: (...args) => notices.push(args) },
  sessionManager: { getBranch: () => history } };
const crew = (execution, status = "started") => ({ incarnation_id: "i1", execution, status });
const assignment = (state, ack_seq = 0, notices = []) => ({ incarnation_id: "i1", state,
  pending: null, ack_seq, notices });
const save = (roster, assignments) => {
  writeFileSync(join(dirname(path), "session.json"), JSON.stringify({ crew: roster }));
  writeFileSync(join(dirname(path), "protocol.json"), JSON.stringify({
    active: Object.fromEntries(Object.keys(assignments).map(id => [id, id])), assignments }));
};
save({ jack: crew("background"), will: crew(undefined), gibbs: crew("background", "dismissed"),
  cotton: crew("background") },
  { jack: assignment("working"), will: assignment("working"), gibbs: assignment("working"),
    cotton: assignment("done", 1, [{}]) });
start({ type: "session_start", reason: "startup" }, ctx);
// Both pane and background assignments are watched without model intervention.
assert.equal(calls.length, 2);
assert.equal(calls[1].args.at(-4), "will");
assert.deepEqual(calls[0].args.slice(-5), ["wait", "jack", "--json", "--timeout", "60"]);
calls[0].resolve(result("found the slow path", "done", "d1", "Jack"));
await flush();
assert.match(messages[0].message.content, /found the slow path/);
assert.deepEqual(calls[2].args.slice(-2), ["--ack", "d1"]);
calls[2].resolve(result("", "idle", null, "Jack"));
await flush();
// Acknowledged done ends the watch; the next sweep finds nothing left to arm.
save({ jack: crew("background") }, { jack: assignment("done", 1, [{}]) });
await tick(5000);
assert.equal(calls.length, 3);
assert.equal(calls[1].options.signal.aborted, true);
assert.deepEqual(notices, []);
// Reconnect: a new extension runtime restores the watch for an unresolved assignment.
shutdown();
save({ jack: crew("background") }, { jack: assignment("done", 0, [{}]) });
extension(pi);
start({ type: "session_start", reason: "resume" }, ctx);
assert.equal(calls.length, 4);
calls[3].resolve({ stdout: "", stderr: "boom", code: 1 });
await flush();
assert.match(notices.at(-1)[0], /boom/);
// A failed auto watch is reported once, not rearmed on every sweep.
await tick(5000);
assert.equal(calls.length, 4);
assert.equal(messages.filter(x => x.message.customType === "captain-supervision").length, 1);
shutdown();
""")

    def test_pane_coverage_reconciles_recruit_answer_expiry_and_reassignment(self):
        self.run_js(r"""
const { writeFileSync } = await import("node:fs");
const ctx = { ui: { notify: (...args) => notices.push(args) },
  sessionManager: { getBranch: () => history } };
const save = (id, state = "working") => {
  writeFileSync(join(dirname(path), "session.json"), JSON.stringify({ crew: {
    jack: { incarnation_id: "i1", status: "started" } } }));
  writeFileSync(join(dirname(path), "protocol.json"), JSON.stringify({ active: { jack: id },
    assignments: { [id]: { incarnation_id: "i1", state, pending: null,
      ack_seq: 0, notices: [] } } }));
};
start({}, ctx);
assert.equal(calls.length, 0);
save("a1");
toolResult(); // Recruiting through any native tool registers coverage immediately.
assert.equal(calls.length, 1);
toolResult();
await arm("Jack");
assert.equal(calls.length, 1); // No duplicate owner, including manual requests.
save("a1", "asked");
calls[0].resolve(result("question", "asked", "question"));
await flush();
calls[1].resolve(result("", "timeout", null));
await flush();
save("a1"); // Answering does not drop coverage or require an arming tool.
toolResult();
await tick();
assert.equal(calls.length, 3);
await tick(3600000);
calls[2].resolve(result("", "timeout", null));
await flush();
await tick(5000);
await tick(5000);
assert.equal(calls.length, 4); // Expiry renews without a model turn.
assert.equal(messages.length, 1);
save("a2");
toolResult();
assert.equal(calls[3].options.signal.aborted, true);
assert.equal(calls.length, 5);
calls[3].resolve(result("obsolete", "done", "obsolete"));
await flush();
assert.equal(messages.length, 1); // Late old-owner result is not delivered or acked.
shutdown();
assert.equal(calls[4].options.signal.aborted, true);
""")

    def test_pane_failure_has_persistent_degraded_status_and_one_model_notice(self):
        self.run_js(
            JOBS
            + r"""
save({ elizabeth: job("working") });
const statuses = [];
start({}, { ...ctx, ui: { ...ctx.ui, setStatus: (...args) => statuses.push(args) } });
calls[0].reject(new Error("watcher failed"));
await flush();
assert.match(statuses.at(-1)[1], /Supervision degraded: elizabeth/);
assert.equal(messages.length, 1);
assert.equal(messages[0].message.customType, "captain-supervision");
await tick(10000);
toolResult();
assert.equal(calls.length, 1);
assert.equal(messages.length, 1);
await arm("Elizabeth");
assert.equal(statuses.at(-1)[1], undefined);
assert.equal(calls.length, 2);
shutdown();
"""
        )

    def test_discovery_failure_is_visible_once_even_without_a_ui(self):
        self.run_js(r"""
const { writeFileSync } = await import("node:fs");
writeFileSync(join(dirname(path), "session.json"), "invalid JSON");
start({}, { hasUI: false, ui: { notify() {} },
  sessionManager: { getBranch: () => history } });
await tick(10000);
assert.equal(messages.length, 1);
assert.match(messages[0].message.content, /supervision degraded.*assignment discovery/);
writeFileSync(join(dirname(path), "session.json"), JSON.stringify({ crew: {} }));
writeFileSync(join(dirname(path), "protocol.json"), JSON.stringify({}));
toolResult();
assert.equal(calls.length, 0);
shutdown();
""")

    def test_initial_absent_discovery_state_is_silent_until_recruitment(self):
        for initial in ("neither", "session.json", "protocol.json"):
            with self.subTest(initial=initial):
                self.run_js(
                    f"const initial = {json.dumps(initial)};\n"
                    + JOBS
                    + r"""
const { unlinkSync } = await import("node:fs");
for (const file of ["session.json", "protocol.json"]) {
  if (file === initial) writeFileSync(join(dirname(path), file), "{}");
  else unlinkSync(join(dirname(path), file));
}
start({}, ctx);
await tick(10000);
toolResult();
assert.equal(calls.length, 0);
assert.deepEqual(messages, []);
assert.deepEqual(notices, []);
save({ jack: job("working") });
toolResult();
assert.equal(calls.length, 1);
shutdown();
"""
                )

    def test_missing_established_discovery_preserves_watch_and_recovers(self):
        for missing in ("session.json", "protocol.json"):
            with self.subTest(missing=missing):
                self.run_js(
                    f"const missing = {json.dumps(missing)};\n"
                    + JOBS
                    + r"""
const { unlinkSync } = await import("node:fs");
save({ jack: job("working") });
const statuses = [];
start({}, { ...ctx, ui: { ...ctx.ui, setStatus: (...args) => statuses.push(args) } });
const file = join(dirname(path), missing);
const original = readFileSync(file, "utf8");
unlinkSync(file);
toolResult();
await tick(10000);
assert.equal(calls.length, 1);
assert.equal(calls[0].options.signal.aborted, false);
assert.equal(messages.length, 1);
assert.equal(notices.length, 1);
assert.equal(messages[0].message.details.identity, "discovery");
assert.match(statuses.at(-1)[1], /assignment discovery/);
assert.equal(calls.some(call => call.args.includes("--ack")), false);
writeFileSync(file, original);
toolResult();
assert.equal(statuses.at(-1)[1], undefined);
assert.equal(calls.length, 1); // Recovery retains the existing owner.
recordMessages = false;
calls[0].resolve(result("retained notice", "done", missing));
await flush();
assert.equal(messages.length, 2);
assert.equal(calls.length, 1); // No acknowledgement before ingestion.
history.push({ type: "custom_message", ...messages[1].message });
await tick(100);
assert.deepEqual(calls.at(-1).args.slice(-2), ["--ack", missing]);
await ack();
// A later outage is a new degradation, not suppressed by the earlier warning.
unlinkSync(file);
toolResult();
assert.equal(messages.filter(x => x.message.customType === "captain-supervision").length, 2);
writeFileSync(file, original);
shutdown();
"""
                )

    def test_missing_protocol_during_wait_retains_notice_for_recovery(self):
        self.run_js(
            JOBS
            + r"""
const { unlinkSync } = await import("node:fs");
save({ jack: job("done", { notices: [{}] }) });
start({}, ctx);
const file = join(dirname(path), "protocol.json");
const original = readFileSync(file, "utf8");
unlinkSync(file);
toolResult();
calls[0].resolve(result("retained", "done", "retained"));
await flush();
assert.equal(calls.length, 1);
assert.equal(messages.length, 1); // Only discovery degradation; no unverified delivery.
assert.equal(calls.some(call => call.args.includes("--ack")), false);
writeFileSync(file, original);
toolResult();
assert.equal(calls.length, 2); // The interrupted watch rearms automatically.
calls[1].resolve(result("retained", "done", "retained"));
await flush();
assert.equal(messages.length, 2);
assert.deepEqual(calls.at(-1).args.slice(-2), ["--ack", "retained"]);
shutdown();
"""
        )

    def test_a_ui_session_never_sets_a_widget_and_still_watches_background_crew(self):
        self.run_js(
            JOBS
            + r"""
start({}, { ...ctx, mode: "tui", ui: { ...ctx.ui, setWidget() { throw new Error("widget"); } } });
await tick(5000);
toolResult();
assert.equal(calls.length, 4);
assert.equal(calls[0].args.at(-4), "jack");
assert.equal(calls[0].options.signal.aborted, false);
shutdown();
"""
        )

    def test_background_auto_sweep_uses_execution_with_a_skill_profile(self):
        self.run_js(r"""
const { writeFileSync } = await import("node:fs");
const ctx = { ui: { notify: (...args) => notices.push(args) },
  sessionManager: { getBranch: () => history } };
const record = { incarnation_id: "i1", provider: "codex", execution: "background",
  status: "started" };
const persisted = JSON.stringify({ crew: { jack: record } });
assert.doesNotMatch(persisted, /--background/);
writeFileSync(join(dirname(path), "session.json"), persisted);
writeFileSync(join(dirname(path), "protocol.json"), JSON.stringify({ active: { jack: "a1" },
  assignments: { a1: { incarnation_id: "i1", state: "working", pending: null,
    ack_seq: 0, notices: [] } } }));
start({ type: "session_start", reason: "startup" }, ctx);
assert.equal(calls.length, 1);
assert.deepEqual(calls[0].args.slice(-5), ["wait", "jack", "--json", "--timeout", "60"]);
shutdown();
""")

    def test_an_explicit_cancel_is_never_reversed_by_the_automatic_sweep(self):
        self.run_js(r"""
const { writeFileSync } = await import("node:fs");
const ctx = { ui: { notify: (...args) => notices.push(args) },
  sessionManager: { getBranch: () => history } };
const save = assignments => {
  writeFileSync(join(dirname(path), "session.json"), JSON.stringify({ crew: {
    jack: { incarnation_id: "i1", execution: "background", status: "started" } } }));
  writeFileSync(join(dirname(path), "protocol.json"), JSON.stringify({
    active: { jack: "x" }, assignments }));
};
save({});
start({ type: "session_start", reason: "startup" }, ctx);
assert.equal(calls.length, 0);
await arm("jack");  // armed by hand before the sweep would arm it
assert.equal(calls.length, 1);
save({ x: { incarnation_id: "i1", state: "working", pending: null, ack_seq: 0, notices: [] } });
await arm("jack", undefined, true);
assert.equal(calls[0].options.signal.aborted, true);
await tick(5000);
await tick(5000);
assert.equal(calls.length, 1);
await arm("jack");  // an explicit rearm lifts it
assert.equal(calls.length, 2);
shutdown();
""")

    def test_stopped_watches_do_not_suppress_a_new_incarnation_of_the_same_name(self):
        for stop in ("failure", "cancel"):
            with self.subTest(stop=stop):
                self.run_js(
                    f"const stop = {json.dumps(stop)};\n"
                    + r"""
const { writeFileSync } = await import("node:fs");
const ctx = { ui: { notify: (...args) => notices.push(args) },
  sessionManager: { getBranch: () => history } };
const save = incarnation => {
  writeFileSync(join(dirname(path), "session.json"), JSON.stringify({ crew: {
    jack: { incarnation_id: incarnation, execution: "background", status: "started" } } }));
  writeFileSync(join(dirname(path), "protocol.json"), JSON.stringify({
    active: { jack: incarnation }, assignments: {
      [incarnation]: { incarnation_id: incarnation, state: "working", pending: null,
        ack_seq: 0, notices: [] } } }));
};
save("old");
start({ type: "session_start", reason: "startup" }, ctx);
assert.equal(calls.length, 1);
if (stop === "failure") {
  calls[0].resolve({ stdout: "", stderr: "boom", code: 1 });
} else {
  await arm("Jack", undefined, true);
  assert.equal(calls[0].options.signal.aborted, true);
  calls[0].reject(new Error("cancelled"));
}
await flush();
await tick(5000);
assert.equal(calls.length, 1); // The old assignment stays stopped.
save("new"); // Dismiss old Jack and recruit another incarnation with a fresh assignment.
await tick(5000);
assert.equal(calls.length, 2);
assert.deepEqual(calls[1].args.slice(-5), ["wait", "jack", "--json", "--timeout", "60"]);
calls[1].resolve(result("new report", "done", `new-${stop}`, "Jack", "new"));
await flush();
const deliveries = messages.filter(x => x.message.customType === "captain-wait");
assert.equal(deliveries.length, 1);
assert.equal(deliveries[0].message.details.assignment_id, "new");
assert.deepEqual(calls.at(-1).args.slice(-2), ["--ack", `new-${stop}`]);
calls.at(-1).resolve(result("", "idle", null));
await flush();
shutdown();
"""
                )

    def test_auto_cancel_then_immediate_rearm_is_not_undone_by_late_abort(self):
        self.run_js(r"""
const { writeFileSync } = await import("node:fs");
const ctx = { ui: { notify: (...args) => notices.push(args) },
  sessionManager: { getBranch: () => history } };
writeFileSync(join(dirname(path), "session.json"), JSON.stringify({ crew: {
  jack: { incarnation_id: "i1", execution: "background", status: "started" } } }));
writeFileSync(join(dirname(path), "protocol.json"), JSON.stringify({ active: { jack: "a1" },
  assignments: { a1: { incarnation_id: "i1", state: "working", pending: null,
    ack_seq: 0, notices: [] } } }));
start({}, ctx);
await arm("Jack", undefined, true);
await tick(5000);
assert.equal(calls.length, 1);
await arm("Jack", 60);
assert.equal(calls.length, 2);
calls[0].reject(new Error("late abort"));
await flush();
await tick(60000);
calls[1].resolve(result("", "timeout", null));
await flush();
await tick(1000);
await tick(5000);
assert.equal(calls.length, 3); // Manual rearm expired; automatic renewal still works.
assert.equal(notices.filter(([, level]) => level === "error").length, 0);
shutdown();
""")

    def test_a_delivery_ingested_after_the_warning_is_acknowledged_without_resend(self):
        # The live incident: the captain sat in a 45s tool call, so the steered delivery
        # reached history about 40s after it was sent and the watch had already given up.
        self.run_js(r"""
const { writeFileSync } = await import("node:fs");
const ctx = { ui: { notify: (...args) => notices.push(args) },
  sessionManager: { getBranch: () => history } };
writeFileSync(join(dirname(path), "session.json"), JSON.stringify({ crew: {
  jack: { incarnation_id: "i1", execution: "background", status: "started" } } }));
writeFileSync(join(dirname(path), "protocol.json"), JSON.stringify({ active: { jack: "x" },
  assignments: { x: { incarnation_id: "i1", state: "done", pending: null, ack_seq: 0,
    notices: [{}] } } }));
recordMessages = false;  // pi is mid-turn: the steer is queued, not yet in history
start({ type: "session_start", reason: "startup" }, ctx);
calls[0].resolve(result("late report", "done", "d1", "Jack"));
await flush();
assert.equal(messages.length, 1);
await tick(30000);
assert.match(notices.at(-1)[0], /uncertain.*not resent/);
assert.equal(notices.at(-1)[1], "warning");
await tick(10000);
assert.equal(calls.length, 1);  // neither acknowledged nor waited on again
history.push({ type: "custom_message", ...messages[0].message });  // the turn ends
await tick(1000);
assert.deepEqual(calls.at(-1).args.slice(-2), ["--ack", "d1"]);
assert.equal(messages.length, 1);  // never resent
calls.at(-1).resolve(result("", "idle", null, "Jack"));
await flush();
const [log] = readdirSync(dirname(path)).filter(name => name.startsWith("pi-wait-"));
assert.match(readFileSync(join(dirname(path), log), "utf8"), /\{"delivered":true\}\n$/);
assert.equal(notices.filter(([, level]) => level === "error").length, 0);
shutdown();
""")

    def test_a_delivery_never_ingested_is_never_acknowledged_and_rearm_reconciles(self):
        self.run_js(r"""
const acked = () => calls.some(call => call.args.includes("--ack"));
recordMessages = false;
await arm("Jack", 60);
calls[0].resolve(result());
await flush();
await tick(30000);
assert.equal(notices.at(-1)[1], "warning");
await tick(31000);  // the watch expires with the delivery still absent
assert.match(notices.at(-1)[0], /uncertain.*not resent or acknowledged/);
assert.equal(notices.at(-1)[1], "error");
assert.equal(acked(), false);
// A fresh delivery whose watch is cancelled while it waits for history acknowledges
// nothing either, now or later.
await arm("Will", 60);
calls.at(-1).resolve(result("will report", "done", "d2", "Will"));
await flush();
await tick(30000);
await arm("Will", undefined, true);
history.push({ type: "custom_message", ...messages[1].message });
await tick(30000);
assert.equal(acked(), false);
// Once pi has ingested it, an explicit rearm acknowledges it without resending.
await arm("Will");
calls.at(-1).resolve(result("will report", "done", "d2", "Will"));
await flush();
assert.deepEqual(calls.at(-1).args.slice(-2), ["--ack", "d2"]);
assert.equal(messages.length, 2);
""")

    def test_generated_extensions_preserve_previous_launches(self):
        original = self.extension.read_bytes()
        second = captain_extension(self.directory)
        self.assertNotEqual(second, self.extension)
        self.assertEqual(self.extension.read_bytes(), original)
        self.assertEqual(second.stat().st_mode & 0o777, 0o600)

    def test_installed_pi_loads_schema_and_delivers_busy_and_idle_messages(self):
        binary = shutil.which("pi")
        if not binary:
            self.skipTest("pi is not installed")
        package = Path(binary).resolve().parents[2]
        loader = package / "dist/core/extensions/loader.js"
        if not loader.exists():
            self.skipTest("pi install does not expose its extension loader")
        self.run_js(
            f"const packagePath = {json.dumps(str(package))};\n"
            + r"""
const { loadExtensions } = await import(pathToFileURL(join(packagePath,
  "dist/core/extensions/loader.js")));
const { AgentSession } = await import(pathToFileURL(join(packagePath,
  "dist/core/agent-session.js")));
const { validateToolArguments } = await import(pathToFileURL(join(packagePath,
  "node_modules/@earendil-works/pi-ai/dist/utils/validation.js")));
const loaded = await loadExtensions([path], dirname(path));
assert.deepEqual(loaded.errors, []);
const definition = loaded.extensions[0].tools.get("captain_wait").definition;
assert.ok(definition);
for (const args of [{ name: "Jack" }, { name: "Jack-2", timeout: 0 }]) {
  assert.deepEqual(validateToolArguments(definition, { arguments: args }), args);
}
for (const args of [{ name: "--help" }, { name: "Jack; false" },
  { name: "Jack", timeout: -1 }, { name: "Jack", timeout: Infinity }]) {
  assert.throws(() => validateToolArguments(definition, { arguments: args }));
}
await arm();
calls[0].resolve(result("reported: FIN"));
await flush();
const { message, options } = messages[0];
for (const busy of [true, false]) {
  let delivered;
  await AgentSession.prototype.sendCustomMessage.call({
    isStreaming: busy,
    agent: { steer(value) { delivered = value; } },
    async _startRun(value) {
      assert.equal(value.messageType, "custom");
      assert.equal(busy, false);
      delivered = value.message;
    },
  }, message, options);
  assert.equal(delivered.role, "custom");
  assert.match(delivered.content, /reported: FIN/);
}
"""
        )


class PiCaptainLaunchTests(SessionCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, HERDR))
        self.enterContext(patch.object(panes, "READY_POLLS", 1))
        # nudge_block/nudge read a realistic agent status these ad hoc herdr fakes don't model;
        # a mail doorbell is not what these tests exercise, so give delivery a clean ring by
        # default. test_submit.py covers nudge_block/nudge themselves against real fakes.
        self.enterContext(patch.object(Pane, "nudge_block", return_value=None))
        self.enterContext(patch.object(Pane, "nudge"))
        self.directory, self.meta = sessions.session(self.project, self.pane, create=True)
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def args(self, *args):
        return cli.parser().parse_args(["--session", self.meta["id"], *args])

    def test_pi_captain_loads_private_extension_and_automatic_coverage_guidance(self):
        with (
            patch.object(runtime, "herdr"),
            patch.object(launch, "executable", return_value="/bin/pi"),
            patch.object(os, "execvpe") as execute,
            patch.object(sys.stdin, "isatty", return_value=True),
        ):
            launch.launch(
                self.args("--agent", "pi", "--prompt", "Inspect"), self.pane, self.project
            )
        binary, argv, env = execute.call_args.args
        self.assertEqual(binary, "/bin/pi")
        self.assertEqual(argv[-2:], ["--", "Inspect"])
        extension = Path(argv[argv.index("--extension") + 1])
        self.assertEqual(extension.parent, self.directory)
        self.assertEqual(extension.stat().st_mode & 0o777, 0o600)
        self.assertIn(env["CAPTAIN_SESSION"], extension.read_text())
        text = argv[argv.index("--append-system-prompt") + 1]
        self.assertIn("All unresolved assignments are watched automatically", text)
        self.assertNotIn("rearm pane watches after answers", text)
        self.assertNotIn("Run every\nwait in the background", text)
        self.assertEqual(list(self.project.iterdir()), [])

    def test_pi_delivery_instructions_do_not_change_other_roles(self):
        legacy = instruction_prompts.agent_instructions(self.directory, "Captain Barbossa")
        for provider in ("codex", "grok"):
            self.assertEqual(
                instruction_prompts.agent_instructions(
                    self.directory, "Captain Barbossa", provider
                ),
                legacy,
            )
        expected_claude = legacy.replace(
            "After compaction, recover memory, reports,\nassignments, paths, questions and deliveries:",
            "Clear, compaction and resume reload current state automatically; for more:",
        )
        self.assertEqual(
            instruction_prompts.agent_instructions(self.directory, "Captain Barbossa", "claude"),
            expected_claude,
        )
        default_crew = instruction_prompts.agent_instructions(self.directory, "crew member Jack")
        fetch = "Read your mail at the start of every turn"
        for provider in models.PROVIDERS:
            crew = instruction_prompts.agent_instructions(
                self.directory, "crew member Jack", provider
            )
            if provider in models.HOOK_DELIVERED:
                # Its own hook already delivered; dropping that line is the only
                # permitted difference.
                self.assertNotIn(fetch, crew)
                self.assertEqual(
                    crew.splitlines(),
                    [line for line in default_crew.splitlines() if fetch not in line],
                )
            elif provider == "codex":
                self.assertEqual(
                    [line for line in crew.splitlines() if "the sandbox blocks" not in line],
                    default_crew.splitlines(),
                )
            else:
                self.assertEqual(crew, default_crew)
