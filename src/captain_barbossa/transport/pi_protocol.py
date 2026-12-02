"""Private bridge for pi's native TUI; approval remains in pi_history."""

import hmac
import json
import os
import socket
import stat
import time
from pathlib import Path

from .protocol_state import EVENTS, Event, ProtocolError, Refused, encode

LIMIT = 64 * 1024


class Listener:
    """Bind before launching the native pane; accept once with a monotonic deadline."""

    def __init__(self, path, token):
        self.path = Path(path)
        self.token = token
        self.socket = None

    def bind(self):
        parent = self.path.parent.lstat()
        if not stat.S_ISDIR(parent.st_mode) or parent.st_mode & 0o077:
            raise ProtocolError("pi socket parent must be private")
        if parent.st_uid != os.getuid() or len(self.token) < 32:
            raise ProtocolError("invalid pi socket credentials")
        listener = socket.socket(socket.AF_UNIX)
        bound = False
        try:
            listener.bind(str(self.path))
            bound = True
            os.chmod(self.path, 0o600)
            listener.listen(1)
            listener.setblocking(False)
            self.socket = listener
            return self
        except Exception:
            listener.close()
            if bound:
                self.path.unlink(missing_ok=True)
            raise

    def accept(self, deadline):
        peer = None
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ProtocolError("pi accept deadline")
            self.socket.settimeout(remaining)
            peer, _ = self.socket.accept()
            line = bytearray()
            while not line.endswith(b"\n"):
                remaining = deadline - time.monotonic()
                if remaining <= 0 or len(line) >= LIMIT:
                    raise ProtocolError("pi authentication deadline or frame limit")
                peer.settimeout(remaining)
                part = peer.recv(1)
                if not part:
                    raise ProtocolError("pi authentication EOF")
                line.extend(part)
            hello = json.loads(line)
            if not isinstance(hello, dict) or not isinstance(hello.get("token"), str):
                raise ProtocolError("invalid pi authentication")
            if not hmac.compare_digest(hello["token"], self.token):
                raise ProtocolError("pi authentication refused")
            peer.settimeout(max(0.001, deadline - time.monotonic()))
            peer.sendall(b'{"authenticated":true}\n')
            peer.setblocking(False)
            return Transport(peer)
        except Exception:
            if peer:
                peer.close()
            raise
        finally:
            self.close()

    def close(self):
        if self.socket:
            self.socket.close()
            self.socket = None
            self.path.unlink(missing_ok=True)


class Transport:
    """Authenticated nonblocking JSONL stream; owner bounds its frame queue."""

    def __init__(self, peer):
        self.socket = peer

    def fileno(self):
        return self.socket.fileno()

    def read(self, size):
        return self.socket.recv(min(size, LIMIT))

    def write(self, data):
        return self.socket.send(data)

    def close(self):
        self.socket.close()


class Adapter:
    def __init__(self, launch):
        self.launch = launch
        self.pending = set()

    def argv(self):
        raise Refused("pi must launch in its native pane, not an owner stdio child")

    def start(self):
        return []

    def submit(self, command):
        return self._command(command, "send")

    def interrupt(self, command):
        return self._command(command, "abort")

    def set_model(self, command):
        return self._command(command, "model")

    def _command(self, command, op):
        if len(self.pending) >= 256 or command.id in self.pending:
            raise Refused("pi command window full or duplicate command")
        frame = {"op": op, "id": command.id, "data": command.data}
        try:
            encode(frame, LIMIT - 1)
        except ProtocolError as exc:
            raise Refused("pi command exceeds the 65536-byte frame limit") from exc
        self.pending.add(command.id)
        return [frame]

    def respond_permission(self, event, allow, reason):
        return []

    def feed(self, message):
        kind = message.get("kind")
        data = message.get("data", {})
        command = message.get("command")
        if kind not in EVENTS or kind == "permission" or not isinstance(data, dict):
            raise ProtocolError("invalid pi event")
        if kind in ("accepted", "consumed", "rejected") and command not in self.pending:
            raise ProtocolError("uncorrelated pi evidence")
        if kind in ("consumed", "rejected"):
            self.pending.discard(command)
        return [Event(kind, command, data)], []


def extension(path, token):
    """Load beside the existing history/gate extension; write source mode 0600."""
    return BRIDGE.replace("__CONFIG__", json.dumps({"path": str(path), "token": token}))


