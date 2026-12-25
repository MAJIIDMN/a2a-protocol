"""The ACP runner against a fake ACP agent, inside a worker on a real hub app."""

import sys
from pathlib import Path

import anyio
import httpx
import pytest

from a2a_protocol.client import HubClient
from a2a_protocol.worker import WorkerConfig
from a2a_protocol.worker.acp import Acp, action_of
from tests.ext.conftest import Env
from tests.worker.test_worker import make_worker, next_item, wait_state, write_policy

pytestmark = pytest.mark.anyio

FAKE_ACP = str(Path(__file__).parent.parent / "fake_acp.py")


def acp(tmp_path: Path, tools: tuple[str, ...] = ("file.read", "bash.ls")) -> Acp:
    return Acp(command=[FAKE_ACP], workdir=tmp_path, tools=list(tools), timeout_seconds=10)


async def run_task(
    env: Env,
    tmp_path: Path,
    texts: list[str],
    runner: Acp,
    decision: str = "",
    approvals: tuple[str, ...] = (),
    note: str = "",
) -> list[str]:
    """Sends each text as a task in one session; `decision` answers any approval the owner sees."""
    sender, me = await env.agent("laptop.s"), await env.agent("vps.w")
    owner = await env.agent("laptop.owner", scopes={"tasks:read", "tasks:send"})
    worker = await make_worker(env, me, tmp_path, runner)
    runner.approvals += approvals
    client = HubClient("https://hub.test", sender.key, env.http)
    session = await env.session(sender, "vps.w")
    answers = []
    done = anyio.Event()

    async def owner_answers() -> None:
        # Ends between requests: cancelling it mid-request would cancel the hub's query too
        # (ASGITransport runs the app in this task), and a cancelled aiosqlite query can hang the loop.
        while not done.is_set():
            pending = (await env.call(owner, "approval/List", {"state": "pending"}))["requests"]
            for request in pending:
                await env.call(
                    owner,
                    "approval/Decide",
                    {"requestId": request["requestId"], "decision": decision, "note": note},
                )
            await anyio.sleep(0.05)

    async with anyio.create_task_group() as tg:
        if decision:
            tg.start_soon(owner_answers)
        for text in texts:
            task = await client.send("vps.w", text, context_id=session)
            with anyio.fail_after(10):
                await worker.handle(await next_item(env, me))
            finished = await wait_state(env, sender, "vps.w", task["id"], "TASK_STATE_COMPLETED")
            answers.append(finished["artifacts"][-1]["parts"][0]["text"])
        done.set()
    return answers


async def test_acp_runner_answers_and_resumes_its_session_without_replayed_history(
    env: Env, tmp_path: Path
) -> None:
    answers = await run_task(env, tmp_path, ["hello", "again"], acp(tmp_path))

    assert answers == ["done: hello (session=s1, mode=default)", "done: again (session=s1, mode=default)"]


async def test_json_on_stdout_that_is_not_a_message_is_skipped(env: Env, tmp_path: Path) -> None:
    answers = await run_task(env, tmp_path, ["noise"], acp(tmp_path))

    assert answers == ["done: noise (session=s1, mode=default)"]


async def test_listed_tools_pass_and_unlisted_ones_are_refused(env: Env, tmp_path: Path) -> None:
    answers = await run_task(
        env,
        tmp_path,
        ["run: ls -la", "read: README.md", "run: rm -rf build", "run: ls && rm -rf build"],
        acp(tmp_path, ("file.read", "bash.*ls")),
    )

    assert [a.split(" (")[0] for a in answers] == [
        "done: run: ls -la [yes]",
        "done: read: README.md [yes]",
        "done: run: rm -rf build [no]",
        "done: run: ls && rm -rf build [no]",
    ]


@pytest.mark.parametrize(("decision", "picked"), [("approve", "yes"), ("reject", "no")])
async def test_an_approval_action_waits_for_the_owner(
    env: Env, tmp_path: Path, decision: str, picked: str
) -> None:
    answers = await run_task(env, tmp_path, ["run: git push origin main"], acp(tmp_path), decision)

    assert answers[0].startswith(f"done: run: git push origin main [{picked}]")


async def test_a_chained_command_waits_for_the_owner_when_the_policy_says_so(
    env: Env, tmp_path: Path
) -> None:
    answers = await run_task(
        env, tmp_path, ["run: ls && make"], acp(tmp_path), "approve", ("shell.compound.*",)
    )

    assert answers[0].startswith("done: run: ls && make [yes]")


async def test_the_owners_note_reaches_the_agent_after_its_turn(env: Env, tmp_path: Path) -> None:
    answers = await run_task(
        env, tmp_path, ["run: git push origin main"], acp(tmp_path), "reject", note="push to staging"
    )

    assert "[no]" in answers[0]
    assert "done: Notes from the owner on your permission requests: git.push: push to staging" in answers[0]


def test_tool_calls_map_to_the_actions_grants_use() -> None:
    assert action_of({"kind": "execute", "rawInput": {"command": "git push origin main"}}) == "git.push"
    assert action_of({"kind": "execute", "rawInput": {"command": ["npm", "test"]}}) == "bash.npm"
    wrapped = {"kind": "execute", "rawInput": {"command": ["bash", "-lc", "ls"]}}
    assert action_of(wrapped).startswith("shell.compound.")
    assert action_of({"kind": "edit", "title": "Edit a.py"}) == "file.write"
    assert action_of({"kind": "read"}) == "file.read"
    assert action_of({"kind": "fetch"}) == "web.fetch"
    assert action_of({"kind": "other", "title": "mcp__github__create_pr"}) == "mcp.github.create_pr"


def test_a_policy_with_an_acp_runner_loads_its_command_and_approvals(tmp_path: Path) -> None:
    path = write_policy(
        tmp_path,
        "runner:\n  type: acp\n  command: [opencode, acp]\n  tools: [file.read, 'git.*']\n"
        "approvals:\n  git.push: []\n",
    )

    config = WorkerConfig.load(path)

    assert isinstance(config.runner, Acp) and config.runner.command == ["opencode", "acp"]
    assert config.runner.tools == ["file.read", "git.*"] and config.runner.approvals == ["git.push"]


async def test_an_agent_that_exits_at_once_gives_a_failed_result(tmp_path: Path) -> None:
    runner = Acp(command=[sys.executable, "-c", "pass"], workdir=tmp_path, timeout_seconds=10)

    result = await runner.run("hello")

    assert result.is_error and "exited" in result.text


async def test_a_hub_error_while_asking_the_owner_refuses_the_tool(tmp_path: Path) -> None:
    async def hub_down(action: str, summary: str, details: dict) -> bool:  # type: ignore[type-arg]
        raise httpx.ConnectError("hub restarting")

    runner = acp(tmp_path)
    runner.approvals, runner.ask = ["git.push"], hub_down

    result = await runner.run("run: git push origin main")

    assert result.text.startswith("done: run: git push origin main [no]")
