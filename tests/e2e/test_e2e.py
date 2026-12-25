"""End to end over real HTTP: uvicorn serving create_hub(), workers with a fake claude, MCP, CLI hook."""

import json
import os
import socket
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import anyio
import httpx
import pytest
import uvicorn
from mcp.client.client import Client
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError
from sqlalchemy.ext.asyncio import create_async_engine

from a2a_protocol.auth import AgentKey
from a2a_protocol.auth.scopes import STANDARD_SCOPES
from a2a_protocol.cli import doctor
from a2a_protocol.client import HubClient
from a2a_protocol.mcp import create_server
from a2a_protocol.server.hub import Hub, HubConfig, create_hub
from a2a_protocol.server.sql import migrate
from a2a_protocol.worker import Policy, Worker, WorkerConfig
from a2a_protocol.worker.claude import ClaudeCode

pytestmark = pytest.mark.anyio
FAKE = str(Path(__file__).parent.parent / "fake_claude.py")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class Live:
    def __init__(self, hub: Hub, url: str, tmp: Path) -> None:
        self.hub, self.url, self.tmp = hub, url, tmp
        self.clients: list[HubClient] = []
        self.owner = ""
        self.session = ""

    async def client(self, agent_id: str, scopes: set[str] | None = None) -> HubClient:
        key = AgentKey.generate(kid=agent_id)
        granted = scopes if scopes is not None else STANDARD_SCOPES - {"admin"}
        await self.device(agent_id, key, granted)
        await self.join(agent_id)
        client = HubClient(
            self.url, key, httpx.AsyncClient(timeout=httpx.Timeout(10, read=None)), session=self.session
        )
        self.clients.append(client)
        return client

    async def join(self, agent_id: str) -> None:
        """Puts every test device in one session, the first device owning it."""
        if not self.session:
            self.session = (await self.hub.sessions.create(agent_id, "e2e"))["session"]["sessionId"]
        await self.hub.sessions.add_member(self.session, agent_id)

    async def device(self, agent_id: str, key: AgentKey, scopes: set[str]) -> None:
        """Registers `agent_id` as a device (ID and label alike) of one test owner."""
        if not self.owner:
            self.owner = (await self.hub.devices.create_owner("tester"))[0]["ownerId"]
        await self.hub.devices.add_device(
            self.owner, agent_id, [key.public_jwk()], device_id=agent_id, scopes=frozenset(scopes)
        )

    def worker(self, client: HubClient, **policy: object) -> Worker:
        config = WorkerConfig(
            client=None,  # type: ignore[arg-type]
            policy=Policy(
                mode="auto_run",
                sessions=[self.session],
                approvals={"git.push": ["Bash(git push:*)"]},
                **policy,  # type: ignore[arg-type]
            ),
            runner=ClaudeCode(binary=FAKE, workdir=self.tmp, timeout_seconds=10),
            state_file=self.tmp / f"{client.agent_id}.json",
            heartbeat_seconds=0.5,
        )
        return Worker(config, client)


@pytest.fixture
async def live(tmp_path: Path, request: pytest.FixtureRequest) -> AsyncIterator[Live]:
    url = os.environ.get("A2A_TEST_POSTGRES_URL") or f"sqlite+aiosqlite:///{tmp_path / 'hub.db'}"
    engine = create_async_engine(url)
    if "postgresql" in url:
        from sqlalchemy import text

        await migrate(engine, "base", downgrade=True)
        async with engine.begin() as conn:
            await conn.execute(text("DROP TABLE IF EXISTS tasks"))
    await migrate(engine)
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    config = HubConfig(
        url=base,
        signing_key=AgentKey.generate(kid="hub-1"),
        file_dir=tmp_path / "files",
        file_secret=b"e2e",
        inbox_heartbeat_seconds=1,
        sweep_seconds=0.5,
    )
    hub = create_hub(engine, config)
    server = uvicorn.Server(
        uvicorn.Config(hub.app, host="127.0.0.1", port=port, log_level="warning", timeout_graceful_shutdown=2)
    )
    async with anyio.create_task_group() as tg:
        tg.start_soon(server.serve)
        with anyio.fail_after(10):
            while not server.started:
                await anyio.sleep(0.05)
        live = Live(hub, base, tmp_path)
        yield live
        for client in live.clients:
            await client._http.aclose()
        server.should_exit = True
    await engine.dispose()
    # shortcut: lets SDK and aiosqlite cleanup tasks finish before the shared test loop closes;
    # without it the loop can hang cancelling them. Drop when a2a-sdk tasks honour cancellation.
    await anyio.sleep(0.5)


