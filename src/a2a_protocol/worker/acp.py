"""Runs any Agent Client Protocol (ACP) agent for one task: `opencode acp`, `gemini --experimental-acp`,
Claude Code through its ACP adapter, and others.

The worker is the ACP client. Every permission prompt the agent raises (`session/request_permission`)
comes here: actions the policy lists in `tools` are allowed, actions in `approvals` wait for the
owner's answer on the hub, and everything else is refused. The client advertises no file system or
terminal, so the agent uses its own tools, and asks before the risky ones as its permission mode
says. An agent run in a mode that never asks is not limited by this runner.
"""

from __future__ import annotations

import fnmatch
import json
import logging
import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

import anyio
from anyio.abc import Process
from anyio.streams.buffered import BufferedByteReceiveStream

from a2a_protocol.cli.permission import action_for, command_of, mask, shorten
from a2a_protocol.worker.process import RunResult, _kill

logger = logging.getLogger(__name__)

PROTOCOL_VERSION = 1
KIND_ACTIONS = {
    "read": "file.read",
    "search": "file.search",
    "edit": "file.write",
    "delete": "file.write",
    "move": "file.write",
    "fetch": "web.fetch",
    "think": "think",
    "switch_mode": "mode.switch",
}
DEFAULT_TOOLS = ("file.read", "file.search", "think")

Ask = Callable[[str, str, dict[str, Any]], Awaitable[tuple[bool, str]]]
"""(action, summary, details) to (True once the owner approves, the owner's note or "")."""


def _command_text(raw: Any) -> str:
    return command_of(raw) if isinstance(raw, dict) else ""


def action_of(tool_call: dict[str, Any]) -> str:
    """The dotted action a tool call stands for, in the names grants and approvals use."""
    kind = str(tool_call.get("kind") or "other")
    if kind == "execute":
        return action_for("bash", {"command": _command_text(tool_call.get("rawInput"))})
    if kind in KIND_ACTIONS:
        return KIND_ACTIONS[kind]
    return action_for(str(tool_call.get("name") or tool_call.get("title") or "tool"), {})


def summary_of(tool_call: dict[str, Any]) -> str:
    command = _command_text(tool_call.get("rawInput"))
    paths = [str(p.get("path")) for p in tool_call.get("locations") or [] if isinstance(p, dict)]
    text = command or " ".join([str(tool_call.get("title") or ""), *paths]).strip()
    return shorten(mask(text))


def _matches(action: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatchcase(action, p) for p in patterns)


class _Peer:
    """JSON-RPC over the agent's stdio, one JSON message per line."""

    def __init__(self, process: Process, on_request: Callable[[dict[str, Any]], Awaitable[Any]]) -> None:
        assert process.stdin is not None and process.stdout is not None
        self.process = process
        self.lines = BufferedByteReceiveStream(process.stdout)
        self.on_request = on_request
        self.on_update: Callable[[dict[str, Any]], None] = lambda update: None
        self.waiting: dict[int, anyio.Event] = {}
        self.results: dict[int, dict[str, Any]] = {}
        self.next_id = 0

    async def write(self, message: dict[str, Any]) -> None:
        assert self.process.stdin is not None
        await self.process.stdin.send((json.dumps({"jsonrpc": "2.0", **message}) + "\n").encode())

    async def call(self, method: str, params: dict[str, Any]) -> Any:
        self.next_id += 1
        mid, done = self.next_id, anyio.Event()
        self.waiting[mid] = done
        await self.write({"id": mid, "method": method, "params": params})
        await done.wait()
        reply = self.results.pop(mid, None)
        if reply is None:
            raise RuntimeError(f"{method}: the agent exited")
        if "error" in reply:
            raise RuntimeError(f"{method}: {reply['error'].get('message', reply['error'])}")
        return reply.get("result")

    async def read(self, tg: anyio.abc.TaskGroup) -> None:
        while True:
            try:
                line = await self.lines.receive_until(b"\n", 16 * 1024 * 1024)
            except (anyio.EndOfStream, anyio.IncompleteRead):
                for done in self.waiting.values():  # the agent died: wake every caller
                    done.set()
                return
            try:
                message = json.loads(line)
            except ValueError:
                continue  # agents may log to stdout
            if not isinstance(message, dict):
                continue  # a log line that happens to parse as JSON, such as a bare number
            if "method" not in message:
                mid = message.get("id")
                if mid in self.waiting:
                    self.results[mid] = message
                    self.waiting.pop(mid).set()
            elif "id" in message:
                tg.start_soon(self._answer, message)
            elif message["method"] == "session/update":
                self.on_update(message.get("params", {}).get("update", {}))

    async def _answer(self, message: dict[str, Any]) -> None:
        try:
            result = await self.on_request(message)
        except LookupError:
            await self.write({"id": message["id"], "error": {"code": -32601, "message": "Method not found"}})
            return
        await self.write({"id": message["id"], "result": result})


