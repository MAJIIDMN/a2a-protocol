"""`a2a hook permission`: send a coding agent's permission prompt to the owner's phone while away.

Each agent runs the hook its own way; this module turns its input into one request on the hub and
the decision back into the answer that agent understands. Not away, or a hub that does not answer
before away is known: the hook gives no decision, so the agent asks in its own window.
"""

from __future__ import annotations

import hashlib
import json
import re
import shlex
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import anyio

from a2a_protocol.client import HubClient, HubError

AGENTS = ("claude", "codex", "qwen", "opencode", "antigravity", "hermes")
# Agents whose hook runs before every tool call, not only when the agent would ask.
PRE_TOOL = ("antigravity",)
READ_TOOLS = {
    "read", "read_file", "view_file", "grep", "grep_search", "glob", "find_by_name", "list_dir",
    "ls", "list_directory", "search", "codebase_search", "web_search", "websearch", "todowrite",
    "todoread", "read_url_content", "view_code_item", "search_web", "list_resources", "read_resource",
    "ask_question",
}  # fmt: skip
SHELL_TOOLS = {"bash", "shell", "run_shell_command", "run_command", "exec_command", "local_shell", "terminal"}
WRITE_TOOLS = {
    "edit", "write", "multiedit", "notebookedit", "apply_patch", "write_file", "replace",
    "edit_file", "write_to_file", "replace_file_content", "multi_replace_file_content", "patch",
}  # fmt: skip
SECRETS = [
    re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|sk-[\w-]{16,}|xox[abprs]-[\w-]{10,})"),
    re.compile(r"\b(AKIA[0-9A-Z]{16}|eyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{8,})"),
    re.compile(r"(?i)\b(bearer|basic)[ \t]+[\w.~+/=-]{8,}"),
]
KEY_LINE = re.compile(r"[A-Za-z0-9+/=]{40,}")
ASSIGNED = re.compile(
    r"""(?i)\b([\w-]*(?:key|token|secret|passw(?:or)?d|pwd|credential)[\w-]*"""
    r"""(?:[ \t]+=[ \t]*|=|[ \t]*:[ \t]*))"""
    r"""("[^"]*"|'[^']*'|[^\s;&|<>()`]+)"""
)
# A value that can run something is code the owner must see, not a secret to hide.
RUNS_CODE = re.compile(r"\$[({]|`|\A(?=.*[;&|<>\n])(?=.*[\s$])", re.S)
# One plain command: no operator, substitution, redirect, comment or newline outside quotes.
SIMPLE_COMMAND = re.compile(
    r"""(?:[^'"\\`$;&|<>()#\r\n]|\\[^\r\n]|'[^']*'|"(?:[^"\\`$]|\\.|\$(?![({]))*"|\$(?![({'"])|(?<=\S)\#)*+""",
    re.S,
)
SYSTEM_PATH = re.compile(r"^/(usr/(local/)?)?s?bin/(?=[^/]+$)")
# Programs whose arguments are another command, so their name says nothing about what runs.
LAUNCHERS = {
    "sh", "bash", "zsh", "dash", "ksh", "fish", "pwsh", "powershell", "cmd", "busybox",
    "eval", "exec", "command", "builtin", "coproc", "trap", "time", "!", "source", ".",
    "env", "sudo", "doas", "su", "xargs", "parallel", "timeout", "nohup", "nice", "ionice",
    "setsid", "stdbuf", "flock", "watch", "script", "strace", "chroot", "ssh",
}  # fmt: skip
FIND_ACTIONS = {"-exec", "-execdir", "-ok", "-okdir", "-delete"}
# git options that set config or name a program to run, so `git.push` would cover any command.
GIT_RUNS = ("-c", "--config", "--upload-pack", "--receive-pack", "--exec")
MAX_ACTION = 200  # the hub refuses longer names
MAX_SUMMARY = 500
POLL_SECONDS = 2.0

Verdict = tuple[str, str] | None
"""("allow" or "deny", message), or None for no decision: the agent asks in its own window."""


