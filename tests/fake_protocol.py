"""A toy JSON-lines native CLI, its adapter, and an owner bootstrap for protocol tests.

python fake_protocol.py native MODE...  the native; modes pick misbehaviour
python fake_protocol.py owner BASE JSON  an owner with this adapter and constant overrides
"""

import json
import os
import signal
import subprocess
import sys
import time

from captain_barbossa.transport.protocol_state import Event, Refused

ORPHAN = "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)"


class Adapter:
    def __init__(self, launch):
        self.launch = launch

    def argv(self):
        return [
            sys.executable,
            os.path.abspath(__file__),
            "native",
            *self.launch["options"]["modes"],
        ]

    def start(self):
        return [{"op": "init", "session": self.launch["native_id"]}]

    def submit(self, command):
        return [{"op": "user", "uuid": command.id, "text": command.data["text"]}]

    def interrupt(self, command):
        if "idle" in self.launch["options"]["modes"]:
            raise Refused("[interrupt-idle] no turn is running")
        return [{"op": "interrupt", "uuid": command.id}]

    def set_model(self, command):
        return [{"op": "model", "uuid": command.id, "model": command.data["model"]}]

    def respond_permission(self, event, allow, reason):
        return [
            {"op": "answer", "request": event.data["request"], "allow": allow, "reason": reason}
        ]

    def feed(self, message):
        kind = message.get("ev")
        if kind == "init":
            return [Event("ready", data={"native_id": message["session"], "model": "toy-1"})], []
        if kind in ("accepted", "consumed"):
            return [Event(kind, message["uuid"])], []
        if kind == "text":
            return [Event("text", data={"text": message["text"], "raw": message.get("raw")})], []
        if kind == "ask":
            return [Event("permission", data={"request": message["request"], "tool": "Bash"})], []
        if kind == "result":
            turn = Event("turn", data={"state": "completed"})
            return [turn, Event("usage", data={"tokens": message["tokens"]})], []
        return [], []


def native(modes):
    def emit(message):
        print(json.dumps(message), flush=True)

    for line in sys.stdin:
        message = json.loads(line)
        if message["op"] == "init":
            if "silent" in modes:
                continue
            emit({"ev": "init", "session": message["session"] or "toy-session"})
            if "garbage" in modes:
                print("not json", flush=True)
            if "huge" in modes:
                emit({"ev": "text", "text": "x" * (17 * 1024 * 1024)})
            if "bogus" in modes:
                emit({"ev": "consumed", "uuid": "f" * 32})
        elif message["op"] == "user":
            emit({"ev": "accepted", "uuid": message["uuid"]})
            if "orphan" in modes:
                child = subprocess.Popen([sys.executable, "-c", ORPHAN])
                emit({"ev": "text", "text": f"orphan {child.pid}"})
                os.kill(os.getpid(), signal.SIGKILL)
            if "ask" in modes:
                emit({"ev": "ask", "request": "r1"})
                answer = json.loads(sys.stdin.readline())
                emit({"ev": "text", "text": f"answer {answer['allow']} {answer['reason']}"})
            emit({"ev": "consumed", "uuid": message["uuid"]})
            emit({"ev": "text", "text": f"heard {message['text']}", "raw": "\x1b]0;title\x07"})
            emit({"ev": "result", "tokens": 7})
        elif message["op"] == "interrupt" and "mute" not in modes:
            emit({"ev": "accepted", "uuid": message["uuid"]})


def owner(base, overrides):
    from captain_barbossa.coordination import protocol_owner

    protocol_owner.ADAPTERS["toy"] = Adapter
    for name, value in json.loads(overrides).items():
        setattr(protocol_owner, name, value)
    protocol_owner.run(base)


SETTINGS = (
    "[lifetime]\nstartup_timeout=5.0\npoll_interval=0.01\n"
    "terminate_timeout=0.2\nshutdown_timeout=3.0\n"
)


def owner_argv(base, **overrides):
    return [sys.executable, os.path.abspath(__file__), "owner", str(base), json.dumps(overrides)]


def prepare(session, crew, *modes):
    from captain_barbossa.coordination import protocol_owner

    launch = {
        "provider": "toy",
        "binary": sys.executable,
        "cwd": session.meta["project"],
        "options": {"modes": list(modes)},
    }
    return protocol_owner.prepare(session, crew, launch, {})


def spawn(base, log, **overrides):
    return subprocess.Popen(
        owner_argv(base, **overrides),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=log,
        start_new_session=True,
    )


def until(check, timeout=10):
    deadline = time.monotonic() + timeout
    while True:
        value = check()
        if value or time.monotonic() > deadline:
            return value
        time.sleep(0.02)


def stop(base, process=None):
    """Shut a test owner down through its own command, killing it only as a last resort."""
    from captain_barbossa.transport import protocol_state

    try:
        if protocol_state.status(base) == "ready":
            epoch = protocol_state.read_launch(base)["epoch"]
            protocol_state.publish(base, "shutdown", epoch=epoch)
            until(lambda: not protocol_state.alive(base))
    finally:
        if process is not None:
            if process.poll() is None:
                process.kill()
            process.wait()


def display(base):
    from captain_barbossa.transport import protocol_state

    path = protocol_state.paths(base)["display"]
    return [json.loads(line) for line in path.read_bytes().splitlines()] if path.exists() else []


if __name__ == "__main__":
    if sys.argv[1] == "owner":
        owner(sys.argv[2], sys.argv[3])
    else:
        native(sys.argv[2:])