async def wait_state(client: HubClient, to: str, task_id: str, state: str, timeout: float = 15) -> dict:  # type: ignore[type-arg]
    with anyio.fail_after(timeout):
        while (task := await client.get_task(to, task_id))["status"]["state"] != state:
            await anyio.sleep(0.1)
    return task


async def test_laptop_delegates_to_an_auto_run_vps_worker_over_the_stream(live: Live) -> None:
    laptop, vps = await live.client("laptop.job-hunt"), await live.client("vps.job-hunt")
    stop = anyio.Event()
    async with anyio.create_task_group() as tg:
        tg.start_soon(live.worker(vps).run, stop)
        card = await laptop.card("vps.job-hunt")
        task = await laptop.send("vps.job-hunt", "summarize the repo")
        done = await wait_state(laptop, "vps.job-hunt", task["id"], "TASK_STATE_COMPLETED")
        presence = await laptop.call("presence/Get", {"devices": ["vps.job-hunt"]})
        stop.set()
    assert card.name == "tester.vps.job-hunt"
    assert done["artifacts"][0]["parts"][0]["text"] == "done: summarize the repo (resumed=False)"
    assert presence["presence"][0]["autoRun"] is True


async def test_risky_push_waits_for_the_owner_then_runs(live: Live) -> None:
    owner = await live.client("laptop.owner", scopes=set(STANDARD_SCOPES - {"admin"}))
    sender, vps = await live.client("laptop.s"), await live.client("vps.kits")
    stop = anyio.Event()
    async with anyio.create_task_group() as tg:
        tg.start_soon(live.worker(vps).run, stop)
        task = await sender.send("vps.kits", "commit and push the fix")
        await wait_state(sender, "vps.kits", task["id"], "TASK_STATE_INPUT_REQUIRED")
        pending = await owner.call("approval/List", {"state": "pending"})
        await owner.call(
            "approval/Decide", {"requestId": pending["requests"][0]["requestId"], "decision": "approve"}
        )
        done = await wait_state(sender, "vps.kits", task["id"], "TASK_STATE_COMPLETED")
        stop.set()
    assert pending["requests"][0]["action"] == "git.push"
    assert "Bash(git push:*)" in done["artifacts"][-1]["parts"][0]["text"]


async def test_mcp_session_sends_and_answers(live: Live) -> None:
    a, b = await live.client("laptop.a"), await live.client("vps.b")
    mcp_a, mcp_b = create_server(lambda: a), create_server(lambda: b)

    sent = await mcp_a.call_tool("a2a_send", {"to": "vps.b", "text": "ping"})
    task_id = sent.structured_content["taskId"]  # type: ignore[index]
    inbox = await mcp_b.call_tool("a2a_inbox", {})
    items = inbox.structured_content["result"]  # type: ignore[index]
    await mcp_b.call_tool("a2a_ack", {"item_ids": [items[0]["itemId"]]})
    await mcp_b.call_tool("a2a_reply", {"task_id": task_id, "text": "pong"})
    done = await wait_state(a, "vps.b", task_id, "TASK_STATE_COMPLETED")
    tools = {t.name for t in await mcp_a.list_tools()}

    assert items[0]["message"]["parts"][0]["text"] == "ping"
    assert done["artifacts"][0]["parts"][0]["text"] == "pong"
    assert len(tools) == 41


async def test_mcp_tools_cover_device_and_session_commands(live: Live) -> None:
    a = await live.client("laptop.a")
    mcp = create_server(lambda: a)

    async def call(name: str, args: dict | None = None) -> dict:  # type: ignore[type-arg]
        return (await mcp.call_tool(name, args or {})).structured_content  # type: ignore[return-value]

    invite = await call("a2a_device_invite")
    revoked = await call("a2a_device_invite_revoke", {"request_id": invite["requestId"]})
    renamed = await call("a2a_device_rename", {"device": "laptop.a", "label": "laptop-claude"})
    shown = await call("a2a_session_show")
    listed = await call("a2a_session_list")
    (live.tmp / "note.txt").write_text("hi")
    part = await call("a2a_upload", {"path": str(live.tmp / "note.txt"), "media_type": "text/plain"})

    assert invite["state"] == "pending" and "/enroll#" in invite["link"]
    assert revoked == {"revoked": True}
    assert "laptop-claude" in str(renamed)
    assert shown["sessionId"] in [s["sessionId"] for s in listed["sessions"]]
    assert part["uri"]