def mask(text: str) -> str:
    """Hides values that look like secrets, so they never leave the machine."""
    if "PRIVATE KEY-----" in text:
        text = KEY_LINE.sub("***", text)
    for pattern in SECRETS:
        text = pattern.sub("***", text)
    return ASSIGNED.sub(lambda m: m[0] if RUNS_CODE.search(m[2]) else f"{m[1]}***", text)


def shorten(text: str) -> str:
    """Keeps both ends of a long text and says how much is hidden, so no command ends unseen."""
    if len(text) <= MAX_SUMMARY:
        return text
    return f"{text[:300]} … {len(text) - 450} characters hidden … {text[-150:]}"


def tool_call(agent: str, event: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """The tool name and its input from the hook's stdin JSON."""
    if agent == "antigravity":
        call = event.get("toolCall") or {}
        return str(call.get("name", "")), dict(call.get("args") or {})
    if agent == "opencode":  # the plugin sends the permission evaluation: action, resources, metadata
        resources = [str(r) for r in event.get("resources") or []]
        details = {"command": "\n".join(resources), "path": resources[0] if resources else ""}
        return str(event.get("action", "")), {**details, **dict(event.get("metadata") or {})}
    return str(event.get("tool_name", "")), dict(event.get("tool_input") or {})


def command_of(tool_input: dict[str, Any]) -> str:
    command = tool_input.get("command") or tool_input.get("CommandLine") or tool_input.get("cmd") or ""
    return shlex.join(map(str, command)) if isinstance(command, list) else str(command)


def action_for(tool: str, tool_input: dict[str, Any]) -> str:
    """A dotted action name, the unit grants are given for: `git.push`, `bash.rm`, `file.write`."""
    name = tool.lower()
    if name in SHELL_TOOLS:
        command = command_of(tool_input).strip()
        if not command:
            return "bash"
        words = shlex.split(command) if SIMPLE_COMMAND.fullmatch(command) else []
        first = SYSTEM_PATH.sub("", words[0]) if words else ""
        action = f"bash.{first}"
        git_runs = first == "git" and (
            len(words) < 2
            or words[1].startswith("-")  # global options (-c, -C, --exec-path) come before the subcommand
            or any(w == o or w.startswith(o + "=") for w in words for o in GIT_RUNS)
            or (words[1] == "clone" and "-u" in words)
        )
        if first == "git" and not git_runs:
            action = f"git.{words[1]}"
        if (
            not first
            or "=" in first  # VAR=value or VAR+=value before the program
            or "$" in first
            or first.rsplit("/", 1)[-1] in LAUNCHERS
            or (first == "find" and FIND_ACTIONS.intersection(words))
            or git_runs
            or len(action) > MAX_ACTION
        ):
            # It can run more than its first word says, so a grant covers this exact text only.
            return f"shell.compound.{hashlib.sha256(command.encode(errors='surrogatepass')).hexdigest()[:16]}"
        return action
    if name in WRITE_TOOLS:
        return "file.write"
    if name == "call_mcp_tool":  # Antigravity's lazy MCP calls
        return f"mcp.{tool_input.get('ServerName', '')}.{tool_input.get('ToolName', '')}"
    if name.startswith("mcp__"):
        return "mcp." + ".".join(p for p in name.removeprefix("mcp__").split("__") if p)
    return name or "tool"


def summary_for(tool: str, tool_input: dict[str, Any]) -> str:
    name = tool.lower()
    if name in SHELL_TOOLS:
        text = command_of(tool_input)
    elif name in WRITE_TOOLS:
        path = next(
            (
                tool_input[k]
                for k in ("file_path", "path", "Path", "TargetFile", "filePath")
                if tool_input.get(k)
            ),
            "",
        )
        text = f"{tool} {path}".strip() if path else f"{tool} {json.dumps(tool_input)[:300]}"
    else:
        text = f"{tool} {json.dumps(tool_input, ensure_ascii=False)}"
    return shorten(mask(text))


async def ask_phone(
    c: HubClient,
    action: str,
    summary: str,
    details: dict[str, Any],
    timeout: float,
    sleep: Callable[[float], Awaitable[None]] = anyio.sleep,
    *,
    session: str | None = None,
    while_away: bool = True,
) -> dict[str, Any] | None:
    """Opens a request in `session` (default the current one) and waits; the final request, or None
    once away is off when `while_away`."""
    if session is None:
        try:
            session = await c.session_id()
        except HubError:
            session = None
    params: dict[str, Any] = {
        "action": action,
        "summary": summary,
        "details": details,
        "expiresInSeconds": int(timeout),
    }
    if session:
        params["session"] = session
    request = dict(await c.call("approval/Request", params))
    deadline = time.monotonic() + timeout
    while request["state"] == "pending" and time.monotonic() < deadline:
        await sleep(POLL_SECONDS)
        if while_away and not (await c.call("approval/Away"))["away"]:
            return None
        request = dict(await c.call("approval/Get", {"requestId": request["requestId"]}))
    return request


async def decide(
    c: HubClient,
    agent: str,
    event: dict[str, Any],
    timeout: float,
    sleep: Callable[[float], Awaitable[None]] = anyio.sleep,
) -> Verdict:
    """Asks the owner's phone while away; None when the agent should ask in its own window."""
    tool, tool_input = tool_call(agent, event)
    if agent in PRE_TOOL and (
        tool.lower() in READ_TOOLS
        or tool.lower().startswith("mcp_a2a_")
        or (tool.lower() == "call_mcp_tool" and tool_input.get("ServerName") == "a2a")
    ):
        return None
    try:
        if not (await c.call("approval/Away"))["away"]:
            return None
    except Exception:
        return None  # an unreachable hub must not stop the agent when nobody said away
    minutes = max(1, round(timeout / 60))
    details = {"tool": tool, "agent": agent, "cwd": str(event.get("cwd", ""))}
    try:
        request = await ask_phone(
            c, action_for(tool, tool_input), summary_for(tool, tool_input), details, timeout, sleep
        )
    except Exception as e:
        return (
            "deny",
            f"The owner is away and the A2A hub could not be reached ({type(e).__name__}); try later.",
        )
    if request is None:
        return None  # the owner is back: ask at the machine
    if request["state"] == "approved":
        decision = request.get("decision") or {}
        # a grant that approved by itself carries the hub's text, not the owner's
        from_owner = not str(decision.get("decidedBy", "")).startswith("grt_")
        return "allow", str(decision.get("note") or "") if from_owner else ""
    if request["state"] == "rejected":
        note = (request.get("decision") or {}).get("note")
        return (
            "deny",
            f"The owner rejected this on their phone: {note}"
            if note
            else "The owner rejected this on their phone.",
        )
    return (
        "deny",
        f"The owner is away and nobody answered on the phone within {minutes} minutes. Stop here and report.",
    )


def _note_file(session_id: str) -> Path:
    name = hashlib.sha256(session_id.encode()).hexdigest()[:16]
    return Path("~/.a2a/state/notes").expanduser() / name


def save_note(session_id: str, note: str) -> None:
    """Keeps the owner's note on an approval until the agent's next PostToolUse hook."""
    path = _note_file(session_id)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_text(note)


def take_note(session_id: str) -> str:
    """The PostToolUse hook's stdout: the saved note as context for Claude, once; empty if none."""
    path = _note_file(session_id)
    try:
        note = path.read_text()
        path.unlink()
    except OSError:
        return ""
    context = f"The owner approved that on their phone with a note: {note}"
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": context}})


def render(agent: str, verdict: Verdict) -> str:
    """The hook's stdout for `agent`; empty means no decision."""
    if agent == "antigravity":
        if verdict is None:
            return json.dumps({"decision": "allow"})  # defer to Antigravity's own policy
        gate = "auto_approve" if verdict[0] == "allow" else "deny"
        return json.dumps({"decision": gate, "reason": verdict[1]} if verdict[1] else {"decision": gate})
    if agent == "opencode":
        return json.dumps(
            {"status": "ask" if verdict is None else verdict[0], "message": verdict[1] if verdict else ""}
        )
    if agent == "hermes":
        choice = None if verdict is None else ("once" if verdict[0] == "allow" else "deny")
        return json.dumps({"choice": choice, "message": verdict[1] if verdict else ""})
    if verdict is None:
        return ""
    decision: dict[str, Any] = {"behavior": verdict[0]}
    if verdict[0] == "deny":
        decision["message"] = verdict[1]
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": decision}})
