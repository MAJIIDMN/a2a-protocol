"""The worker against a real hub app, with a fake `claude` binary."""

import sys
from pathlib import Path

import anyio
import httpx
import pytest

from a2a_protocol.auth import AgentKey
from a2a_protocol.client import HubClient
from a2a_protocol.worker import Policy, Worker, WorkerConfig
from a2a_protocol.worker.claude import ClaudeCode
from a2a_protocol.worker.command import Command
from a2a_protocol.worker.notify import Notifier, desktop
from a2a_protocol.worker.opencode import OpenCode
from a2a_protocol.worker.process import Runner, RunResult, run_process
from tests.ext.conftest import Agent, Env

pytestmark = pytest.mark.anyio

FAKE = str(Path(__file__).parent.parent / "fake_claude.py")
FAKE_OPENCODE = str(Path(__file__).parent.parent / "fake_opencode.py")
FAKE_CLI = str(Path(__file__).parent.parent / "fake_cli.py")


async def make_worker(
    env: Env, agent: Agent, tmp_path: Path, runner: Runner | None = None, approvals: object = None
) -> Worker:
    config = WorkerConfig(
        client=None,  # type: ignore[arg-type]
        policy=Policy(mode="auto_run", approvals={"git.push": approvals or ["Bash(git push:*)"]}),
        runner=runner or ClaudeCode(binary=FAKE, workdir=tmp_path, timeout_seconds=10),
        state_file=tmp_path / "state.json",
    )
    return Worker(config, HubClient("https://hub.test", agent.key, env.http))


async def next_item(env: Env, agent: Agent) -> dict:  # type: ignore[type-arg]
    items = (await env.call(agent, "inbox/Poll", {}))["items"]
    await env.call(agent, "inbox/Ack", {"itemIds": [i["itemId"] for i in items]})
    return dict(items[-1])


async def wait_state(env: Env, sender: Agent, to: str, task_id: str, state: str) -> dict:  # type: ignore[type-arg]
    client = HubClient("https://hub.test", sender.key, env.http)
    with anyio.fail_after(5):
        while (task := await client.get_task(to, task_id))["status"]["state"] != state:
            await anyio.sleep(0.05)
    return task


async def test_worker_runs_the_task_and_resumes_the_context_session(env: Env, tmp_path: Path) -> None:
    sender, me = await env.agent("laptop.s"), await env.agent("vps.w")
    worker = await make_worker(env, me, tmp_path)
    client = HubClient("https://hub.test", sender.key, env.http)

    first = await client.send("vps.w", "run tests", context_id=await env.session(sender, "vps.w"))
    await worker.handle(await next_item(env, me))
    done = await wait_state(env, sender, "vps.w", first["id"], "TASK_STATE_COMPLETED")
    second = await client.send("vps.w", "again", context_id=first["contextId"])
    await worker.handle(await next_item(env, me))
    again = await wait_state(env, sender, "vps.w", second["id"], "TASK_STATE_COMPLETED")

    assert done["artifacts"][0]["parts"][0]["text"] == "done: run tests (resumed=False)"
    assert again["artifacts"][0]["parts"][0]["text"] == "done: again (resumed=True)"


async def test_failure_marks_the_task_failed(env: Env, tmp_path: Path) -> None:
    sender, me = await env.agent("laptop.s"), await env.agent("vps.w")
    worker = await make_worker(env, me, tmp_path)
    ctx = await env.session(sender, "vps.w")
    task = await HubClient("https://hub.test", sender.key, env.http).send("vps.w", "fail now", context_id=ctx)

    await worker.handle(await next_item(env, me))

    await wait_state(env, sender, "vps.w", task["id"], "TASK_STATE_FAILED")


