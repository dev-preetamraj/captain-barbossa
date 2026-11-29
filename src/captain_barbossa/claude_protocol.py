"""Claude stream-json codec for the protocol owner: pure wire translation, no I/O."""

import json
import re
import uuid

from captain_barbossa.protocol_state import TEXT_LIMIT, Event, ProtocolError

MIN_VERSION = (2, 1, 332)
MODES = ("default", "auto")
SUMMARY_LIMIT = 200
INTERRUPTED = ("aborted_streaming", "aborted_tools")
USAGE_KEYS = (
    "input_tokens",
    "output_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
)
INIT_ID = "init"


def clip(value, limit=SUMMARY_LIMIT):
    text = " ".join(str(value).split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def wire_error(reason):
    return ProtocolError(f"[protocol-claude] {reason}")


def blocks(message):
    content = (message.get("message") or {}).get("content")
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    if not isinstance(content, list) or not all(isinstance(block, dict) for block in content):
        raise wire_error(f"a {message.get('type')} frame has malformed content.")
    return content


def summary(block):
    fields = block.get("input")
    if isinstance(fields, dict):
        for key in ("command", "file_path", "pattern", "path", "url", "description"):
            if isinstance(fields.get(key), str):
                return clip(fields[key])
    return ""


def result_text(content):
    if isinstance(content, list):
        content = " ".join(part.get("text", "") for part in content if isinstance(part, dict))
    return clip(content) if isinstance(content, str) else ""


def counted(table):
    return {key: value for key, value in table.items() if isinstance(value, (int, float, str))}


class Adapter:
    def __init__(self, launch):
        self.launch = launch
        self.pending = {}
        self.queued = set()
        self.requests = {}
        self.tools = {}
        self.model = launch.get("model")
        self.turn_open = False
        self.unsolicited = False

    def argv(self):
        launch = self.launch
        found = re.search(r"\d+\.\d+\.\d+", str(launch.get("version") or ""))
        if not found or tuple(map(int, found.group().split("."))) < MIN_VERSION:
            raise wire_error(
                f"claude {launch.get('version')!r} is unsupported; "
                f"protocol crew need {'.'.join(map(str, MIN_VERSION))} or newer."
            )
        try:
            native = str(uuid.UUID(str(launch.get("native_id"))))
        except ValueError as exc:
            raise wire_error("a claude protocol crew needs a UUID native_id.") from exc
        options = launch.get("options") or {}
        mode = options.get("permission_mode", "default")
        if mode not in MODES:
            raise wire_error(f"permission mode {mode!r} is not one of {', '.join(MODES)}.")
        extra = options.get("args") or []
        if not isinstance(extra, list) or not all(isinstance(arg, str) for arg in extra):
            raise wire_error("options.args must be a list of strings.")
        settings = options.get("settings")
        argv = [
            launch["binary"],
            "-p",
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--verbose",
            "--replay-user-messages",
            "--include-hook-events",
            "--permission-mode",
            mode,
            "--resume" if launch.get("resume") else "--session-id",
            native,
        ]
        if launch.get("model"):
            argv += ["--model", launch["model"]]
        if settings:
            argv += ["--settings", settings if isinstance(settings, str) else json.dumps(settings)]
        return argv + extra

    def control(self, subtype, request_id, command=None, **fields):
        self.requests[request_id] = (subtype, command)
        return {
            "type": "control_request",
            "request_id": request_id,
            "request": {"subtype": subtype, **fields},
        }

    def start(self):
        return [self.control("initialize", INIT_ID)]

    def submit(self, command):
        text = command.data.get("text")
        if not isinstance(text, str) or not text:
            raise wire_error("a submit command carries no text.")
        marker = str(uuid.UUID(hex=command.id))
        self.pending[marker] = command.id
        return [
            {
                "type": "user",
                "session_id": "",
                "parent_tool_use_id": None,
                "uuid": marker,
                "message": {"role": "user", "content": [{"type": "text", "text": text}]},
            }
        ]

    def interrupt(self, command):
        return [self.control("interrupt", command.id, command)]

    def set_model(self, command):
        model = command.data.get("model")
        if not isinstance(model, str) or not model:
            raise wire_error("a set_model command names no model.")
        return [self.control("set_model", command.id, command, model=model)]

    def respond_permission(self, event, allow, reason):
        return []

    def feed(self, message):
        kind = message.get("type")
        handler = getattr(self, f"on_{kind}", None) if isinstance(kind, str) else None
        events = handler(message) if handler else []
        return events, []

    def on_control_request(self, message):
        raise wire_error("the native asked for a permission over the control channel.")

    def on_control_response(self, message):
        body = message.get("response")
        if not isinstance(body, dict) or not isinstance(body.get("request_id"), str):
            raise wire_error("a control response is malformed.")
        entry = self.requests.pop(body["request_id"], None)
        if entry is None:
            raise wire_error("a control response answers no request this adapter sent.")
        subtype, command = entry
        if body.get("subtype") != "success":
            reason = clip(body.get("error") or "the native refused the request")
            if command is None:
                raise wire_error(f"{subtype} failed: {reason}")
            return [Event("rejected", command.id, {"reason": reason})]
        answer = body.get("response")
        answer = answer if isinstance(answer, dict) else {}
        if subtype == "initialize":
            return [self.ready(self.launch.get("native_id"))]
        events = [Event("accepted", command.id)]
        if subtype == "set_model" and isinstance(answer.get("model"), str):
            events += self.note_model(answer["model"])
        return events

    def ready(self, native):
        data = {"native_id": native}
        if self.model:
            data["model"] = self.model
        return Event("ready", data=data)

    def note_model(self, model):
        if model == self.model:
            return []
        self.model = model
        return [Event("model", data={"model": model})]

    def on_system(self, message):
        subtype = message.get("subtype")
        if subtype == "init":
            session = message.get("session_id")
            if not isinstance(session, str) or not session:
                raise wire_error("system init carries no session_id.")
            events = [self.ready(session)]
            if isinstance(message.get("model"), str):
                events += self.note_model(message["model"])
            if not self.turn_open:
                self.turn_open = True
                self.unsolicited = not self.pending
                events.append(self.turn("started"))
            return events
        if subtype == "permission_denied":
            name = clip(message.get("tool_name") or "tool", 60)
            reason = clip(message.get("message") or "denied")
            return [
                Event(
                    "tool", data={"name": name, "phase": "result", "summary": f"denied: {reason}"}
                )
            ]
        return []

    def turn(self, state, **extra):
        data = {"state": state, **extra}
        if self.unsolicited:
            data["unsolicited"] = True
        return Event("turn", data=data)

    def on_command_lifecycle(self, message):
        command = self.pending.get(message.get("command_uuid"))
        state = message.get("state")
        if command is None:
            return []
        if state == "queued" and command not in self.queued:
            self.queued.add(command)
            return [Event("accepted", command)]
        if state == "cancelled":
            self.pending.pop(message["command_uuid"])
            return [Event("rejected", command, {"reason": "cancelled by the native"})]
        return []

    def on_user(self, message):
        marker = message.get("uuid")
        if message.get("isReplay"):
            command = self.pending.pop(marker, None) if isinstance(marker, str) else None
            if command is None:
                return []
            events = [] if command in self.queued else [Event("accepted", command)]
            self.queued.add(command)
            return [*events, Event("consumed", command)]
        events = []
        for block in blocks(message):
            if block.get("type") == "tool_result":
                name = self.tools.pop(block.get("tool_use_id"), "tool")
                text = result_text(block.get("content"))
                note = f"error: {text}" if block.get("is_error") else text
                events.append(
                    Event("tool", data={"name": name, "phase": "result", "summary": note})
                )
        return events

    def on_assistant(self, message):
        events = []
        for block in blocks(message):
            if block.get("type") == "text" and isinstance(block.get("text"), str):
                events.append(Event("text", data={"text": block["text"][:TEXT_LIMIT]}))
            elif block.get("type") == "tool_use":
                name = clip(block.get("name") or "tool", 60)
                self.tools[block.get("id")] = name
                events.append(
                    Event("tool", data={"name": name, "phase": "start", "summary": summary(block)})
                )
        return events

    def on_result(self, message):
        subtype = message.get("subtype")
        if not isinstance(subtype, str):
            raise wire_error("a result carries no subtype.")
        events = []
        if not self.turn_open:
            self.unsolicited = not self.pending
        marker = message.get("uuid")
        extra = {"turn": marker} if isinstance(marker, str) else {}
        if message.get("terminal_reason") in INTERRUPTED:
            state = "interrupted"
        elif subtype == "success" and not message.get("is_error"):
            state = "completed"
        else:
            state = "failed"
            events.append(Event("error", data={"reason": clip(self.failure(message, subtype))}))
        events.append(self.turn(state, **extra))
        self.turn_open = False
        self.unsolicited = False
        events.append(Event("usage", data=self.usage(message, marker)))
        return events

    def failure(self, message, subtype):
        errors = message.get("errors")
        if isinstance(errors, list) and errors:
            return "; ".join(str(error) for error in errors)
        return message.get("result") or subtype

    def usage(self, message, marker):
        usage = message.get("usage")
        models = message.get("modelUsage")
        snapshot = {
            "usage": {k: usage[k] for k in USAGE_KEYS if isinstance(usage.get(k), int)}
            if isinstance(usage, dict)
            else {},
            "modelUsage": {
                name: counted(entry)
                for name, entry in (models.items() if isinstance(models, dict) else ())
                if isinstance(entry, dict)
            },
            "total_cost_usd": message.get("total_cost_usd"),
        }
        if isinstance(marker, str):
            snapshot["turn"] = marker
        return snapshot
