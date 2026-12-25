"""Protocol crew owner: one detached process per crew incarnation holding the native pipes.

It claims the launch intent once, runs the native under lifetime's managed guard and is
the only writer of the journal and display. One select loop drains stdout and stderr
with bounded frames and writes stdin without blocking, so neither a chatty native nor a
slow viewer wedges it. Malformed or oversized output, a broken pipe and evidence for a
command it never sent fail closed: the managed group is shut down and the exit recorded.
Assignment state stays in protocol and events; this is transport, not a scheduler.
"""

import json
import os
import select
import shlex
import signal
import subprocess
import sys
import time
from collections import deque
from contextlib import ExitStack
from pathlib import Path

from .. import lifetime
from ..foundation import config, sessions, store
from ..foundation.runtime import CaptainError
from ..native.approval import FLAG, Verdict
from ..transport import claude_protocol, codex_protocol, pi_protocol
from ..transport.protocol_state import (
    COMMANDS,
    DISPLAY,
    DISPLAY_LIMIT,
    EVENTS,
    FRAME_LIMIT,
    JOURNAL_LIMIT,
    PROGRESS,
    READABLE,
    RECORD_LIMIT,
    SCHEMA,
    STDERR_LIMIT,
    TEXT_LIMIT,
    Command,
    Event,
    ProtocolError,
    Refused,
    alive,
    append,
    directory,
    encode,
    is_id,
    new_id,
    paths,
    read_launch,
    ring,
    update_launch,
    write_launch,
)
from . import events

# Adapter classes by provider; the contract is in docs/_internal/protocol-crew.md.
ADAPTERS = {
    "claude": claude_protocol.Adapter,
    "codex": codex_protocol.Adapter,
    "pi": pi_protocol.Adapter,
}
# Seconds the recruiter waits for a claim; intent unclaimed for twice this expires.
CLAIM_WAIT = 10
# Seconds the native has to complete its handshake.
READY_WAIT = 60
# Seconds an interrupt may stay unconfirmed before the owner reports its outcome unknown.
INTERRUPT_WAIT = 10
# Bytes queued for the native's stdin before the owner fails closed.
OUTBOX_LIMIT = 16 * 1024 * 1024
# Stops the captain asked for; anything else is a failure.
REQUESTED = ("shutdown", "signal", "revoked")
SHELLS = ("sh", "bash", "zsh")


def approval_event(launch, data):
    """A native approval request as the PermissionRequest hook event the crew gate judges."""
    event = {
        "hook_event_name": "PermissionRequest",
        "session_id": launch.get("native_id"),
        "cwd": data.get("cwd") or launch["cwd"],
        "tool_use_id": data.get("item"),
        "turn_id": data.get("turn"),
    }
    if data.get("tool") == "Bash" and isinstance(data.get("command"), str):
        command = data["command"]
        try:
            argv = shlex.split(command)
        except ValueError:
            argv = []
        # Codex wraps the model's command in a login shell; the gate judges the command.
        if len(argv) == 3 and Path(argv[0]).name in SHELLS and argv[1] in ("-c", "-lc"):
            command = argv[2]
        return {**event, "tool_name": "Bash", "tool_input": {"command": command}}
    if data.get("tool") == "Edit" and data.get("changes"):
        lines = ["*** Begin Patch"]
        for change in data["changes"]:
            verb = {"add": "Add", "delete": "Delete"}.get(change.get("kind"), "Update")
            lines.append(f"*** {verb} File: {change['path']}")
            if change.get("move"):
                lines.append(f"*** Move to: {change['move']}")
        patch = "\n".join([*lines, "*** End Patch"])
        return {**event, "tool_name": "apply_patch", "tool_input": {"command": patch}}
    return None


def decide(session, launch, event):
    """Answer a native approval request with the crew hook gate's verdict, spending the
    assignment's one-shot grants as a PermissionRequest hook would. Anything the gate cannot
    read denies, so the model returns to the captain instead of parking at a prompt."""
    denied = "[protocol-permission] denied; ask the captain for a grant."
    hook = approval_event(launch, event.data) if session is not None else None
    if hook is None:
        return False, denied
    try:
        path = session.events(f"{launch['crew']}-{launch['incarnation']}")
        decision = events.record_event(path, hook, reply=False)
    except Exception:  # the gate fails closed, never to the native's own policy
        return False, denied
    if decision is None:
        return False, denied
    if decision.verdict == Verdict.ALLOW_ONCE:
        return True, f"Captain approval [{decision.code}]"
    return (
        False,
        f"[protocol-permission] Captain approval [{decision.code}]: {decision.reason} {FLAG}",
    )


