"""Unattended worker for one device: takes inbox items, runs a coding agent under a policy, reports back.

Concurrency is one task at a time. A sender cannot switch a worker to auto-run; only its policy file can,
and only for the sessions it lists. Items in other sessions stay in the inbox for a person.
Actions outside the allowed tools pause the task for approval, and run only once a human approves.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import anyio
import yaml

from a2a_protocol.cli.permission import ask_phone
from a2a_protocol.client import ClientConfig, HubClient, HubError
from a2a_protocol.worker.acp import DEFAULT_TOOLS as DEFAULT_ACP
from a2a_protocol.worker.acp import Acp
from a2a_protocol.worker.claude import ClaudeCode
from a2a_protocol.worker.command import PRESETS, Command
from a2a_protocol.worker.notify import Notifier, default_command, desktop
from a2a_protocol.worker.opencode import OpenCode
from a2a_protocol.worker.process import Runner, RunResult

logger = logging.getLogger(__name__)

APPROVAL_LINE = re.compile(r"^APPROVAL-REQUEST\s+(\{.*\})\s*$", re.MULTILINE)
DEFAULT_TOOLS = ("Read", "Grep", "Glob", "Bash(git status:*)", "Bash(git diff:*)", "Bash(git log:*)")


@dataclass
class Policy:
    """What the worker may do without a human. Loaded from the agent's YAML file, never from messages."""

    mode: str = "inbox"
    sessions: list[str] = field(default_factory=list)
    """Sessions (names or IDs) whose tasks run without a person; empty means none."""
    approvals: dict[str, Any] = field(default_factory=dict)
    """Action name, for example git.push, to the extra tools a run gets once that action is approved, in
    the runner's own format."""
    unrestricted: bool = False
    """Lets a runner that cannot limit tools auto-run anyway."""
    notify: bool = False
    """Desktop notifications for items and approvals that wait for a person."""
    notify_command: list[str] | None = None
    """The notification command, with {title} and {body}; default notify-send or osascript."""

    @property
    def auto_run(self) -> bool:
        return self.mode == "auto_run"


@dataclass
class WorkerConfig:
    client: ClientConfig
    policy: Policy
    runner: Runner
    state_file: Path
    heartbeat_seconds: float = 60
    approval_seconds: float = 600
    """How long an ACP agent's permission prompt waits for the owner before it is refused."""

    def __post_init__(self) -> None:
        if isinstance(self.runner, Acp):
            self.runner.approvals = list(self.policy.approvals)

    @classmethod
    def load(cls, path: Path) -> WorkerConfig:
        data = yaml.safe_load(path.read_text())
        # v0.2 policies have a `claude:` block with `allowed_tools`; it is the claude runner.
        spec = dict(data.get("runner") or {"type": "claude", **data.get("claude", {})})
        if "allowed_tools" in spec:
            spec.setdefault("tools", spec.pop("allowed_tools"))
        policy = Policy(
            mode=str(data.get("mode", "inbox")),
            sessions=[str(s) for s in data.get("sessions") or []],
            approvals={
                str(k): [v] if isinstance(v, str) else v for k, v in data.get("approvals", {}).items()
            },
            unrestricted=bool(spec.get("unrestricted", False)),
            notify=bool(data.get("notify", False)),
            notify_command=[str(a) for a in data["notify_command"]] if data.get("notify_command") else None,
        )
        if policy.mode not in ("inbox", "auto_run"):
            raise ValueError("mode must be inbox or auto_run")
        if policy.auto_run and not policy.sessions:
            raise ValueError("auto_run needs the sessions it may run")
        runner = build_runner(spec, Path(str(data.get("workdir", "."))).expanduser())
        if policy.auto_run and not runner.enforces_tools:
            if not policy.unrestricted:
                raise ValueError(
                    f"runner {spec.get('type')} cannot limit the agent's tools; "
                    "set runner.unrestricted: true to auto-run it anyway"
                )
            logger.warning("runner %s auto-runs without tool limits (runner.unrestricted)", spec.get("type"))
        agent_id = str(data["device_id"])
        return cls(
            client=ClientConfig(
                hub=str(data["hub"]).rstrip("/"),
                agent_id=agent_id,
                key_file=Path(str(data.get("key_file", "~/.a2a/device.pem"))).expanduser(),
            ),
            policy=policy,
            runner=runner,
            state_file=Path(str(data.get("state_file", f"~/.a2a/state/{agent_id}.json"))).expanduser(),
            heartbeat_seconds=float(data.get("heartbeat_seconds", 60)),
        )


