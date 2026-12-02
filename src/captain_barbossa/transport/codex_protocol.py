"""Pure Codex app-server codec; the owner supplies I/O and deadlines."""

import re

from .protocol_state import Event, ProtocolError, Refused
from .websocket_transport import Transport

MIN_VERSION = (0, 172, 0)
APPROVAL_TOOLS = {
    "item/commandExecution/requestApproval": "Bash",
    "item/fileChange/requestApproval": "Edit",
}
CLIENT_MESSAGE_ID_VERSION = (0, 172, 0)
UNREAD = "[mail-unread] the turn ended before the steered mail was read"


class Adapter:
    def __init__(self, launch):
        self.launch = launch
        self.options = launch.get("options") or {}
        found = re.search(r"\d+\.\d+\.\d+", str(launch.get("version") or ""))
        self.version = tuple(map(int, found.group().split("."))) if found else ()
        self.client_message_ids = self.version >= CLIENT_MESSAGE_ID_VERSION
        if launch.get("endpoint"):
            self.connect = lambda deadline: Transport(launch["endpoint"], deadline)
        self.thread = None
        self.turn = None
        self.model = launch.get("model")
        self.serial = 0
        self.pending = {}
        self.mail = {}
        # Submissions held while a turn/start is unanswered; steered once its turn exists.
        self.held = []
        self.permissions = {}
        # File changes by item id: the approval request names the item, not its paths.
        self.changes = {}
        self.ended = set()
        self.cancellation = None

    def argv(self):
        if self.version < MIN_VERSION:
            raise ProtocolError(
                f"codex {self.launch.get('version')!r} is unsupported; protocol crew need "
                f"{'.'.join(map(str, MIN_VERSION))} or newer."
            )
        extra = self.options.get("args") or []
        if not isinstance(extra, list) or not all(isinstance(arg, str) for arg in extra):
            raise ProtocolError("options.args must be a list of strings.")
        listen = ["--listen", self.launch["endpoint"]] if self.launch.get("endpoint") else []
        return [self.launch["binary"], "app-server", *listen, *extra]

    def _request(self, method, params, command=None, retry=False):
        self.serial += 1
        self.pending[self.serial] = (method, command, params, retry)
        return {"id": self.serial, "method": method, "params": params}

    def start(self):
        return [
            self._request(
                "initialize",
                {
                    "clientInfo": {"name": "captain", "version": "1"},
                    "capabilities": {"experimentalApi": True},
                },
            )
        ]

    def submit(self, command):
        if not self.thread or command.id in self.mail:
            raise ProtocolError("invalid submission state")
        text = command.data["text"]
        if not self.client_message_ids:
            text += f"\n[captain-mail:{command.id}]"
        self.mail[command.id] = {
            "text": text,
            "turn": self.turn,
            "accepted": False,
            "seen": set(),
            "consumed": False,
        }
        if any(row[0] == "turn/start" for row in self.pending.values()):
            self.held.append(command.id)
            return []
        return [self._send(command.id)]

    def _send(self, command):
        text = self.mail[command]["text"]
        params = {"threadId": self.thread, "input": [{"type": "text", "text": text}]}
        if self.client_message_ids:
            params["clientUserMessageId"] = command
        method = "turn/start"
        if self.turn:
            method = "turn/steer"
            params["expectedTurnId"] = self.turn
        self.mail[command]["turn"] = self.turn
        return self._request(method, params, command)

    def _flush(self):
        frames = []
        while self.held and not any(row[0] == "turn/start" for row in self.pending.values()):
            frames.append(self._send(self.held.pop(0)))
        return frames

    def interrupt(self, command):
        if not self.turn:
            raise Refused("[interrupt-idle] no turn is running")
        if self.cancellation:
            raise Refused("[interrupt-pending] an interrupt of this turn is unconfirmed")
        params = {"threadId": self.thread, "turnId": self.turn}
        self.cancellation = (command.id, params, False)
        return [self._request("turn/interrupt", params, command.id)]

    def set_model(self, command):
        # Update the shared thread, including turns submitted by the attached native TUI.
        return [
            self._request(
                "thread/settings/update",
                {"threadId": self.thread, "model": command.data["model"]},
                command.id,
            )
        ]

    def respond_permission(self, event, allow, reason):
        request = event.data["request"]
        if request not in self.permissions:
            raise ProtocolError("unknown approval")
        method, tool = self.permissions.pop(request)
        match method:
            case method if method in APPROVAL_TOOLS:
                result = {"decision": "accept" if allow and tool else "decline"}
            case "mcpServer/elicitation/request":
                result = {"action": "decline"}
            case "item/tool/requestUserInput":
                result = {"answers": {}}
            case "item/permissions/requestApproval":
                result = {"permissions": {}}
            case "item/tool/call":
                result = {"contentItems": [], "success": False}
            case "execCommandApproval" | "applyPatchApproval":
                result = {"decision": {"denied": {"rejection": reason}}}
            case "account/chatgptAuthTokens/refresh" | "attestation/generate":
                return [{"id": request, "error": {"code": -32000, "message": reason}}]
            case _:
                return [{"id": request, "error": {"code": -32601, "message": "Method not found"}}]
        return [{"id": request, "result": result}]

    def _receipts(self):
        events = []
        for command, mail in self.mail.items():
            if mail["accepted"] and mail["turn"] in mail["seen"] and not mail["consumed"]:
                mail["consumed"] = True
                events.append(Event("consumed", command))
        return events

    def feed(self, message):
        try:
            return self._feed(message)
        except (ProtocolError, KeyError, TypeError, ValueError, AttributeError) as exc:
            raise ProtocolError(f"malformed Codex frame: {exc}; frame={message!r}") from exc

    def _feed(self, message):
        if not isinstance(message, dict):
            raise ProtocolError("Codex frame is not an object")
        events, frames = [], []
        if "method" not in message:
            request = message["id"]
            if request not in self.pending or ("result" in message) == ("error" in message):
                raise ProtocolError("uncorrelated Codex response")
            method, command, params, retry = self.pending.pop(request)
            if "error" in message:
                error = message["error"]
                if (
                    method == "turn/interrupt"
                    and not retry
                    and self.cancellation
                    and error.get("code") == -32600
                    and "no active turn" in error["message"]
                ):
                    self.cancellation = (command, params, True)
                    return [], []
                if not command:
                    raise ProtocolError("Codex handshake failed")
                if method == "turn/interrupt":
                    self.cancellation = None
                return [Event("rejected", command, {"reason": error["message"]})], self._flush()
            result = message["result"]
            if not isinstance(result, dict):
                raise ProtocolError("invalid result")
            if method == "initialize":
                params = {
                    "cwd": self.launch["cwd"],
                    "approvalPolicy": self.options.get("approval", "untrusted"),
                    "approvalsReviewer": "user",
                    "sandbox": self.options.get("sandbox", "read-only"),
                }
                if self.model:
                    params["model"] = self.model
                frames = [
                    {"method": "initialized", "params": {}},
                    self._request("thread/start", params),
                ]
            elif method == "thread/start":
                self.thread = result["thread"]["id"]
                if not isinstance(self.thread, str) or not self.thread:
                    raise ProtocolError("missing thread identity")
                events.append(
                    Event("ready", data={"native_id": self.thread, "model": result.get("model")})
                )
            elif method == "thread/settings/update":
                events.append(Event("accepted", command))
            elif method in ("turn/start", "turn/steer"):
                turn = result["turn"]["id"] if method == "turn/start" else result["turnId"]
                if not isinstance(turn, str) or not turn:
                    raise ProtocolError("missing turn identity")
                if method == "turn/start":
                    self.turn = turn
                    # The rollout exists before this reply; don't wait for startup hooks.
                    events.append(Event("tui_ready"))
                elif turn != params["expectedTurnId"]:
                    raise ProtocolError("steer changed turn")
                self.mail[command].update(turn=turn, accepted=True)
                events.append(Event("accepted", command))
                if turn in self.ended:
                    # The steer landed on a turn that already finished: it was never read.
                    del self.mail[command]
                    events.append(Event("rejected", command, {"reason": UNREAD}))
                events.extend(self._receipts())
                frames.extend(self._flush())
            elif method == "turn/interrupt":
                self.cancellation = None
                frames.append(
                    self._request(
                        "thread/backgroundTerminals/clean", {"threadId": self.thread}, command
                    )
                )
            elif method == "thread/backgroundTerminals/clean":
                events.append(Event("accepted", command))
            return events, frames
        method, params = message["method"], message.get("params", {})
        if not isinstance(method, str) or not isinstance(params, dict):
            raise ProtocolError("invalid notification")
        # The app-server broadcasts every loaded thread, e.g. an attached TUI's ephemeral
        # title thread; only this crew's thread is ours to judge.
        foreign = params.get("threadId", self.thread) != self.thread
        if "id" in message:
            request = message["id"]
            if (
                not isinstance(request, (str, int))
                or isinstance(request, bool)
                or request in self.permissions
            ):
                raise ProtocolError("invalid or duplicate approval id")
            tool = None if foreign else APPROVAL_TOOLS.get(method)
            self.permissions[request] = method, tool
            data = {
                "request": request,
                "tool": tool or "unknown",
                "summary": str(params.get("command", params.get("reason", "approval")))[:2000],
                "turn": params.get("turnId"),
                "item": params.get("itemId"),
                "cwd": params.get("cwd"),
            }
            if tool == "Bash" and isinstance(params.get("command"), str):
                data["command"] = params["command"]
            if tool == "Edit":
                data["changes"] = self.changes.get(params.get("itemId"), [])
            return [Event("permission", data=data)], []
        if foreign:
            return [], []
        if method == "item/completed":
            item = params["item"]
            if item["type"] == "userMessage":
                client_id = item.get("clientId")
                if client_id is not None:
                    if mail := self.mail.get(client_id):
                        mail["seen"].add(params["turnId"])
                elif not self.client_message_ids:
                    text = "".join(
                        part["text"] for part in item["content"] if part["type"] == "text"
                    )
                    for mail in self.mail.values():
                        if text == mail["text"]:
                            mail["seen"].add(params["turnId"])
                events.extend(self._receipts())
            elif item["type"] == "agentMessage" and isinstance(item.get("text"), str):
                events.append(Event("text", data={"text": item["text"]}))
            elif item["type"] in ("commandExecution", "fileChange"):
                self.changes.pop(item["id"], None)
                note = item.get("status", "")
                if item.get("exitCode") is not None:
                    note = f"{note} exit {item['exitCode']}"
                events.append(
                    Event("tool", data={"name": item["type"], "phase": "result", "summary": note})
                )
        elif method == "turn/completed":
            turn = params["turn"]
            if turn["status"] not in ("completed", "interrupted", "failed"):
                raise ProtocolError("unknown terminal status")
            events.append(Event("turn", data={"state": turn["status"], "turn": turn["id"]}))
            self.ended.add(turn["id"])
            if self.turn == turn["id"]:
                self.turn = None
            if self.cancellation and self.cancellation[1]["turnId"] == turn["id"]:
                events.append(
                    Event(
                        "rejected",
                        self.cancellation[0],
                        {"reason": "[interrupt-unknown] turn ended before cancellation confirmed"},
                    )
                )
                self.cancellation = None
            # A steer accepted into this turn but never recorded as a user item went unread.
            for command, mail in list(self.mail.items()):
                if mail["turn"] == turn["id"] and mail["accepted"] and not mail["consumed"]:
                    del self.mail[command]
                    events.append(Event("rejected", command, {"reason": UNREAD}))
        elif method == "turn/started":
            turn = params["turn"]["id"]
            if not isinstance(turn, str) or not turn:
                raise ProtocolError("missing turn identity")
            self.turn = turn
            events.append(Event("turn", data={"state": "started", "turn": turn}))
        elif method == "thread/settings/updated":
            events.append(Event("model", data={"model": params["threadSettings"]["model"]}))
        elif method == "thread/tokenUsage/updated":
            usage = params["tokenUsage"]
            if not isinstance(usage, dict) or not isinstance(usage["total"], dict):
                raise ProtocolError("invalid usage")
            events.append(Event("usage", data=usage))
        elif method == "item/started" and params["item"]["type"] in (
            "commandExecution",
            "fileChange",
        ):
            item = params["item"]
            if item["type"] == "fileChange":
                self.changes[item["id"]] = [
                    {
                        "path": change["path"],
                        "kind": change["kind"]["type"],
                        "move": change["kind"].get("move_path"),
                    }
                    for change in item["changes"]
                ]
                summary = ", ".join(change["path"] for change in item["changes"])
            else:
                summary = str(item.get("command", ""))
            events.append(
                Event(
                    "tool", data={"name": item["type"], "phase": "start", "summary": summary[:200]}
                )
            )
        if method == "item/started" and params["item"]["type"] != "userMessage":
            if (
                self.cancellation
                and self.cancellation[2]
                and params["turnId"] == self.cancellation[1]["turnId"]
            ):
                command, bound, _ = self.cancellation
                self.cancellation = (command, bound, False)
                frames.append(self._request("turn/interrupt", bound, command, retry=True))
        return events, frames
