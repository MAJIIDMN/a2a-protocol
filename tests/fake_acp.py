#!/usr/bin/env python3
"""A fake ACP agent on stdio: echoes the prompt, and asks permission for a command or a read the
prompt names ("run: CMD", "read: PATH"). Tells whether it resumed a session it made earlier."""

import json
import sys

sessions: set[str] = set()
mode = "auto"
MODES = {
    "currentModeId": "auto",
    "availableModes": [{"id": "default", "name": "Manual"}, {"id": "auto", "name": "Auto"}],
}
pending: dict[int, str] = {}


def send(message: dict) -> None:  # type: ignore[type-arg]
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()


def say(session: str, text: str) -> None:
    update = {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}
    send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": session, "update": update}})


def read() -> dict:  # type: ignore[type-arg]
    line = sys.stdin.readline()
    if not line:
        sys.exit(0)
    return dict(json.loads(line))


def ask(session: str, kind: str, raw: dict) -> str:  # type: ignore[type-arg]
    options = [
        {"optionId": "yes", "name": "Allow", "kind": "allow_once"},
        {"optionId": "always", "name": "Always", "kind": "allow_always"},
        {"optionId": "no", "name": "Reject", "kind": "reject_once"},
    ]
    call = {"toolCallId": "t1", "title": json.dumps(raw), "kind": kind, "rawInput": raw}
    send(
        {
            "jsonrpc": "2.0",
            "id": 900,
            "method": "session/request_permission",
            "params": {"sessionId": session, "toolCall": call, "options": options},
        }
    )
    # The client may send other requests' answers first; only ours matters here.
    while True:
        message = read()
        if message.get("id") == 900:
            outcome = message["result"]["outcome"]
            return str(outcome.get("optionId", outcome["outcome"]))


# A client request the fake never advertised, to see the client refuse it.
while True:
    message = read()
    method, params, mid = message.get("method"), message.get("params", {}), message.get("id")
    if method == "initialize":
        send(
            {
                "jsonrpc": "2.0",
                "id": mid,
                "result": {
                    "protocolVersion": 1,
                    "agentCapabilities": {"loadSession": True},
                    "authMethods": [],
                },
            }
        )
    elif method == "session/new":
        sid = f"s{len(sessions) + 1}"
        sessions.add(sid)
        send({"jsonrpc": "2.0", "id": mid, "result": {"sessionId": sid, "modes": MODES}})
    elif method == "session/load":
        say(params["sessionId"], "old history that must not show up")
        send({"jsonrpc": "2.0", "id": mid, "result": {"modes": MODES}})
    elif method == "session/set_mode":
        mode = params["modeId"]
        send({"jsonrpc": "2.0", "id": mid, "result": {}})
    elif method == "session/prompt":
        sid = params["sessionId"]
        text = params["prompt"][0]["text"].split("\n")[0]
        send(
            {
                "jsonrpc": "2.0",
                "id": 800,
                "method": "fs/read_text_file",
                "params": {"sessionId": sid, "path": "/etc/passwd"},
            }
        )
        refused = read()
        assert refused["id"] == 800 and refused["error"]["code"] == -32601, refused
        if text == "noise":  # stdout lines that parse as JSON but are not messages
            for line in ("42", '"method"', "[1, 2]", "null", "not json"):
                sys.stdout.write(line + "\n")
            sys.stdout.flush()
        say(sid, f"done: {text}")
        if text.startswith("run: "):
            say(sid, f" [{ask(sid, 'execute', {'command': text[5:]})}]")
        elif text.startswith("read: "):
            say(sid, f" [{ask(sid, 'read', {'path': text[6:]})}]")
        say(sid, f" (session={sid}, mode={mode})")
        send({"jsonrpc": "2.0", "id": mid, "result": {"stopReason": "end_turn"}})