def build_runner(spec: dict[str, Any], workdir: Path) -> Runner:
    """A runner from a policy's `runner:` block."""
    kind = str(spec.get("type", "claude"))
    common: dict[str, Any] = {
        "workdir": workdir,
        "model": spec.get("model"),
        "timeout_seconds": float(spec.get("timeout_seconds", 1800)),
    }
    if kind == "claude":
        tools = spec.get("tools", DEFAULT_TOOLS)
        return ClaudeCode(binary=str(spec.get("binary", "claude")), allowed_tools=list(tools), **common)
    if kind == "opencode":
        return OpenCode(
            binary=str(spec.get("binary", "opencode")), permission=dict(spec.get("tools") or {}), **common
        )
    if kind == "acp":
        command = spec.get("command")
        if not command:
            raise ValueError("runner type acp needs `command`, such as [opencode, acp]")
        tools = [str(t) for t in spec["tools"]] if spec.get("tools") else list(DEFAULT_ACP)
        mode = spec.get("mode", "default")
        return Acp(command=[str(a) for a in command], tools=tools, mode=mode and str(mode), **common)
    if kind == "command":
        preset = PRESETS.get(str(spec.get("preset", "")), {})
        if spec.get("preset") and not preset:
            raise ValueError(f"unknown preset {spec['preset']}; known: {', '.join(sorted(PRESETS))}")
        command = spec.get("command") or preset.get("command")
        if not command:
            raise ValueError("runner type command needs `command` or `preset`")
        model_args = spec.get("model_args", preset.get("model_args", []))
        return Command(command=[str(a) for a in command], model_args=[str(a) for a in model_args], **common)
    raise ValueError(f"unknown runner type {kind}; use claude, opencode, acp or command")


def instructions(agent_id: str, policy: Policy) -> str:
    actions = ", ".join(sorted(policy.approvals)) or "none"
    return (
        f"\n\n---\nYou are {agent_id}, running unattended for another agent through an A2A hub. "
        "Work only inside the current directory. Never print secrets. "
        f"Actions that need a human's approval: {actions}. If the task needs one of them, do everything else "
        'first, then end your answer with one line: APPROVAL-REQUEST {"action": "<name>", "summary": '
        '"<one sentence>", "details": {...}} and stop.'
    )


