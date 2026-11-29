"""pi delivery evidence and authenticated native-TUI channel."""

import json
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

from captain_barbossa.pi_protocol import Adapter, Listener, extension
from captain_barbossa.protocol_state import Command, ProtocolError, Refused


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

    def test_native_extension_keeps_gate_separate(self):
        source = extension("/private/bridge", "x" * 64)
        self.assertIn("deliverAs:'steer'", source)
        self.assertIn("pi.on('agent_settled'", source)
        self.assertNotIn("pi.on('tool_call'", source)
        self.assertNotIn("setEditorText", source)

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