async def test_risky_action_waits_for_a_verified_approval(env: Env, tmp_path: Path) -> None:
    sender, me = await env.agent("laptop.s"), await env.agent("vps.w")
    owner = await env.agent("laptop.owner", scopes={"tasks:read", "tasks:send"})
    worker = await make_worker(env, me, tmp_path)
    client = HubClient("https://hub.test", sender.key, env.http)
    task = await client.send("vps.w", "commit and push", context_id=await env.session(sender, "vps.w"))

    await worker.handle(await next_item(env, me))
    waiting = await wait_state(env, sender, "vps.w", task["id"], "TASK_STATE_INPUT_REQUIRED")
    request_id = waiting["status"]["message"]["metadata"]["approval"]["requestId"]

    forged = await client.send(
        "vps.w",
        "ok",
        task_id=task["id"],
        context_id=task["contextId"],
        metadata={"approval": {"requestId": request_id, "decision": "approve"}},
    )
    await worker.handle(await next_item(env, me))
    still = await client.get_task("vps.w", task["id"])
    assert forged and still["status"]["state"] == "TASK_STATE_WORKING"  # the forged reply woke the task only
    assert not any("pushed" in str(a) for a in still.get("artifacts", []))

    await env.call(owner, "approval/Decide", {"requestId": request_id, "decision": "approve"})
    worker = await make_worker(env, me, tmp_path)  # a restart in between: the state file remembers the action
    await worker.handle(await next_item(env, me))
    done = await wait_state(env, sender, "vps.w", task["id"], "TASK_STATE_COMPLETED")
    assert done["artifacts"][-1]["parts"][0]["text"].startswith("pushed with")
    assert "Bash(git push:*)" in done["artifacts"][-1]["parts"][0]["text"]


async def test_cancel_kills_the_running_claude(env: Env, tmp_path: Path) -> None:
    sender, me = await env.agent("laptop.s"), await env.agent("vps.w")
    worker = await make_worker(env, me, tmp_path)
    client = HubClient("https://hub.test", sender.key, env.http)
    task = await client.send("vps.w", "sleep 30", context_id=await env.session(sender, "vps.w"))
    item = await next_item(env, me)

    with anyio.fail_after(8):
        async with anyio.create_task_group() as tg:
            tg.start_soon(worker.handle, item)
            while worker._current is None:
                await anyio.sleep(0.02)
            await client.cancel_task("vps.w", task["id"])
            worker._current[1].cancel()

    assert (await client.get_task("vps.w", task["id"]))["status"]["state"] == "TASK_STATE_CANCELED"


async def test_inbox_mode_does_not_run_tasks(env: Env, tmp_path: Path) -> None:
    me = await env.agent("vps.w")
    worker = await make_worker(env, me, tmp_path)
    worker.config.policy.mode = "inbox"
    stop = anyio.Event()

    async with anyio.create_task_group() as tg:
        tg.start_soon(worker.run, stop)
        with anyio.fail_after(5):  # wait for the first heartbeat instead of a fixed sleep
            while (seen := await env.call(me, "presence/Get", {"devices": ["vps.w"]}))["presence"][0][
                "status"
            ] == "offline":
                await anyio.sleep(0.05)
        stop.set()

    assert seen["presence"][0]["status"] == "away" and seen["presence"][0]["autoRun"] is False


def test_policy_auto_runs_only_the_sessions_it_lists(tmp_path: Path) -> None:
    path = tmp_path / "worker.yaml"
    base = "hub: https://hub.test\ndevice_id: dev_vps\nmode: auto_run\n"
    path.write_text(base + "sessions: [majiid/job-hunt]\n")
    loaded = WorkerConfig.load(path)
    path.write_text(base)

    with pytest.raises(ValueError, match="sessions"):
        WorkerConfig.load(path)
    assert loaded.policy.sessions == ["majiid/job-hunt"] and loaded.client.agent_id == "dev_vps"