@dataclass
class Acp:
    command: list[str]
    """The agent's ACP command, such as [opencode, acp] or [gemini, --experimental-acp]."""
    workdir: Path = field(default_factory=Path.cwd)
    tools: list[str] = field(default_factory=lambda: list(DEFAULT_TOOLS))
    """Actions allowed without asking, as patterns: file.read, bash.ls, git.*."""
    approvals: list[str] = field(default_factory=list)
    """Actions that wait for the owner; the worker fills them from the policy."""
    ask: Ask | None = None
    """Asks the owner; the worker sets it. Without it, approval actions are refused."""
    mode: str | None = "default"
    """The session mode to switch to when the agent offers it. Claude Code's ACP adapter starts in
    `auto`, which decides permissions itself and never asks; `default` asks before changes."""
    model: str | None = None
    """A value of the agent's `model` config option, such as haiku, when it offers one."""
    timeout_seconds: float = 1800
    max_output_bytes: int = 200_000
    # shortcut: an agent without session/load starts fresh on each task; snapshots are not added then
    resumes: ClassVar[bool] = True
    enforces_tools: ClassVar[bool] = True
    _notes: list[str] = field(default_factory=list, init=False, repr=False)

    async def decide(self, tool_call: dict[str, Any]) -> bool:
        action = action_of(tool_call)
        if _matches(action, self.tools):
            return True
        if self.ask is not None and _matches(action, self.approvals):
            details = {"tool": tool_call.get("title", ""), "kind": tool_call.get("kind", "other")}
            try:
                allowed, note = await self.ask(action, summary_of(tool_call), details)
            except Exception as e:  # the hub may be restarting: refuse rather than end the run
                logger.warning("asking the owner about %s failed: %s", action, e)
                return False
            if note:
                self._notes.append(f"{action}: {note}")
            return allowed
        return False

    async def _request(self, message: dict[str, Any]) -> Any:
        if message.get("method") != "session/request_permission":
            raise LookupError(message.get("method"))  # no fs or terminal was advertised
        params = message.get("params", {})
        options = params.get("options") or []
        allowed = await self.decide(params.get("toolCall") or {})
        # never pick an always option: lasting grants are the owner's call on the hub
        wanted = "allow_once" if allowed else "reject_once"
        picked = next((o for o in options if o.get("kind") == wanted), None)
        if picked is None and not allowed:
            picked = next((o for o in options if str(o.get("kind", "")).startswith("reject")), None)
        if picked is None:
            return {"outcome": {"outcome": "cancelled"}}
        return {"outcome": {"outcome": "selected", "optionId": picked["optionId"]}}

    async def run(self, prompt: str, session_id: str | None = None, extra_tools: Any = ()) -> RunResult:
        process: Process | None = None
        chunks: list[str] = []
        try:
            with anyio.fail_after(self.timeout_seconds):
                process = await anyio.open_process(
                    self.command,
                    cwd=self.workdir,
                    start_new_session=True,
                    stderr=None,
                    env={**os.environ, "A2A_WORKER": "1", "PWD": str(self.workdir)},
                )
                peer = _Peer(process, self._request)
                async with anyio.create_task_group() as tg:
                    tg.start_soon(peer.read, tg)
                    result = await self._converse(peer, prompt, session_id, chunks)
                    tg.cancel_scope.cancel()
        except TimeoutError:
            return RunResult(f"the ACP agent timed out after {self.timeout_seconds:.0f}s", session_id, True)
        except (RuntimeError, OSError, KeyError) as e:
            return RunResult(f"the ACP agent failed: {e}", session_id, True)
        except ExceptionGroup as group:  # raised inside the reader's task group
            found: BaseException | None = group.subgroup((RuntimeError, OSError, KeyError))
            if found is None:
                raise
            while isinstance(found, BaseExceptionGroup):
                found = found.exceptions[0]
            return RunResult(f"the ACP agent failed: {found}", session_id, True)
        finally:
            _kill(process)
        return result

    async def _configure(self, peer: _Peer, session_id: str, state: dict[str, Any]) -> None:
        """Switches to `mode` and `model` when the agent offers them; an agent without modes keeps its own."""
        modes = state.get("modes") or {}
        offered = {m.get("id") for m in modes.get("availableModes") or []}
        if self.mode and self.mode in offered and modes.get("currentModeId") != self.mode:
            await peer.call("session/set_mode", {"sessionId": session_id, "modeId": self.mode})
        for option in state.get("configOptions") or []:
            values = {o.get("value") for o in option.get("options") or []}
            if self.model and option.get("id") == "model" and self.model in values:
                await peer.call(
                    "session/set_config_option",
                    {"sessionId": session_id, "configId": "model", "value": self.model},
                )

    async def _converse(
        self, peer: _Peer, prompt: str, session_id: str | None, chunks: list[str]
    ) -> RunResult:
        hello = await peer.call(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "clientCapabilities": {
                    "fs": {"readTextFile": False, "writeTextFile": False},
                    "terminal": False,
                },
                "clientInfo": {"name": "a2a-worker", "version": "1"},
            },
        )
        if not isinstance(hello, dict):
            raise RuntimeError("initialize: no answer")
        where = {"cwd": str(self.workdir.resolve()), "mcpServers": []}
        loads = bool((hello.get("agentCapabilities") or {}).get("loadSession"))
        state: Any = None
        if session_id and loads:
            try:
                state = await peer.call("session/load", {"sessionId": session_id, **where})
            except RuntimeError:
                session_id = None  # gone on the agent's side: start over
        if not (session_id and loads):
            state = await peer.call("session/new", where)
            session_id = str(state["sessionId"])
        await self._configure(peer, session_id, state if isinstance(state, dict) else {})

        def collect(update: dict[str, Any]) -> None:
            content = update.get("content") or {}
            if update.get("sessionUpdate") == "agent_message_chunk" and content.get("type") == "text":
                chunks.append(str(content.get("text", "")))

        peer.on_update = collect  # only after load, so replayed history stays out of the answer
        self._notes.clear()
        done = await peer.call(
            "session/prompt", {"sessionId": session_id, "prompt": [{"type": "text", "text": prompt}]}
        )
        if not isinstance(done, dict):
            raise RuntimeError("the agent exited before it answered")
        if self._notes:  # a permission answer has no room for words, so they follow as the next turn
            notes = "; ".join(self._notes)
            chunks.append("\n\n")
            done = await peer.call(
                "session/prompt",
                {
                    "sessionId": session_id,
                    "prompt": [
                        {"type": "text", "text": f"Notes from the owner on your permission requests: {notes}"}
                    ],
                },
            )
            if not isinstance(done, dict):
                raise RuntimeError("the agent exited before it answered the owner's notes")
        stop = str(done.get("stopReason", ""))
        text = "".join(chunks)[-self.max_output_bytes :]
        failed = stop in ("refusal", "cancelled") or not text
        return RunResult(text or f"the ACP agent stopped: {stop or 'no answer'}", session_id, failed)
