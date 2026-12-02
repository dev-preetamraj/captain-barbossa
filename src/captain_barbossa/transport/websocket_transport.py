"""Bounded Unix WebSocket client for the native app-server."""

import base64
import errno
import hashlib
import os
import socket
import struct
import time

from .protocol_state import FRAME_LIMIT, ProtocolError


class Transport:
    def __init__(self, endpoint, deadline):
        self.socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.buffer = bytearray()
        self.fragments = bytearray()
        self.fragmented = False
        self.peer_closed = False
        self.pending = bytearray()
        self.controls = bytearray()
        try:
            while True:
                self.socket.settimeout(max(0.001, deadline - time.monotonic()))
                try:
                    self.socket.connect(endpoint.removeprefix("unix://"))
                    break
                except (FileNotFoundError, ConnectionRefusedError):
                    if time.monotonic() >= deadline:
                        raise ProtocolError("WebSocket connect timed out")
                    time.sleep(0.05)
            self.socket.settimeout(max(0.001, deadline - time.monotonic()))
            key = base64.b64encode(os.urandom(16)).decode()
            self.socket.sendall(
                (
                    "GET / HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\n"
                    "Connection: Upgrade\r\nSec-WebSocket-Version: 13\r\n"
                    f"Sec-WebSocket-Key: {key}\r\n\r\n"
                ).encode()
            )
            header = bytearray()
            while not header.endswith(b"\r\n\r\n"):
                if time.monotonic() >= deadline:
                    raise ProtocolError("WebSocket handshake timed out")
                self.socket.settimeout(max(0.001, deadline - time.monotonic()))
                byte = self.socket.recv(1)
                if not byte or len(header) >= 16384:
                    raise ProtocolError("Invalid WebSocket handshake")
                header.extend(byte)
            lines = header.decode("ascii").split("\r\n")
            fields = {
                key.lower(): value.strip()
                for key, value in (line.split(":", 1) for line in lines[1:] if ":" in line)
            }
            accept = base64.b64encode(
                hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()
            ).decode()
            if (
                lines[0].split()[1] != "101"
                or fields.get("sec-websocket-accept", "").strip() != accept
                or fields.get("upgrade", "").lower() != "websocket"
                or "upgrade" not in fields.get("connection", "").lower().split(",")
            ):
                raise ProtocolError("WebSocket handshake refused")
            self.socket.setblocking(False)
        except BaseException:
            self.close()
            raise

    def fileno(self):
        return self.socket.fileno()

    def close(self):
        self.socket.close()

    @staticmethod
    def _frame(payload, opcode=1):
        size = len(payload)
        head = bytes([0x80 | opcode])
        if size < 126:
            head += bytes([0x80 | size])
        elif size < 65536:
            head += b"\xfe" + struct.pack("!H", size)
        else:
            head += b"\xff" + struct.pack("!Q", size)
        mask = os.urandom(4)
        return head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload))

    def _drain(self, buffer):
        while buffer:
            count = self.socket.send(buffer)
            if not count:
                raise BrokenPipeError("WebSocket closed")
            del buffer[:count]

    def wants_write(self):
        return bool(self.controls)

    def flush(self):
        if not self.pending:
            self._drain(self.controls)

    def write(self, data):
        if not self.pending:
            self.flush()
            self.pending.extend(self._frame(bytes(data).rstrip(b"\n")))
        self._drain(self.pending)
        return len(data)

    def read(self, size):
        if self.peer_closed:
            raise ProtocolError("WebSocket peer closed")
        data = self.socket.recv(size)
        if not data:
            return b""
        self.buffer.extend(data)
        output = bytearray()
        while len(self.buffer) >= 2:
            first, second = self.buffer[:2]
            opcode, final = first & 15, bool(first & 128)
            length, start = second & 127, 2
            if first & 112 or second & 128:
                raise ProtocolError("Invalid WebSocket flags")
            width = {126: 2, 127: 8}.get(length, 0)
            if len(self.buffer) < start + width:
                break
            if width:
                length = int.from_bytes(self.buffer[start : start + width], "big")
                start += width
            if length > FRAME_LIMIT or len(self.fragments) + length > FRAME_LIMIT:
                raise ProtocolError("WebSocket frame exceeded bound")
            if opcode >= 8 and (not final or length > 125):
                raise ProtocolError("Invalid WebSocket control frame")
            if len(self.buffer) < start + length:
                break
            payload = bytes(self.buffer[start : start + length])
            del self.buffer[: start + length]
            if opcode == 8:
                self.peer_closed = True
                if output:
                    # Wake the owner's next select even if the peer keeps its socket open.
                    try:
                        self.socket.shutdown(socket.SHUT_RD)
                    except OSError as exc:
                        if exc.errno != errno.ENOTCONN:
                            raise
                    break
                raise ProtocolError("WebSocket peer closed")
            if opcode == 9:
                self.controls.extend(self._frame(payload, 10))
                if len(self.controls) > FRAME_LIMIT:
                    raise ProtocolError("WebSocket control overflow")
            elif opcode == 10:
                pass
            elif opcode in (0, 1):
                if (opcode == 0) != self.fragmented:
                    raise ProtocolError("Invalid WebSocket continuation")
                self.fragments.extend(payload)
                self.fragmented = not final
                if final:
                    self.fragments.decode("utf-8")
                    output.extend(self.fragments + b"\n")
                    self.fragments.clear()
            else:
                raise ProtocolError("Unsupported WebSocket opcode")
        if output:
            return bytes(output)
        raise BlockingIOError()