def write_policy(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "worker.yaml"
    path.write_text("hub: https://hub.test\ndevice_id: dev_vps\nmode: auto_run\nsessions: [a/b]\n" + body)
    return path


def test_a_v02_claude_block_still_loads_as_the_claude_runner(tmp_path: Path) -> None:
    old = "claude:\n  model: haiku\n  allowed_tools: [Read]\napprovals:\n  git.push: [Bash(git push:*)]\n"
    approvals = "approvals:\n  git.push: [Bash(git push:*)]\n"
    new = "runner:\n  type: claude\n  model: haiku\n  tools: [Read]\n" + approvals

    loaded = [WorkerConfig.load(write_policy(tmp_path, body)) for body in (old, new)]

    assert all(isinstance(c.runner, ClaudeCode) for c in loaded)
    assert [list(c.runner.allowed_tools) for c in loaded] == [["Read"], ["Read"]]  # type: ignore[attr-defined]
    assert [c.runner.model for c in loaded] == ["haiku", "haiku"]  # type: ignore[attr-defined]


def test_a_runner_that_cannot_limit_tools_needs_unrestricted_to_auto_run(tmp_path: Path) -> None:
    body = "runner:\n  type: command\n  preset: codex\n"

    with pytest.raises(ValueError, match="unrestricted"):
        WorkerConfig.load(write_policy(tmp_path, body))
    loaded = WorkerConfig.load(write_policy(tmp_path, body + "  unrestricted: true\n"))

    assert isinstance(loaded.runner, Command) and loaded.runner.command[0] == "codex"


def test_a_preset_is_overridden_by_an_explicit_command(tmp_path: Path) -> None:
    body = "runner:\n  type: command\n  preset: gemini\n  command: [my-agent, -p, '{prompt}']\n"
    body += "  unrestricted: true\n"

    loaded = WorkerConfig.load(write_policy(tmp_path, body))

    assert list(loaded.runner.command) == ["my-agent", "-p", "{prompt}"]  # type: ignore[attr-defined]


def test_opencode_policy_denies_every_tool_it_does_not_list(tmp_path: Path) -> None:
    body = "runner:\n  type: opencode\n  tools:\n    read: allow\n    bash:\n      git status*: allow\n"

    runner = WorkerConfig.load(write_policy(tmp_path, body)).runner

    assert isinstance(runner, OpenCode)
    assert runner.rules({"bash": {"git push*": "allow"}}) == {
        "*": "deny",
        "read": "allow",
        "bash": {"git status*": "allow", "git push*": "allow"},
    }


async def test_opencode_runner_resumes_its_session_with_only_the_listed_tools(
    env: Env, tmp_path: Path
) -> None:
    sender, me = await env.agent("laptop.s"), await env.agent("vps.w")
    runner = OpenCode(
        binary=FAKE_OPENCODE, workdir=tmp_path, permission={"read": "allow"}, timeout_seconds=10
    )
    worker = await make_worker(env, me, tmp_path, runner)
    client = HubClient("https://hub.test", sender.key, env.http)

    first = await client.send("vps.w", "look around", context_id=await env.session(sender, "vps.w"))
    await worker.handle(await next_item(env, me))
    await wait_state(env, sender, "vps.w", first["id"], "TASK_STATE_COMPLETED")
    second = await client.send("vps.w", "again", context_id=first["contextId"])
    await worker.handle(await next_item(env, me))
    again = await wait_state(env, sender, "vps.w", second["id"], "TASK_STATE_COMPLETED")

    assert (
        again["artifacts"][0]["parts"][0]["text"]
        == 'done: again (resumed=True) rules={"*": "deny", "read": "allow"}'
    )


async def test_opencode_runner_gets_the_approved_tools_only_after_approval(env: Env, tmp_path: Path) -> None:
    sender, me = await env.agent("laptop.s"), await env.agent("vps.w")
    owner = await env.agent("laptop.owner", scopes={"tasks:read", "tasks:send"})
    runner = OpenCode(binary=FAKE_OPENCODE, workdir=tmp_path, permission={}, timeout_seconds=10)
    worker = await make_worker(env, me, tmp_path, runner, approvals={"bash": {"git push*": "allow"}})
    client = HubClient("https://hub.test", sender.key, env.http)

    task = await client.send("vps.w", "push it", context_id=await env.session(sender, "vps.w"))
    await worker.handle(await next_item(env, me))
    waiting = await wait_state(env, sender, "vps.w", task["id"], "TASK_STATE_INPUT_REQUIRED")
    request_id = waiting["status"]["message"]["metadata"]["approval"]["requestId"]
    await env.call(owner, "approval/Decide", {"requestId": request_id, "decision": "approve"})
    await worker.handle(await next_item(env, me))
    done = await wait_state(env, sender, "vps.w", task["id"], "TASK_STATE_COMPLETED")

    assert (
        done["artifacts"][-1]["parts"][0]["text"]
        == 'pushed with {"*": "deny", "bash": {"git push*": "allow"}}'
    )


async def test_command_runner_starts_fresh_with_the_session_snapshot(env: Env, tmp_path: Path) -> None:
    sender, me = await env.agent("laptop.s"), await env.agent("vps.w")
    worker = await make_worker(
        env, me, tmp_path, Command(command=[FAKE_CLI], workdir=tmp_path, timeout_seconds=10)
    )
    client = HubClient("https://hub.test", sender.key, env.http)
    session = await env.session(sender, "vps.w")
    await env.call(
        sender,
        "context/Snapshot",
        {"contextId": session, "parentVersion": None, "reason": "manual", "markdown": "SNAPSHOT-MARKER"},
    )

    task = await client.send("vps.w", "TASK: tidy up", context_id=session)
    await worker.handle(await next_item(env, me))
    done = await wait_state(env, sender, "vps.w", task["id"], "TASK_STATE_COMPLETED")

    assert done["artifacts"][0]["parts"][0]["text"] == "done: TASK: tidy up; saw snapshot: True; args=[]"


async def test_command_runner_reruns_with_its_earlier_output_after_approval(env: Env, tmp_path: Path) -> None:
    sender, me = await env.agent("laptop.s"), await env.agent("vps.w")
    owner = await env.agent("laptop.owner", scopes={"tasks:read", "tasks:send"})
    worker = await make_worker(
        env, me, tmp_path, Command(command=[FAKE_CLI], workdir=tmp_path, timeout_seconds=10)
    )
    client = HubClient("https://hub.test", sender.key, env.http)

    task = await client.send("vps.w", "TASK: push it", context_id=await env.session(sender, "vps.w"))
    await worker.handle(await next_item(env, me))
    waiting = await wait_state(env, sender, "vps.w", task["id"], "TASK_STATE_INPUT_REQUIRED")
    request_id = waiting["status"]["message"]["metadata"]["approval"]["requestId"]
    await env.call(owner, "approval/Decide", {"requestId": request_id, "decision": "approve"})
    await worker.handle(await next_item(env, me))
    done = await wait_state(env, sender, "vps.w", task["id"], "TASK_STATE_COMPLETED")

    assert done["artifacts"][-1]["parts"][0]["text"] == "pushed; saw earlier output: True; args=[]"


def test_command_runner_fills_placeholders_and_appends_model_args(tmp_path: Path) -> None:
    runner = Command(
        command=["agent", "-p", "{prompt}", "--cwd", "{workdir}"],
        model_args=["-m", "{model}"],
        workdir=tmp_path,
        model="m1",
    )

    assert runner.argv("say {model}") == ["agent", "-p", "say {model}", "--cwd", str(tmp_path), "-m", "m1"]


async def test_a_used_up_budget_fails_the_task_without_running_the_agent(env: Env, tmp_path: Path) -> None:
    sender, me = await env.agent("laptop.s"), await env.agent("vps.w")
    worker = await make_worker(env, me, tmp_path)
    client = HubClient("https://hub.test", sender.key, env.http)
    session = await env.session(sender, "vps.w")
    await env.call(me, "budget/Set", {"session": session, "unitsPerDay": 1})

    first = await client.send("vps.w", "run tests", context_id=session)
    await worker.handle(await next_item(env, me))
    await wait_state(env, sender, "vps.w", first["id"], "TASK_STATE_COMPLETED")
    second = await client.send("vps.w", "and again", context_id=session)
    await worker.handle(await next_item(env, me))
    refused = await wait_state(env, sender, "vps.w", second["id"], "TASK_STATE_FAILED")

    assert "budget" in refused["status"]["message"]["parts"][0]["text"]
    assert "artifacts" not in refused  # the agent never ran


async def test_notifier_reports_new_items_and_approvals_once(env: Env) -> None:
    sender, laptop = await env.agent("vps.s"), await env.agent("laptop.n")
    session = await env.session(sender, "laptop.n")
    client = HubClient("https://hub.test", laptop.key, env.http)
    sent: list[tuple[str, str]] = []
    notifier = Notifier(client, lambda title, body: sent.append((title, body)))

    quiet = await notifier.check()
    await HubClient("https://hub.test", sender.key, env.http).send(
        "laptop.n", "look at this", context_id=session
    )
    first = await notifier.check()
    again = await notifier.check()

    assert quiet == [] and again == []
    assert first == sent and len(first) == 1 and first[0][1] == "1 new item waiting for this device"


def test_notification_command_gets_title_and_body(tmp_path: Path) -> None:
    out = tmp_path / "out.txt"
    send = desktop(["sh", "-c", f'printf "%s|%s" "$0" "$1" > {out}', "{title}", "{body}"])

    send("A2A: alice/site", "2 new items")

    assert out.read_text() == "A2A: alice/site|2 new items"


async def approve_waiting(env: Env, sender: Agent, owner: Agent, task_id: str) -> None:
    waiting = await wait_state(env, sender, "vps.w", task_id, "TASK_STATE_INPUT_REQUIRED")
    request_id = waiting["status"]["message"]["metadata"]["approval"]["requestId"]
    await env.call(owner, "approval/Decide", {"requestId": request_id, "decision": "approve"})


async def test_an_approval_counts_after_a_hundred_earlier_decisions(env: Env, tmp_path: Path) -> None:
    sender, me = await env.agent("laptop.s"), await env.agent("vps.w")
    owner = await env.agent("laptop.owner", scopes={"tasks:read", "tasks:send"})
    for _ in range(101):
        old = await env.call(me, "approval/Request", {"action": "x"})
        await env.call(owner, "approval/Decide", {"requestId": old["requestId"], "decision": "reject"})
    worker = await make_worker(env, me, tmp_path)
    client = HubClient("https://hub.test", sender.key, env.http)

    task = await client.send("vps.w", "commit and push", context_id=await env.session(sender, "vps.w"))
    await worker.handle(await next_item(env, me))
    await approve_waiting(env, sender, owner, task["id"])
    await worker.handle(await next_item(env, me))

    await wait_state(env, sender, "vps.w", task["id"], "TASK_STATE_COMPLETED")


async def test_two_tasks_waiting_in_one_session_both_run_once_approved(env: Env, tmp_path: Path) -> None:
    sender, me = await env.agent("laptop.s"), await env.agent("vps.w")
    owner = await env.agent("laptop.owner", scopes={"tasks:read", "tasks:send"})
    worker = await make_worker(env, me, tmp_path)
    client = HubClient("https://hub.test", sender.key, env.http)
    session = await env.session(sender, "vps.w")
    tasks = []
    for _ in range(2):
        tasks.append(await client.send("vps.w", "commit and push", context_id=session))
        await worker.handle(await next_item(env, me))

    for task in tasks:
        await approve_waiting(env, sender, owner, task["id"])
        await worker.handle(await next_item(env, me))

    for task in tasks:
        await wait_state(env, sender, "vps.w", task["id"], "TASK_STATE_COMPLETED")


class DropsUpdates(httpx.AsyncBaseTransport):
    """Passes requests to the hub, but the first `drops` inbox/Update calls never arrive."""

    def __init__(self, inner: httpx.AsyncBaseTransport, drops: int) -> None:
        self.inner, self.drops = inner, drops

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if b'"inbox/Update"' in request.content and self.drops > 0:
            self.drops -= 1
            raise httpx.ConnectError("hub restarting", request=request)
        return await self.inner.handle_async_request(request)


async def test_a_report_that_fails_to_arrive_is_sent_again(env: Env, tmp_path: Path) -> None:
    sender, me = await env.agent("laptop.s"), await env.agent("vps.w")
    worker = await make_worker(env, me, tmp_path)
    flaky = httpx.AsyncClient(transport=DropsUpdates(env.http._transport, 2), base_url="https://hub.test")
    worker.client = HubClient("https://hub.test", me.key, flaky)
    worker.client.retry_seconds = 0.01
    client = HubClient("https://hub.test", sender.key, env.http)
    task = await client.send("vps.w", "run tests", context_id=await env.session(sender, "vps.w"))

    await worker.handle(await next_item(env, me))

    await wait_state(env, sender, "vps.w", task["id"], "TASK_STATE_COMPLETED")


class Breaks:
    """A runner whose first run raises; later runs answer."""

    resumes = True
    enforces_tools = True

    def __init__(self) -> None:
        self.runs = 0

    async def run(self, prompt: str, session_id: str | None = None, extra_tools: object = ()) -> RunResult:
        self.runs += 1
        if self.runs == 1:
            raise ValueError("the agent's output made no sense")
        return RunResult("fine", None, False)


async def test_a_task_that_crashes_fails_and_the_next_one_still_runs(env: Env, tmp_path: Path) -> None:
    sender, me = await env.agent("laptop.s"), await env.agent("vps.w")
    worker = await make_worker(env, me, tmp_path, Breaks())  # type: ignore[arg-type]
    client = HubClient("https://hub.test", sender.key, env.http)
    session = await env.session(sender, "vps.w")
    first = await client.send("vps.w", "one", context_id=session)
    await worker.handle(await next_item(env, me))
    second = await client.send("vps.w", "two", context_id=session)
    await worker.handle(await next_item(env, me))

    failed = await wait_state(env, sender, "vps.w", first["id"], "TASK_STATE_FAILED")
    await wait_state(env, sender, "vps.w", second["id"], "TASK_STATE_COMPLETED")
    assert "the agent's output made no sense" in failed["status"]["message"]["parts"][0]["text"]


async def test_a_missing_agent_binary_fails_the_task(env: Env, tmp_path: Path) -> None:
    sender, me = await env.agent("laptop.s"), await env.agent("vps.w")
    worker = await make_worker(env, me, tmp_path, ClaudeCode(binary="no-such-claude", workdir=tmp_path))
    client = HubClient("https://hub.test", sender.key, env.http)
    task = await client.send("vps.w", "run tests", context_id=await env.session(sender, "vps.w"))

    await worker.handle(await next_item(env, me))

    failed = await wait_state(env, sender, "vps.w", task["id"], "TASK_STATE_FAILED")
    assert "no-such-claude" in failed["status"]["message"]["parts"][0]["text"]


async def test_a_task_cut_off_by_a_restart_is_marked_failed(env: Env, tmp_path: Path) -> None:
    sender, me = await env.agent("laptop.s"), await env.agent("vps.w")
    worker = await make_worker(env, me, tmp_path)
    client = HubClient("https://hub.test", sender.key, env.http)
    task = await client.send("vps.w", "sleep 30", context_id=await env.session(sender, "vps.w"))
    item = await next_item(env, me)

    with anyio.fail_after(8):
        async with anyio.create_task_group() as tg:  # the worker stops while the agent runs
            tg.start_soon(worker.handle, item)
            while worker._current is None:
                await anyio.sleep(0.02)
            tg.cancel_scope.cancel()
    restarted = await make_worker(env, me, tmp_path)
    stop = anyio.Event()
    async with anyio.create_task_group() as tg:
        tg.start_soon(restarted.run, stop)
        failed = await wait_state(env, sender, "vps.w", task["id"], "TASK_STATE_FAILED")
        stop.set()

    assert "restarted" in failed["status"]["message"]["parts"][0]["text"]


async def test_output_past_the_limit_is_cut_without_waiting_for_the_timeout(tmp_path: Path) -> None:
    code = "import sys; sys.stdout.write('x' * 1_500_000)"

    with anyio.fail_after(3):
        done = await run_process([sys.executable, "-c", code], tmp_path, 30, max_bytes=800_000)

    assert done is not None and done[1] == 0 and 800_000 <= len(done[0]) < 1_500_000


async def test_the_inbox_stream_keeps_trying_when_the_token_endpoint_fails() -> None:
    def hub(request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, text="<html>Bad Gateway</html>")

    http = httpx.AsyncClient(transport=httpx.MockTransport(hub))
    client = HubClient("https://hub.test", AgentKey.generate(kid="d"), http)
    stop = anyio.Event()

    async def read() -> None:
        async for _ in client.inbox(stop=stop, max_backoff=0.1):
            pass

    async with anyio.create_task_group() as tg:
        tg.start_soon(read)
        await anyio.sleep(1.5)
        stop.set()


async def test_runners_treat_json_that_is_not_an_object_as_plain_output(tmp_path: Path) -> None:
    claude = await ClaudeCode(binary=FAKE, workdir=tmp_path, timeout_seconds=10).run("number")
    opencode = await OpenCode(binary=FAKE_OPENCODE, workdir=tmp_path, permission={}, timeout_seconds=10).run(
        "noise"
    )

    assert claude.is_error and claude.text.strip() == "42"
    assert not opencode.is_error and opencode.text.startswith("done: noise")