async def test_ten_megabyte_file_goes_through_the_artifact_store(live: Live) -> None:
    a, b = await live.client("laptop.a"), await live.client("vps.b")
    task = await a.send("vps.b", "see attached")
    path = live.tmp / "big.log"
    path.write_bytes(os.urandom(10 * 1024 * 1024))

    info = await a.upload(path, task["contextId"], "text/plain")
    got = await b._http.get(info["uri"], auth=b._auth)

    assert got.status_code == 200 and got.content == path.read_bytes()


@pytest.mark.parametrize("live", [{"token_ttl": 2}], indirect=True)
async def test_stream_reconnects_after_the_token_expires(live: Live) -> None:
    a, b = await live.client("laptop.a"), await live.client("vps.b")
    received: list[str] = []
    stop = anyio.Event()

    async def read() -> None:
        async for item in b.inbox(stop=stop):
            received.append(item["message"]["parts"][0]["text"])
            await b.call("inbox/Ack", {"itemIds": [item["itemId"]]})
            if len(received) == 2:
                stop.set()
                return

    with anyio.fail_after(15):
        async with anyio.create_task_group() as tg:
            tg.start_soon(read)
            await a.send("vps.b", "one")
            while not received:
                await anyio.sleep(0.05)
            await anyio.sleep(3)  # the first stream's token has expired and the hub ended it with reauth
            await a.send("vps.b", "two")
    assert received == ["one", "two"]