def stop(session, base, timeout):
    """Revoke the launch, which a live owner obeys even before its handshake, and wait for
    it to shut its group down and let go of its lock; True once no holder remains."""
    launch = read_launch(base)
    if launch.get("pane_native"):
        update_launch(base, owner_stop=True)
    else:
        lifetime.revoke(session, launch["lifetime_id"])
    deadline = time.monotonic() + timeout
    while alive(base) and time.monotonic() < deadline:
        time.sleep(0.1)
    return not alive(base)


def prepare(session, crew_record, launch, env):
    """Reserve one launch before any process exists; returns its directory."""
    provider = launch.get("provider")
    if provider not in ADAPTERS:
        raise CaptainError(f"[protocol-provider] {provider} has no protocol adapter.")
    base = directory(session, crew_record["id"], crew_record["incarnation_id"])
    store.private_dir(base.parent)
    store.private_dir(base)
    record = {
        "schema": SCHEMA,
        "session": session.meta["id"],
        "crew": crew_record["id"],
        "incarnation": crew_record["incarnation_id"],
        "epoch": new_id(),
        "provider": provider,
        "binary": launch["binary"],
        "version": launch.get("version"),
        "model": launch.get("model"),
        "native_id": launch.get("native_id"),
        "resume": bool(launch.get("resume")),
        "options": launch.get("options") or {},
        "cwd": str(launch["cwd"]),
        "state": "launching",
        "at": time.time(),
    }
    if record["resume"] and not record["native_id"]:
        raise CaptainError("[protocol-resume] Resume needs the pinned native session.")
    if launch.get("pane_native"):
        record.update(
            pane_native=True,
            socket=launch["socket"],
            token=launch["token"],
            lifetime_id=crew_record["lifetime_id"],
        )
    else:
        argv = ADAPTERS[provider](record).argv()
        if provider == "codex":
            record["endpoint"] = "unix://" + str(store.socket_directory() / "rpc.sock")
            argv = ADAPTERS[provider](record).argv()
        # Lifetime refuses a second prepare, so this is the launch's single reservation.
        record["lifetime_id"] = lifetime.prepare(session, crew_record, argv, env, record["cwd"])
    write_launch(base, record)
    store.write_text(paths(base)["intent"], record["epoch"])
    return base


def _owner_argv(base):
    return [sys.executable, "-P", "-m", "captain_barbossa.coordination.protocol_owner", str(base)]


def start(base):
    """Run the owner; return once it claims the launch, else withdraw the intent and raise."""
    files = paths(base)
    launch = read_launch(base)
    with store.lock(files["launch_lock"]):
        try:
            with files["log"].open("ab") as log:
                os.chmod(files["log"], 0o600)
                owner = subprocess.Popen(
                    _owner_argv(base),
                    cwd=launch["cwd"],
                    # The recruiter's Herdr identity is the captain's pane: a native hook
                    # reporting through it would relabel the captain.
                    env={k: v for k, v in os.environ.items() if not k.startswith("HERDR_")},
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=log,
                    start_new_session=True,
                )
        except OSError as exc:
            abandon(base, f"could not start the owner: {exc}")
            raise CaptainError(f"[protocol-start] Could not start the owner: {exc}") from exc
        deadline = time.monotonic() + CLAIM_WAIT
        while time.monotonic() < deadline and owner.poll() is None:
            if files["claimed"].exists() and (
                not launch.get("pane_native") or read_launch(base).get("listening")
            ):
                return
            time.sleep(0.05)
        reason = f"the owner did not claim the launch within {CLAIM_WAIT}s; see {files['log']}"
        withdrawn = abandon(base, reason)
        if withdrawn or launch.get("pane_native"):
            raise CaptainError(f"[protocol-start] {reason}")


def abandon(base, reason):
    """Withdraw intent no owner has claimed; True when withdrawn."""
    files = paths(base)
    try:
        os.rename(files["intent"], files["abandoned"])
    except FileNotFoundError:
        return False  # the owner claimed it first
    update_launch(base, state="abandoned", reason=reason)
    return True


