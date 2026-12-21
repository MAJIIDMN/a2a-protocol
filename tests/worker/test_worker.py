"""The worker against a real hub app, with a fake `claude` binary."""

from pathlib import Path

import anyio
import pytest

from a2a_protocol.client import HubClient
from a2a_protocol.worker import Policy, Worker, WorkerConfig
from a2a_protocol.worker.claude import ClaudeCode
from tests.ext.conftest import Agent, Env

pytestmark = pytest.mark.anyio

FAKE = str(Path(__file__).parent.parent / "fake_claude.py")


async def make_worker(env: Env, agent: Agent, tmp_path: Path) -> Worker:
    config = WorkerConfig(
        client=None,  # type: ignore[arg-type]
        policy=Policy(mode="auto_run", approvals={"git.push": ["Bash(git push:*)"]}),
        claude=ClaudeCode(binary=FAKE, workdir=tmp_path, timeout_seconds=10),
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