async def test_hook_speaks_only_when_something_new_waits(
    live: Live, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from a2a_protocol.cli import main

    a = await live.client("laptop.a")
    key = AgentKey.generate(kid="vps.b")
    await live.device("vps.b", key, STANDARD_SCOPES - {"admin"})
    await live.join("vps.b")
    key.save(tmp_path / "b.pem")
    config = tmp_path / "config.yaml"
    config.write_text(
        f"hub: {live.url}\nkey_file: {tmp_path / 'b.pem'}\ndevices:\n  {tmp_path / 'b.pem'}: vps.b\n"
        f"session: {live.session}\n"
    )
    monkeypatch.setenv("HOME", str(tmp_path))

    async def hook() -> str:
        await anyio.to_thread.run_sync(main, ["--config", str(config), "hook"])
        return capsys.readouterr().out

    quiet = await hook()
    start = await anyio.to_thread.run_sync(main, ["--config", str(config), "hook", "--event", "SessionStart"])
    started = capsys.readouterr().out
    await a.send("vps.b", "review my PR")
    first, repeat = await hook(), await hook()

    assert quiet == "" and repeat == "" and start == 0
    assert started.startswith(f"A2A hub: current session {live.session}.")
    assert "inbox items wait (tester/e2e: 1)" in first


async def test_enroll_join_claim_grant_and_revoke_through_the_cli(
    live: Live, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from a2a_protocol.cli import main

    laptop = await live.client("laptop")
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "work").mkdir()
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path / "work"))
    budi_config, mine_config = tmp_path / "budi.yaml", tmp_path / "mine.yaml"

    async def cli(config: Path, *args: str) -> Any:
        code = await anyio.to_thread.run_sync(main, ["--config", str(config), *args])
        out, err = capsys.readouterr()
        assert code == 0, err
        return json.loads(out) if out.strip() else None

    budi_owner, budi_code = await live.hub.devices.create_owner("budi")
    budi = await cli(
        budi_config,
        "enroll",
        budi_code,
        "--name",
        "laptop",
        "--hub",
        live.url,
        "--key",
        str(tmp_path / "budi.pem"),
    )
    issued = await laptop.call("device/IssueEnrollmentCode")
    phone = await live.client("phone")
    await phone.call("approval/Decide", {"requestId": issued["requestId"], "decision": "approve"})
    invite = laptop.with_link(issued, "enroll")["link"]
    vps = await cli(mine_config, "enroll", invite, "--name", "vps", "--key", str(tmp_path / "vps.pem"))
    created = laptop.with_link(await laptop.call("session/Create", {"slug": "plans"}), "join")
    await cli(budi_config, "session", "join", created["link"])
    await cli(mine_config, "session", "join", created["code"])
    await cli(budi_config, "session", "use", "tester/plans")
    await cli(mine_config, "session", "use", "tester/plans")

    sent = await cli(budi_config, "send", "tester.laptop", "hello from budi")
    item = (await laptop.call("inbox/Poll"))["items"][-1]
    claim = await laptop.call("inbox/Ack", {"itemIds": [item["itemId"]], "client": "window-1"})
    second = await laptop.call("inbox/Ack", {"itemIds": [item["itemId"]], "client": "window-2"})
    grant = await cli(mine_config, "grant", "add", "tester.laptop", "git.push")
    with pytest.raises(AssertionError):
        await cli(budi_config, "grant", "add", "tester.laptop", "git.push")
    revoked = await laptop.call("session/Revoke", {"session": "plans", "device": "budi.laptop"})
    refused = main(["--config", str(budi_config), "send", "tester.laptop", "still here?"])
    capsys.readouterr()
    every = await cli(
        mine_config, "schedule", "add", "tester.laptop", "ping", "--every", "1h", "--session", "plans"
    )
    budget = await cli(mine_config, "budget", "set", "3", "--session", "plans")
    doctor_code = await anyio.to_thread.run_sync(doctor.run, mine_config, tmp_path)
    checked = capsys.readouterr().out

    assert budi["deviceName"] == "budi.laptop" and budi["ownerId"] == budi_owner["ownerId"]
    assert invite == f"{live.url}/enroll#{invite.split('#')[1]}"
    assert vps["deviceName"] == "tester.vps" and (tmp_path / "vps.pem").exists()
    assert sent["contextId"] == created["session"]["sessionId"]
    assert item["fromName"] == "budi.laptop" and item["sessionName"] == "tester/plans"
    assert claim["acked"] == [item["itemId"]] and second["taken"][0]["client"] == "window-1"
    assert grant["deviceName"] == "tester.laptop" and grant["grantedByName"] == "tester.vps"
    assert "budi.laptop" not in [m["deviceName"] for m in revoked["members"]]
    assert refused == 1
    assert every["intervalSeconds"] == 3600 and every["toName"] == "tester.laptop"
    assert budget["unitsPerDay"] == 3 and budget["deviceName"] == "tester.vps"
    assert doctor_code == 0 and "ok    device: tester.vps" in checked


async def test_an_open_mcp_session_keeps_the_device_online(live: Live) -> None:

    a, b = await live.client("laptop.a"), await live.client("vps.b")

    async def status() -> str:
        return str((await b.call("presence/Get", {"devices": ["laptop.a"]}))["presence"][0]["status"])

    before = await status()
    async with Client(create_server(lambda: a)) as mcp:
        with anyio.fail_after(5):
            while await status() != "online":
                await anyio.sleep(0.1)
        await mcp.call_tool("a2a_presence", {"status": "busy"})
        during = await status()

    assert before == "offline" and during == "busy"


async def test_whoami_tells_a_harness_without_hooks_what_waits(live: Live) -> None:
    a, b = await live.client("laptop.a"), await live.client("vps.b")
    await a.send("vps.b", "one")
    await a.send("vps.b", "two")

    seen = (await create_server(lambda: b).call_tool("a2a_whoami", {})).structured_content

    assert seen is not None and seen["pendingApprovals"] == 0
    assert [w["pending"] for w in seen["waiting"]] == [2]