def _claim(base):
    """Take the launch by renaming its intent, racing `abandon`; None if not ours."""
    files = paths(base)
    try:
        os.rename(files["intent"], files["claimed"])
    except FileNotFoundError:
        return None
    launch = read_launch(base)
    # Expiry of stale intent, not liveness: a recruiter that died before withdrawing
    # must not have its launch start arbitrarily late.
    if time.time() - launch["at"] >= 2 * CLAIM_WAIT:
        os.rename(files["claimed"], files["abandoned"])
        update_launch(base, state="abandoned", reason="launch intent expired unclaimed")
        return None
    return update_launch(base, state="starting")


def run(base):
    """The owner process: claim once, serve until stopped, record exactly one exit."""
    base = Path(base)
    with ExitStack() as stack:
        try:
            stack.enter_context(
                store.lock(paths(base)["owner_lock"], timeout=store.OWNER_LOCK_TIMEOUT)
            )
        except CaptainError:
            return  # another owner holds this launch
        launch = _claim(base)
        if launch is not None:
            Owner(base, launch).serve()


def _reason(exc):
    return str(exc) or type(exc).__name__


class Owner:
    def __init__(self, base, launch):
        self.base, self.files, self.launch = base, paths(base), launch
        self.session = self.adapter = self.job = None
        self.stdin = self.stdout = self.stderr = None
        self.transport = None
        self.streams = set()
        self.buffer = bytearray()
        self.outbox = deque()
        # Frames still to write per command, and each command's [kind, assignment, progress
        # index or None once rejected].
        self.unsent, self.commands = {}, {}
        # Interrupts awaiting confirmation, by command, against a monotonic deadline.
        self.deadlines = {}
        self.ready = False
        self.stop = None
        self.serial = 0

    def serve(self):
        previous = {}
        try:
            for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
                previous[signum] = signal.signal(signum, self._signalled)
            reason, verdict, returncode = self._run()
        finally:
            for signum, handler in previous.items():
                signal.signal(signum, handler)
        requested = reason in REQUESTED
        try:
            self._record(
                "exit",
                data={
                    "reason": reason,
                    "requested": requested,
                    "returncode": returncode,
                    "cleanup": verdict.reason,
                    "clean": verdict.ok,
                },
            )
        finally:
            update_launch(
                self.base, state="stopped" if requested and verdict.ok else "failed", reason=reason
            )

    def _signalled(self, *_):
        self.stop = self.stop or "signal"

    def _run(self):
        try:
            adapter = ADAPTERS.get(self.launch["provider"])
            if adapter is None:
                raise CaptainError(f"[protocol-provider] {self.launch['provider']} has no adapter.")
            self.adapter = adapter(self.launch)
            directory = self.base.parent.parent
            self.session = sessions.Session(
                directory, store.read_json(directory / "session.json", max_bytes=1024 * 1024)
            )
            if self.session.meta.get("id") != self.launch["session"]:
                raise CaptainError("Protocol launch belongs to another session.")
            if self.launch.get("pane_native"):
                return self._pane_native()
            with lifetime.claim(self.session, self.launch["lifetime_id"]) as job:
                self.job = job
                try:
                    reason = self._loop()
                except Exception as exc:  # an adapter bug fails closed like bad wire data
                    reason = _reason(exc)
                verdict = self._shutdown()
                return reason, verdict, job.native_returncode
        except Exception as exc:  # lifetime.claim still shuts a started group down
            return _reason(exc), lifetime.Verdict(False, "shutdown-unconfirmed"), None

    def _pane_native(self):
        listener = pi_protocol.Listener(self.launch["socket"], self.launch["token"])
        try:
            listener.bind()
            update_launch(self.base, listening=True)
            deadline = time.monotonic() + READY_WAIT
            while not select.select([listener.socket], [], [], 0.1)[0]:
                if self.stop or read_launch(self.base).get("owner_stop"):
                    return "shutdown", lifetime.Verdict(True, "socket-closed"), None
                if time.monotonic() >= deadline:
                    raise ProtocolError("pi native pane did not connect before deadline")
            self.transport = listener.accept(deadline)
            self.stdin = self.transport.fileno()
            self.streams = {self.stdin}
            self._queue(None, self.adapter.start())
            reason = self._poll(deadline)
        except Exception as exc:
            reason = _reason(exc)
        finally:
            listener.close()
            if self.transport is not None:
                self.transport.close()
            self.stdin = None
        # The pane wrapper, not this socket owner, owns authoritative native shutdown.
        return reason, lifetime.Verdict(True, "socket-closed; native-owned-by-pane"), None

    def _loop(self):
        read_end, self.stdin = os.pipe()
        try:
            self.job.start(
                detached=True, stdin=read_end, stdout=subprocess.PIPE, stderr=subprocess.PIPE
            )
        finally:
            os.close(read_end)
        self.stdout, self.stderr = self.job.stdout.fileno(), self.job.stderr.fileno()
        self.streams = {self.stdout, self.stderr}
        for fd in (self.stdin, self.stdout, self.stderr):
            os.set_blocking(fd, False)
        ready_by = time.monotonic() + READY_WAIT
        connect = getattr(self.adapter, "connect", None)
        if connect is not None:
            self.transport = connect(ready_by)
            os.close(self.stdin)
            self.stdin = self.transport.fileno()
            self.streams.add(self.stdin)
        self._queue(None, self.adapter.start())
        return self._poll(ready_by)

    def _poll(self, ready_by):
        poll = config.number("lifetime", "poll_interval")
        checked = 0.0
        while True:
            if self.stop:
                return self.stop
            if self.job is not None and self.job.poll() is not None:
                return "native-exited"
            if not self.ready and time.monotonic() >= ready_by:
                raise ProtocolError(
                    f"[protocol-startup] the native did not complete its handshake in {READY_WAIT}s."
                )
            # Commands and revocation are files: a cadence, never a liveness clock.
            if time.monotonic() - checked >= poll:
                checked = time.monotonic()
                if self.launch.get("pane_native") and read_launch(self.base).get("owner_stop"):
                    return "shutdown"
                if lifetime.read(self.session, self.launch["lifetime_id"])["revoked"]:
                    return "revoked"
                if self.ready and (reason := self._commands()):
                    return reason
                self._expire()
            pending = getattr(self.transport, "wants_write", lambda: False)()
            readable, writable, _ = select.select(
                sorted(self.streams), [self.stdin] if self.outbox or pending else [], [], poll
            )
            if self.stderr in readable:
                self._stderr()
            if self.stdout in readable:
                data = os.read(self.stdout, 65536)
                if not data:
                    return "native-closed-output"
                if self.transport is None:
                    self._consume(data)
                else:
                    ring(self.files["stderr"], data, STDERR_LIMIT)
            if self.transport is not None and self.stdin in readable:
                try:
                    data = self.transport.read(65536)
                except BlockingIOError:
                    pass
                else:
                    if not data:
                        return "native-closed-transport"
                    self._consume(data)
            if writable:
                flush = getattr(self.transport, "flush", None)
                if flush is not None:
                    try:
                        flush()
                    except BlockingIOError:
                        pass
                self._write()

    def _commands(self):
        for path in sorted(self.files["commands"].glob("*.json")):
            try:
                record = store.read_json(path, max_bytes=RECORD_LIMIT)
            except CaptainError:
                record = None
            command, refusal = self._validate(record)
            if refusal:
                ref = record.get("id") if isinstance(record, dict) else None
                # A reused id must not overwrite the original command's state.
                ref = ref if is_id(ref) and ref not in self.commands else None
                self._record("rejected", ref, {"reason": refusal})
                path.unlink()
                continue
            self.commands[command.id] = [command.kind, command.assignment, 0]
            self._record("received", command.id)
            path.unlink()
            if command.kind == "shutdown":
                return "shutdown"
            try:
                frames = getattr(self.adapter, command.kind)(command)
            except Refused as exc:
                self.commands[command.id][2] = None
                self._record("rejected", command.id, {"reason": str(exc)})
                continue
            if command.kind == "interrupt":
                self.deadlines[command.id] = time.monotonic() + INTERRUPT_WAIT
            self._queue(command.id, frames)
        return None

    def _expire(self):
        """An interrupt nothing confirmed or refused in time: its outcome is unknown, so the
        captain hears that rather than a success."""
        now = time.monotonic()
        for command, deadline in list(self.deadlines.items()):
            entry = self.commands[command]
            if entry[2] is None or entry[2] >= PROGRESS.index("accepted"):
                del self.deadlines[command]
            elif now >= deadline:
                del self.deadlines[command]
                entry[2] = None
                reason = f"[interrupt-unknown] no confirmation within {INTERRUPT_WAIT}s"
                self._record("rejected", command, {"reason": reason, "unknown": True})

    def _validate(self, record):
        launch = self.launch
        if (
            not isinstance(record, dict)
            or record.get("schema") not in READABLE
            or not is_id(record.get("id"))
            or record.get("kind") not in COMMANDS
            or not isinstance(record.get("data"), dict)
            or not (record.get("assignment") is None or is_id(record["assignment"]))
        ):
            return None, "malformed command"
        if (record.get("session"), record.get("crew"), record.get("incarnation")) != (
            launch["session"],
            launch["crew"],
            launch["incarnation"],
        ):
            return None, "stale-incarnation"
        if record.get("epoch") != launch["epoch"]:
            return None, "stale-epoch"
        if record["id"] in self.commands:
            return None, "duplicate"
        needs = {"submit": "text", "set_model": "model"}.get(record["kind"])
        if needs and not (isinstance(record["data"].get(needs), str) and record["data"][needs]):
            return None, f"{record['kind']} needs {needs}"
        return Command(record["id"], record["kind"], record["assignment"], record["data"]), None

    def _queue(self, command, frames):
        if not isinstance(frames, list) or not all(isinstance(frame, dict) for frame in frames):
            raise ProtocolError("[protocol-adapter] frames must be a list of objects.")
        lines = [json.dumps(frame, separators=(",", ":")).encode() + b"\n" for frame in frames]
        queued = sum(len(view) for _, view in self.outbox) + sum(map(len, lines))
        if queued > OUTBOX_LIMIT or any(len(line) > FRAME_LIMIT for line in lines):
            raise ProtocolError("[protocol-overflow] native input exceeded its bound.")
        if command and lines:
            self.unsent[command] = len(lines)
        self.outbox.extend([command, memoryview(line)] for line in lines)

    def _write(self):
        while self.outbox:
            command, view = self.outbox[0]
            try:
                written = (
                    self.transport.write(view)
                    if self.transport is not None
                    else os.write(self.stdin, view)
                )
            except BlockingIOError:
                return
            except BrokenPipeError as exc:
                raise ProtocolError("[protocol-pipe] the native closed its input.") from exc
            if written < len(view):
                self.outbox[0][1] = view[written:]
                return
            self.outbox.popleft()
            if command:
                self.unsent[command] -= 1
                if not self.unsent[command]:
                    del self.unsent[command]
                    self._advance(command, "sent")

    def _consume(self, data):
        self.buffer += data
        if b"\n" not in data:
            if len(self.buffer) > FRAME_LIMIT:
                raise ProtocolError(
                    f"[protocol-frame] a native frame exceeded {FRAME_LIMIT} bytes."
                )
            return
        *lines, rest = bytes(self.buffer).split(b"\n")
        self.buffer = bytearray(rest)
        for line in lines:
            if len(line) > FRAME_LIMIT:
                raise ProtocolError(
                    f"[protocol-frame] a native frame exceeded {FRAME_LIMIT} bytes."
                )
            if line.strip():
                self._frame(line)

    def _frame(self, line):
        try:
            message = json.loads(line)
        except ValueError as exc:
            raise ProtocolError("[protocol-frame] the native wrote a malformed frame.") from exc
        if not isinstance(message, dict):
            raise ProtocolError("[protocol-frame] a native frame is not an object.")
        result = self.adapter.feed(message)
        if not (isinstance(result, tuple) and len(result) == 2 and isinstance(result[0], list)):
            raise ProtocolError("[protocol-adapter] feed must return (events, frames).")
        events, replies = result
        self._queue(None, replies)
        for event in events:
            self._event(event)

    def _event(self, event):
        if (
            not isinstance(event, Event)
            or event.kind not in (*EVENTS, "tui_ready")
            or not isinstance(event.data, dict)
            or (event.command is not None and event.command not in self.commands)
            or (event.kind in ("accepted", "consumed", "rejected") and event.command is None)
        ):
            raise ProtocolError(f"[protocol-event] invalid or uncorrelated event {event!r:.200}.")
        if event.kind == "usage":
            usage = {"epoch": self.launch["epoch"], "at": time.time(), "snapshot": event.data}
            encode(usage)
            store.write_json(self.files["usage"], usage)
        elif event.kind in DISPLAY:
            self._show(self._entry(event.kind, event.command, event.data))
        elif event.kind in ("accepted", "consumed"):
            self._advance(event.command, event.kind)
        elif event.kind == "rejected":
            entry = self.commands[event.command]
            if entry[2] is not None and entry[2] < PROGRESS.index("consumed"):
                entry[2] = None
                self._record("rejected", event.command, event.data)
        elif event.kind == "ready":
            self._ready(event.data)
        elif event.kind == "tui_ready":
            if self.launch.get("endpoint") and not self.launch.get("tui_ready"):
                self.launch = update_launch(self.base, tui_ready=True)
        else:
            if event.kind == "model" and isinstance(event.data.get("model"), str):
                self.launch = update_launch(self.base, model=event.data["model"])
            self._record(event.kind, event.command, event.data)
            if event.kind == "permission":
                self._permission(event)

    def _ready(self, data):
        native = data.get("native_id")
        if not isinstance(native, str) or not native:
            raise ProtocolError("[protocol-identity] ready named no native session.")
        if self.launch.get("native_id") not in (None, native):
            raise ProtocolError("[protocol-identity] the native session is not the pinned one.")
        if self.ready:
            return  # Claude repeats init per turn
        self.ready = True
        self.launch = update_launch(
            self.base,
            state="ready",
            native_id=native,
            model=data.get("model") or self.launch["model"],
            native_history_origin=(
                "thread/start"
                if self.launch["provider"] == "codex"
                and self.launch.get("resume") is False
                and self.launch.get("native_id") is None
                else None
            ),
        )
        self._record("ready", data=data)

    def _advance(self, command, state):
        entry = self.commands[command]
        if entry[2] is not None and PROGRESS.index(state) > entry[2]:
            entry[2] = PROGRESS.index(state)
            self._record(state, command)

    def _permission(self, event):
        if self.stdin is None:
            return  # shutting down: nothing can answer it
        allow, reason = decide(self.session, self.launch, event)
        self._record(
            "decision",
            data={"request": event.data.get("request"), "allow": allow, "reason": reason},
        )
        self._queue(None, self.adapter.respond_permission(event, allow, reason))

    def _entry(self, kind, command=None, data=None):
        entry = self.commands.get(command) if command else None
        self.serial += 1
        return {
            "n": self.serial,
            "at": time.time(),
            "epoch": self.launch["epoch"],
            "kind": kind,
            "command": command,
            "what": entry[0] if entry else None,
            "assignment": entry[1] if entry else None,
            "data": data or {},
        }

    def _record(self, kind, command=None, data=None):
        record = self._entry(kind, command, data)
        append(self.files["journal"], encode(record), JOURNAL_LIMIT)
        self._show(record)

    def _show(self, record):
        data = {
            key: value[:TEXT_LIMIT] if isinstance(value, str) else value
            for key, value in record["data"].items()
        }
        try:
            line = encode({**record, "data": data})
        except ProtocolError:
            line = encode({**record, "data": {"clipped": True}})
        ring(self.files["display"], line + b"\n", DISPLAY_LIMIT)

    def _stderr(self):
        data = os.read(self.stderr, 65536)
        if data:
            ring(self.files["stderr"], data, STDERR_LIMIT)
        else:
            self.streams.discard(self.stderr)

    def _shutdown(self):
        """Stop the whole managed group, then drain what it wrote; an escaped pipe holder
        leaves cleanup pending."""
        verdict = self.job.shutdown()
        if self.stdin is not None:
            if self.transport is not None:
                self.transport.close()
            else:
                os.close(self.stdin)
            self.stdin = None
        parsing = self.transport is None
        deadline = time.monotonic() + config.number("lifetime", "shutdown_timeout")
        streams = {fd for fd in (self.stdout, self.stderr) if fd is not None}
        while streams and time.monotonic() < deadline:
            timeout = max(0, deadline - time.monotonic())
            for fd in select.select(sorted(streams), [], [], timeout)[0]:
                data = os.read(fd, 65536)
                if not data:
                    streams.discard(fd)
                elif fd == self.stderr:
                    ring(self.files["stderr"], data, STDERR_LIMIT)
                elif parsing:
                    try:
                        self._consume(data)
                    except (CaptainError, OSError, ValueError):
                        parsing = False
        if streams:
            self.job.invalidate("native output stayed open after group shutdown")
        for stream in (self.job.stdout, self.job.stderr):
            if stream is not None:
                stream.close()
        verdict = self.job.finish() if verdict.ok else verdict
        endpoint = self.launch.get("endpoint")
        if verdict.ok and endpoint and endpoint.startswith("unix://"):
            socket_path = Path(endpoint.removeprefix("unix://"))
            socket_path.unlink(missing_ok=True)
            socket_path.parent.rmdir()
        return verdict


if __name__ == "__main__":
    try:
        run(sys.argv[1])
    except Exception as exc:  # the log is the only witness a detached owner has
        print(json.dumps({"error": repr(exc), "at": time.time()}), file=sys.stderr)
        raise
