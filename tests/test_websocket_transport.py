"""WebSocket framing and opt-in native Unix handshake."""

import json
import os
import select
import shutil
import socket
import subprocess
import time
import unittest

from captain_barbossa.foundation import store
from captain_barbossa.transport.protocol_state import ProtocolError
from captain_barbossa.transport.websocket_transport import Transport


class WebSocketTests(unittest.TestCase):
    def setUp(self):
        self.client, self.server = socket.socketpair()
        self.addCleanup(self.client.close)
        self.addCleanup(self.server.close)
        self.client.setblocking(False)
        self.transport = Transport.__new__(Transport)
        self.transport.socket = self.client
        self.transport.buffer = bytearray()
        self.transport.fragments = bytearray()
        self.transport.fragmented = False
        self.transport.peer_closed = False
        self.transport.pending = bytearray()
        self.transport.controls = bytearray()

    def test_fragmented_text_and_ping(self):
        self.server.sendall(b"\x01\x01{\x89\x01x\x80\x01}")
        self.assertEqual(self.transport.read(65536), b"{}\n")
        self.assertTrue(self.transport.wants_write())
        self.transport.flush()
        pong = self.server.recv(128)
        self.assertEqual(pong[0], 0x8A)
        self.assertFalse(self.transport.wants_write())

    def test_text_before_close_is_returned_before_reporting_peer_closed(self):
        self.server.sendall(b"\x81\x02{}\x88\x00")
        self.assertEqual(self.transport.read(65536), b"{}\n")
        self.assertTrue(select.select([self.client], [], [], 0)[0])
        with self.assertRaisesRegex(ProtocolError, "WebSocket peer closed"):
            self.transport.read(65536)

    def test_final_message_survives_immediate_socket_disconnect(self):
        self.server.sendall(b"\x81\x02{}\x88\x00")
        self.server.close()
        self.assertEqual(self.transport.read(65536), b"{}\n")
        with self.assertRaisesRegex(ProtocolError, "WebSocket peer closed"):
            self.transport.read(65536)

    def test_client_frames_are_masked(self):
        self.assertEqual(self.transport.write(b"{}\n"), 3)
        frame = self.server.recv(128)
        self.assertEqual(frame[:2], b"\x81\x82")
        self.assertEqual(bytes(b ^ frame[2 + i % 4] for i, b in enumerate(frame[6:])), b"{}")

    @unittest.skipUnless(os.environ.get("CAPTAIN_LIVE_CODEX"), "opt-in native probe")
    def test_native_unix_handshake(self):
        directory = store.socket_directory()
        endpoint = "unix://" + str(directory / "rpc.sock")
        native = subprocess.Popen(
            [shutil.which("codex"), "app-server", "--listen", endpoint],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        transport = None
        try:
            transport = Transport(endpoint, time.monotonic() + 10)
            transport.write(
                json.dumps(
                    {
                        "id": 1,
                        "method": "initialize",
                        "params": {"clientInfo": {"name": "captain-probe", "version": "1"}},
                    }
                ).encode()
                + b"\n"
            )
            self.assertTrue(select.select([transport.fileno()], [], [], 10)[0])
            self.assertIn(b'"result"', transport.read(65536))
        finally:
            if transport:
                transport.close()
            native.terminate()
            try:
                native.wait(timeout=10)
            except subprocess.TimeoutExpired:
                native.kill()
                native.wait()
            (directory / "rpc.sock").unlink(missing_ok=True)
            directory.rmdir()