async def test_every_mcp_tool_runs_against_a_real_hub(live: Live) -> None:
    """Each tool once with sensible arguments: a wrong method name or parameter key in a thin
    wrapper shows up here as a crash instead of a hub error the agent can read."""
    a = await live.client("laptop.a")
    await live.client("vps.b")
    mcp = create_server(lambda: a)
    called: set[str] = set()

    async def call(name: str, args: dict | None = None) -> Any:  # type: ignore[type-arg]
        called.add(name)
        try:
            return (await mcp.call_tool(name, args or {})).structured_content
        except ToolError as e:  # a hub error the agent can read is fine; a crash in the wrapper is not
            assert not isinstance(e, UnexpectedToolError), (name, repr(e.__cause__))
            return None

    (live.tmp / "n.txt").write_text("hi")
    await call("a2a_whoami")
    await call("a2a_devices", {"query": "vps"})
    await call("a2a_session_list", {"include_archived": True})
    await call("a2a_session_show")
    await call("a2a_session_members")
    created = await call("a2a_session_create", {"slug": "mcp-all"})
    code = await call("a2a_session_code", {"session": "tester/mcp-all", "rotate": True})
    await call("a2a_session_rename", {"session": "tester/mcp-all", "slug": "mcp-all-2"})
    await call("a2a_session_archive", {"session": "tester/mcp-all-2"})
    await call("a2a_session_archive", {"session": "tester/mcp-all-2", "restore": True})
    await call("a2a_session_join", {"code": "join_nope"})
    await call("a2a_session_use", {"session": live.session})
    await call("a2a_device_list", {"include_disabled": True})
    invite = await call("a2a_device_invite")
    await call("a2a_device_invite_revoke", {"request_id": invite["requestId"]})
    await call("a2a_device_rename", {"device": "laptop.a", "label": "laptop-a"})
    await call("a2a_upload", {"path": str(live.tmp / "n.txt"), "media_type": "text/plain"})
    await call("a2a_budget")
    await call("a2a_budget_set", {"device": "vps.b", "units_per_day": 5})
    schedule = await call("a2a_schedule_create", {"to": "vps.b", "text": "hi", "interval_seconds": 3600})
    await call("a2a_schedules", {"include_ended": True})
    await call("a2a_schedule_delete", {"schedule_id": (schedule or {}).get("scheduleId", "sch_nope")})
    sent = await call("a2a_send", {"to": "vps.b", "text": "ping"})
    task_id = (sent or {}).get("id", "t_nope")
    await call("a2a_task", {"to": "vps.b", "task_id": task_id})
    items = await call("a2a_inbox", {"limit": 5})
    await call("a2a_ack", {"item_ids": [i["itemId"] for i in (items or {}).get("items", [])] or ["itm_nope"]})
    await call("a2a_reply", {"task_id": task_id, "text": "pong"})
    await call("a2a_presence", {"status": "busy", "note": "testing"})
    await call("a2a_approvals", {"state": "pending"})
    await call("a2a_decide", {"request_id": "apr_nope", "decision": "reject", "note": "no"})
    await call("a2a_away", {"state": "status"})
    await call("a2a_ask_approval", {"action": "git.push", "summary": "push", "wait_seconds": 1})
    grant = await call("a2a_grant", {"device": "vps.b", "action": "git.status", "expires_in_seconds": 60})
    await call("a2a_grants", {"history": True})
    await call("a2a_grant_revoke", {"grant_id": (grant or {}).get("grantId", "grt_nope")})
    saved = await call("a2a_snapshot_save", {"markdown": "# state", "title": "t", "reason": "test"})
    await call("a2a_snapshot_latest", {"title": "t"})
    await call("a2a_handoff", {"action": "offer", "to": "vps.b", "summary": "take over",
                               "snapshot_version": (saved or {}).get("version", 1)})  # fmt: skip
    await call("a2a_session_transfer", {"device": "vps.b", "session": "tester/mcp-all-2"})
    await call("a2a_session_revoke", {"device": "vps.b", "session": "tester/mcp-all-2"})
    await call("a2a_session_leave", {"session": "tester/mcp-all-2"})
    await call("a2a_device_disable", {"device": "laptop-nope"})

    assert created and code
    assert called == {t.name for t in await mcp.list_tools()}


async def test_a_hub_error_reaches_the_agent_as_text_it_can_act_on(live: Live) -> None:
    a = await live.client("laptop.a")
    async with Client(create_server(lambda: a)) as mcp:
        result = await mcp.call_tool("a2a_session_join", {"code": "join_nope"})

    assert result.is_error
    text = " ".join(getattr(part, "text", "") for part in result.content)
    assert text != "Error executing tool a2a_session_join" and "code" in text.lower(), text