BRIDGE = r"""import { createConnection } from 'node:net';
const config = __CONFIG__;
export default function(pi) {
  let socket, ctx, authenticated = false, buffer = Buffer.alloc(0), timer, frameTimer, abortId;
  const pending = new Map();
  const emit = (kind, data = {}, command) => {
    if (!authenticated) return;
    const line = JSON.stringify({kind, data, command}) + '\n';
    if (Buffer.byteLength(line) > 65536 || socket.writableLength > 65536) return fail();
    socket.write(line);
  };
  const fail = () => {
    authenticated = false; clearTimeout(timer); clearTimeout(frameTimer);
    socket?.destroy(); ctx?.abort();
  };
  const modelName = (m) => m ? `${m.provider}/${m.id}` : null;
  async function command(c) {
    if (typeof c.id !== 'string' || !c.data || typeof c.data !== 'object') return fail();
    try {
      if (c.op === 'send') {
        if (typeof c.data.text !== 'string' || pending.size >= 256) return fail();
        const text = `[captain-delivery:${c.id}]\n${c.data.text}`;
        pending.set(c.id, text);
        pi.sendUserMessage(text, {deliverAs:'steer'});
        emit('accepted', {}, c.id);
      } else if (c.op === 'abort') {
        if (ctx.isIdle() || abortId) throw new Error('pi idle or abort pending');
        abortId = c.id;
        ctx.abort();
      } else if (c.op === 'model') {
        if (!ctx.isIdle()) throw new Error('model change requires idle pi');
        const slash = c.data.model.indexOf('/');
        const model = ctx.modelRegistry.find(c.data.model.slice(0, slash), c.data.model.slice(slash + 1));
        if (slash < 1 || !model || !await pi.setModel(model)) throw new Error('model unavailable');
        emit('accepted', {}, c.id);
        emit('consumed', {}, c.id);
      } else return fail();
    } catch (error) {
      if (abortId === c.id) abortId = undefined;
      emit('rejected', {reason:String(error)}, c.id);
    }
  }
  pi.on('session_start', (_event, context) => {
    ctx = context;
    socket = createConnection(config.path);
    timer = setTimeout(fail, 10000);
    socket.on('connect', () => socket.write(JSON.stringify({token:config.token}) + '\n'));
    socket.on('error', fail);
    socket.on('close', fail);
    socket.on('data', chunk => {
      if (!buffer.length) frameTimer = setTimeout(fail, 10000);
      buffer = Buffer.concat([buffer, chunk]);
      let end;
      while ((end = buffer.indexOf(10)) >= 0) {
        if (end + 1 > 65536) return fail();
        const line = buffer.subarray(0,end); buffer = buffer.subarray(end+1);
        try {
          const c = JSON.parse(line.toString('utf8'));
          if (!authenticated) {
            if (c.authenticated !== true) return fail();
            authenticated = true; clearTimeout(timer);
            emit('ready', {native_id:ctx.sessionManager.getSessionId(), model:modelName(ctx.model)});
          } else void command(c);
        } catch { return fail(); }
      }
      if (buffer.length >= 65536) return fail();
      if (!buffer.length) clearTimeout(frameTimer);
    });
  });
  pi.on('message_end', event => {
    if (event.message.role !== 'user') return;
    const text = typeof event.message.content === 'string' ? event.message.content :
      event.message.content.filter(x => x.type === 'text').map(x => x.text).join('');
    for (const [id, expected] of pending) {
      if (text === expected) { pending.delete(id); emit('consumed', {}, id); }
    }
  });
  pi.on('agent_start', () => emit('turn', {state:'started'}));
  pi.on('turn_end', event => {
    if (event.outcome === 'error') emit('error', {reason:'pi turn failed'});
  });
  pi.on('agent_settled', (event, context) => {
    emit('turn', {state:event.aborted ? 'interrupted' : 'completed'});
    if (abortId) {
      emit(event.aborted ? 'consumed' : 'rejected', {reason:'pi settled'}, abortId);
      abortId = undefined;
    }
    // Persisted top-level tool usage already includes its nested calls.
    const totals = {input:0, output:0, cacheRead:0, cacheWrite:0, totalTokens:0};
    let cost = 0;
    for (const entry of context.sessionManager.getEntries()) {
      const usage = entry.type === 'message' ? entry.message?.usage : entry.usage;
      if (!usage) continue;
      for (const key of Object.keys(totals)) totals[key] += Number(usage[key]) || 0;
      cost += Number(usage.cost?.total) || 0;
    }
    emit('usage', {totals, cost, context:context.getContextUsage()});
  });
  pi.on('model_select', event => emit('model', {model:modelName(event.model)}));
  pi.on('session_shutdown', () => {
    clearTimeout(timer); clearTimeout(frameTimer); socket?.destroy();
  });
}
"""