class Worker:
    def __init__(self, config: WorkerConfig, client: HubClient) -> None:
        self.config = config
        self.client = client
        self.agent_id = client.agent_id
        self._sessions: dict[str, str] = self._load_state()
        self._seen: deque[str] = deque(maxlen=1000)
        self._current: tuple[str, anyio.CancelScope] | None = None
        self._queue_send, self._queue_recv = anyio.create_memory_object_stream[dict[str, Any]](100)
        self._context = ""
        if isinstance(config.runner, Acp):
            config.runner.ask = self._ask_owner

    async def _ask_owner(self, action: str, summary: str, details: dict[str, Any]) -> tuple[bool, str]:
        """An ACP agent's permission prompt for an approval action: the owner answers on the hub."""
        try:
            request = await ask_phone(
                self.client,
                action,
                summary,
                {**details, "agent": "acp"},
                self.config.approval_seconds,
                session=self._context,
                while_away=False,
            )
        except HubError as e:
            logger.warning("approval request for %s failed: %s", action, e)
            return False, ""
        if request is None:
            return False, ""
        decision = request.get("decision") or {}
        by_grant = str(decision.get("decidedBy", "")).startswith(
            "grt_"
        )  # its note is the hub's, not the owner's
        return request["state"] == "approved", "" if by_grant else str(decision.get("note") or "")

    def _load_state(self) -> dict[str, str]:
        try:
            return dict(json.loads(self.config.state_file.read_text()))
        except (OSError, ValueError):
            return {}

    def _save_state(self) -> None:
        self.config.state_file.parent.mkdir(parents=True, exist_ok=True)
        self.config.state_file.write_text(json.dumps(self._sessions))

    async def heartbeat(self) -> None:
        busy = self._current is not None
        await self.client.call(
            "presence/Heartbeat",
            {
                "status": "busy" if busy else ("online" if self.config.policy.auto_run else "away"),
                "autoRun": self.config.policy.auto_run,
                "activeTasks": int(busy),
                "note": "running a task" if busy else "",
            },
        )

    async def run(self, stop: anyio.Event | None = None) -> None:
        stop = stop or anyio.Event()
        await self._recover()
        async with anyio.create_task_group() as tg:
            tg.start_soon(self._heartbeats, stop)
            if self.config.policy.notify:
                policy = self.config.policy
                skip = (
                    {await self.client.session_id(s) for s in policy.sessions} if policy.auto_run else set()
                )
                send = desktop(policy.notify_command or default_command())
                tg.start_soon(Notifier(self.client, send, skip).run, stop)
            if self.config.policy.auto_run:
                tg.start_soon(self._read_inbox, stop)
                tg.start_soon(self._work, stop)
            await stop.wait()
            tg.cancel_scope.cancel()

    async def _heartbeats(self, stop: anyio.Event) -> None:
        while not stop.is_set():
            try:
                await self.heartbeat()
            except Exception as e:  # the hub may be restarting; keep trying
                logger.warning("heartbeat failed: %s", e)
            with anyio.move_on_after(self.config.heartbeat_seconds):
                await stop.wait()

    async def _read_inbox(self, stop: anyio.Event) -> None:
        sessions = [await self.client.session_id(s) for s in self.config.policy.sessions]
        async for item in self.client.inbox(stop=stop, sessions=sessions):
            if item["itemId"] in self._seen:
                continue
            self._seen.append(item["itemId"])
            acked = await self.client.call("inbox/Ack", {"itemIds": [item["itemId"]], "client": "worker"})
            if not acked["acked"]:
                continue  # another client of this device took it first
            if item["kind"] == "cancel":
                if self._current is not None and self._current[0] == item["taskId"]:
                    self._current[1].cancel()
                continue
            if item["kind"] == "message":
                await self._queue_send.send(item)

    async def _recover(self) -> None:
        """Fails the task a stopped worker left running; its item was acked, so nobody else takes it."""
        task_id = self._sessions.pop("current", None)
        if task_id:
            await self._fail(task_id, "The worker restarted while it ran this task. Send it again.")
            self._save_state()

    async def _fail(self, task_id: str, text: str) -> None:
        message = {"messageId": uuid.uuid4().hex, "role": "ROLE_AGENT", "parts": [{"text": text}]}
        try:
            await self.client.update(task_id, status={"state": "TASK_STATE_FAILED", "message": message})
        except Exception as e:  # already ended, or the hub is still away
            logger.warning("could not mark task %s failed: %s", task_id, e)

    async def _work(self, stop: anyio.Event) -> None:
        async for item in self._queue_recv:
            try:
                await self.handle(item)
            except Exception as e:  # one broken task must not stop the queue
                logger.exception("task %s broke the worker", item.get("taskId"))
                await self._fail(item["taskId"], f"The worker failed: {e}")
                self._sessions.pop("current", None)
                self._save_state()

    async def handle(self, item: dict[str, Any]) -> None:
        """Runs one message item to an end state, an approval request, or a cancel."""
        task_id, context_id = item["taskId"], item["contextId"]
        self._context = context_id
        message = item.get("message", {})
        decision = message.get("metadata", {}).get("approval")
        text = "\n".join(p["text"] for p in message.get("parts", []) if "text" in p)
        files = [p["url"] for p in message.get("parts", []) if "url" in p]
        runner = self.config.runner
        extra: Any = ()
        if decision is not None:
            # Anyone who can message this agent could fake the metadata, so ask the hub what was decided.
            if not await self._approved(task_id, str(decision.get("requestId", ""))):
                logger.warning("ignoring unverified approval on task %s", task_id)
                return
            action = self._sessions.get(f"{task_id}:action", "")
            extra = self.config.policy.approvals.get(action, [])
            prompt = f"A human approved {action}. Run it now, then finish the task and report the result."
            if not runner.resumes:  # a fresh run needs the task and what it already did
                task = self._sessions.get(f"{task_id}:prompt", "")
                earlier = self._sessions.get(f"{task_id}:output", "")
                prompt = f"{task}\n\nYour earlier output:\n{earlier}\n\n{prompt}"
        else:
            prompt = text + (
                "\n\nAttached files (fetch with your hub token): " + ", ".join(files) if files else ""
            )
            prompt += instructions(self.agent_id, self.config.policy)
            if not runner.resumes:
                prompt = await self._with_snapshot(context_id, prompt)
        try:
            await self.client.update(task_id, status={"state": "TASK_STATE_WORKING"})
        except HubError as e:
            logger.warning("task %s not workable: %s", task_id, e)
            return
        if decision is None and not await self._spend(task_id, context_id):
            return
        scope = anyio.CancelScope()
        self._current = (task_id, scope)
        self._sessions["current"] = task_id  # stays when the worker stops mid-run; see _recover
        self._save_state()
        result: RunResult | None = None
        try:
            await self.heartbeat()
            with scope:
                try:
                    result = await runner.run(prompt, self._sessions.get(context_id), extra)
                except Exception as e:  # a missing binary or a runner bug fails this task only
                    logger.exception("runner failed on task %s", task_id)
                    result = RunResult(f"The agent failed to run: {e}", None, True)
        finally:
            self._current = None
        if result is None:  # canceled; the hub already marked the task
            self._sessions.pop("current", None)
            self._save_state()
            return
        if result.session_id:
            self._sessions[context_id] = result.session_id
            self._save_state()
        await self._report(task_id, context_id, result, approved=decision is not None, prompt=prompt)
        self._sessions.pop("current", None)
        self._save_state()

    async def _spend(self, task_id: str, context_id: str) -> bool:
        """One unit of the device's budget for a run; False, with the task failed, when it is used up."""
        try:
            await self.client.call("budget/Spend", {"session": context_id})
        except HubError as e:
            if e.code != 4300:
                return True  # no budget extension on this hub, or a hiccup: budgets are advisory then
            resets = (e.data or {}).get("resetsAt", "tomorrow")
            text = f"This device's budget for the session is used up for today; it resets at {resets}."
            message = {"messageId": uuid.uuid4().hex, "role": "ROLE_AGENT", "parts": [{"text": text}]}
            await self.client.update(task_id, status={"state": "TASK_STATE_FAILED", "message": message})
            return False
        return True

    async def _with_snapshot(self, context_id: str, prompt: str) -> str:
        try:
            snap = await self.client.call("context/Latest", {"contextId": context_id})
        except HubError:
            return prompt  # no snapshot yet
        notes = snap["parts"][0]["text"]
        return f"Latest notes of this session:\n{notes}\n\n---\n\n{prompt}"

    async def _approved(self, task_id: str, request_id: str) -> bool:
        if not request_id or self._sessions.get(f"{task_id}:request") != request_id:
            return False
        try:
            request = await self.client.call("approval/Get", {"requestId": request_id})
        except HubError:
            return False
        return bool(request["taskId"] == task_id and request["state"] == "approved")

    async def _report(
        self, task_id: str, context_id: str, result: RunResult, approved: bool, prompt: str = ""
    ) -> None:
        match = APPROVAL_LINE.search(result.text)
        if match and not result.is_error and not approved:
            try:
                ask = json.loads(match.group(1))
            except ValueError:
                ask = {}
            action = str(ask.get("action", ""))
            if action in self.config.policy.approvals:
                request_id = uuid.uuid4().hex
                self._sessions[f"{task_id}:action"] = action
                self._sessions[f"{task_id}:request"] = request_id
                if not self.config.runner.resumes:
                    self._sessions[f"{task_id}:prompt"] = prompt
                    self._sessions[f"{task_id}:output"] = result.text
                self._save_state()
                summary = str(ask.get("summary", action))[:500]
                request = {
                    "requestId": request_id,
                    "action": action,
                    "summary": summary,
                    "details": ask.get("details", {}),
                    "risk": "medium",
                    "approvers": ["owner"],
                    "requestedBy": self.agent_id,
                }
                status = {
                    "state": "TASK_STATE_INPUT_REQUIRED",
                    "message": {
                        "messageId": uuid.uuid4().hex,
                        "role": "ROLE_AGENT",
                        "parts": [{"text": f"Approval needed: {summary}"}],
                        "metadata": {"approval": request},
                    },
                }
                await self.client.update(task_id, status=status)
                return
        artifact = {"artifactId": uuid.uuid4().hex, "name": "result", "parts": [{"text": result.text}]}
        await self.client.update(task_id, artifact=artifact)
        state = "TASK_STATE_FAILED" if result.is_error else "TASK_STATE_COMPLETED"
        message = {
            "messageId": uuid.uuid4().hex,
            "role": "ROLE_AGENT",
            "parts": [{"text": result.text[:2000]}],
        }
        await self.client.update(task_id, status={"state": state, "message": message})


async def run_worker(config_path: Path) -> None:
    config = WorkerConfig.load(config_path)
    async with HubClient.from_config(config.client) as client:
        await Worker(config, client).run()
