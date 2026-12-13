"""pi delivery evidence and authenticated native-TUI channel."""

import io
import json
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from captain_barbossa.commands import agents
from captain_barbossa.transport.pi_protocol import Adapter, Listener, extension
from captain_barbossa.transport.protocol_state import Command, ProtocolError, Refused


class PiProtocolTransportTests(unittest.TestCase):
    def setUp(self):
        self.adapter = Adapter({})
        self.command = Command("a" * 32, "submit", None, {"text": "hello"})

    def test_delivery_requires_correlated_evidence(self):
        self.assertEqual(self.adapter.submit(self.command)[0]["op"], "send")
        events, _ = self.adapter.feed({"kind": "accepted", "command": self.command.id})
        self.assertEqual(events[0].kind, "accepted")
        events, _ = self.adapter.feed({"kind": "consumed", "command": self.command.id})
        self.assertEqual(events[0].kind, "consumed")
        with self.assertRaises(ProtocolError):
            self.adapter.feed({"kind": "consumed", "command": self.command.id})

    def test_unknown_events_and_permission_requests_fail(self):
        for kind in ("bogus", "permission"):
            with self.assertRaises(ProtocolError):
                self.adapter.feed({"kind": kind})
        with self.assertRaises(Refused):
            self.adapter.argv()

    def test_private_socket_authentication_and_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bridge.sock"
            received = []
            listener = Listener(path, "x" * 64).bind()

            def client():
                with socket.socket(socket.AF_UNIX) as peer:
                    deadline = time.monotonic() + 2
                    while True:
                        try:
                            peer.connect(str(path))
                            break
                        except FileNotFoundError:
                            if time.monotonic() > deadline:
                                return
                            time.sleep(0.001)
                    peer.sendall(json.dumps({"token": "x" * 64}).encode() + b"\n")
                    received.append(peer.recv(1024))
                    peer.sendall(b'{"kind":"ready"}\n')

            thread = threading.Thread(target=client)
            thread.start()
            transport = listener.accept(time.monotonic() + 2)
            try:
                thread.join(2)
                self.assertEqual(received, [b'{"authenticated":true}\n'])
                self.assertEqual(transport.read(1024), b'{"kind":"ready"}\n')
            finally:
                transport.close()
            self.assertFalse(path.exists())

    @unittest.skipUnless(shutil.which("node"), "node required")
    def test_generated_extension_parses_and_registers_without_starting_socket(self):
        source = extension("/unused/socket", "x" * 64)
        probe = source.replace("export default function(pi)", "function install(pi)")
        probe += "\nconst events = []; install({on: name => events.push(name)});\n"
        probe += "if (!events.includes('agent_settled')) process.exitCode = 1;\n"
        result = subprocess.run(
            ["node", "--input-type=module"],
            input=probe,
            text=True,
            capture_output=True,
            timeout=5,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(shutil.which("node"), "node required")
    def test_priced_tool_turn_emits_cumulative_usage_before_settlement(self):
        source = extension("/unused/socket", "x" * 64)
        probe = source.replace(
            "import { createConnection } from 'node:net';",
            "const createConnection = () => socket;",
        ).replace("export default function(pi)", "function install(pi)")
        probe += r"""
const handlers = {}, listeners = {}, frames = [], entries = [];
const socket = {
  writableLength: 0,
  on: (name, fn) => { listeners[name] = fn; },
  write: line => frames.push(JSON.parse(line)),
  destroy: () => {},
};
const ctx = {
  sessionManager: {getSessionId: () => 'native', getEntries: () => entries},
  getContextUsage: () => ({tokens:12, contextWindow:100}),
};
install({on: (name, fn) => { handlers[name] = fn; }});
handlers.session_start({}, ctx);
listeners.data(Buffer.from('{"authenticated":true}\n'));
handlers.agent_start();
const message = {role:'assistant', stopReason:'toolUse', usage:{input:10, cost:{total:0.125}}};
entries.push({type:'message', message}, {type:'usage', usage:{output:2, cost:{total:0.25}}});
handlers.turn_end({outcome:'completed', message, toolResults:[{role:'toolResult'}]}, ctx);
const beforeSettle = frames.splice(0);
entries.push({type:'message', message:{usage:{input:12, cost:{total:0.5}}}});
handlers.turn_end({outcome:'completed'}, ctx);
handlers.agent_settled({aborted:false}, ctx);
handlers.session_shutdown();
console.log(JSON.stringify({beforeSettle, frames}));
"""
        result = subprocess.run(
            ["node", "--input-type=module"],
            input=probe,
            text=True,
            capture_output=True,
            timeout=5,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        trace = json.loads(result.stdout)
        before_settle = trace["beforeSettle"]
        self.assertEqual([frame["kind"] for frame in before_settle], ["ready", "turn", "usage"])
        snapshot = before_settle[-1]["data"]
        self.assertEqual(snapshot["cost"], 0.375)
        self.assertEqual(snapshot["totals"]["input"], 10)
        self.assertEqual(snapshot["totals"]["output"], 2)
        self.assertEqual(snapshot["context"], {"tokens": 12, "contextWindow": 100})
        next_usage, settlement, final_usage = trace["frames"]
        self.assertEqual(next_usage["kind"], "usage")
        self.assertEqual(next_usage["data"]["cost"], 0.875)
        self.assertEqual(next_usage["data"]["totals"]["input"], 22)
        self.assertEqual(settlement, {"kind": "turn", "data": {"state": "completed"}})
        self.assertEqual(final_usage, next_usage)

    @unittest.skipUnless(shutil.which("node"), "node required")
    def test_abort_requires_confirmed_settlement(self):
        source = extension("/unused/socket", "x" * 64)
        probe = source.replace(
            "import { createConnection } from 'node:net';",
            "const createConnection = () => socket;",
        ).replace("export default function(pi)", "function install(pi)")
        probe += r"""
const handlers = {}, listeners = {}, frames = [];
let aborts = 0, idle = false, throws = false;
const socket = {
  writableLength: 0,
  on: (name, fn) => { listeners[name] = fn; },
  write: line => frames.push(JSON.parse(line)),
  destroy: () => {},
};
const ctx = {
  isIdle: () => idle,
  abort: () => { aborts++; if (throws) throw new Error('abort failed'); },
  sessionManager: {getSessionId: () => 'native', getEntries: () => []},
  getContextUsage: () => null,
};
install({on: (name, fn) => { handlers[name] = fn; }});
handlers.session_start({}, ctx);
const send = c => listeners.data(Buffer.from(JSON.stringify(c) + '\n'));
send({authenticated: true});
const outcomes = id => frames.filter(f => f.command === id).map(f => f.kind);
const check = (ok) => { if (!ok) throw new Error(JSON.stringify(frames)); };
send({op:'abort', id:'stop', data:{}});
check(aborts === 1 && outcomes('stop').length === 0);
send({op:'abort', id:'duplicate', data:{}});
check(aborts === 1 && outcomes('duplicate').join() === 'rejected');
handlers.agent_settled({aborted:true}, ctx);
check(outcomes('stop').join() === 'consumed');
send({op:'abort', id:'natural', data:{}});
handlers.agent_settled({aborted:false}, ctx);
check(outcomes('natural').join() === 'rejected');
idle = true;
send({op:'abort', id:'idle', data:{}});
check(outcomes('idle').join() === 'rejected');
idle = false; throws = true;
send({op:'abort', id:'failed', data:{}});
check(outcomes('failed').join() === 'rejected');
throws = false;
send({op:'abort', id:'retry', data:{}});
check(outcomes('retry').length === 0);
handlers.agent_settled({aborted:true}, ctx);
check(outcomes('retry').join() === 'consumed');
handlers.session_shutdown();
"""
        result = subprocess.run(
            ["node", "--input-type=module"],
            input=probe,
            text=True,
            capture_output=True,
            timeout=5,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_interrupt_cli_recognizes_settlement_before_poll(self):
        crew = SimpleNamespace(
            is_dismissed=False,
            is_background=False,
            is_protocol=True,
            record={"agent": "jack"},
            display_name="Jack",
        )
        for kind in ("accepted", "consumed", "rejected", None):
            outcome = {"kind": kind, "data": {"reason": "not aborted"}} if kind else None
            with (
                self.subTest(kind=kind),
                patch.object(
                    agents.Crew, "for_args", return_value=(SimpleNamespace(graph={}), crew)
                ),
                patch.object(agents, "owner_command", return_value=outcome),
                patch.object(agents, "add_memory") as memory,
                patch("sys.stdout", new_callable=io.StringIO) as output,
            ):
                agents.interrupt_crew(SimpleNamespace(reason=None), {}, Path("/project"))
                self.assertEqual(memory.called, kind in ("accepted", "consumed"))
                self.assertEqual("Interrupted Jack." in output.getvalue(), memory.called)

    def test_bad_auth_and_expired_deadline_close_listener(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bridge.sock"
            listener = Listener(path, "x" * 64).bind()
            with socket.socket(socket.AF_UNIX) as peer:
                peer.connect(str(path))
                peer.sendall(b'{"token":"wrong"}\n')
                with self.assertRaises(ProtocolError):
                    listener.accept(time.monotonic() + 1)
            self.assertFalse(path.exists())
            listener = Listener(path, "x" * 64).bind()
            with self.assertRaises(ProtocolError):
                listener.accept(time.monotonic() - 1)
            self.assertFalse(path.exists())
