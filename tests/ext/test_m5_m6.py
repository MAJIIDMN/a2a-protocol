"""approval, context-snapshot, handoff and groups through the hub."""

import time

import anyio
import pytest
import sqlalchemy as sa

from a2a_protocol.server.sql import approvals, audit_log
from tests.ext.conftest import HEADERS, Agent, Env, RpcError

pytestmark = pytest.mark.anyio


async def get_task(env: Env, sender: Agent, to: str, task_id: str, state: str | None = None) -> dict:  # type: ignore[type-arg]
    with anyio.fail_after(5):
        while True:
            got = await env.http.post(
                f"/agents/{to}/a2a",
                json={"jsonrpc": "2.0", "id": 9, "method": "GetTask", "params": {"id": task_id}},
                headers=HEADERS,
                auth=sender.auth,
            )
            task = got.json()["result"]
            if state is None or task["status"]["state"] == state:
                return dict(task)
            await anyio.sleep(0.05)


async def ask_approval(env: Env) -> tuple[Agent, Agent, Agent, dict]:  # type: ignore[type-arg]
    owner = await env.agent("laptop.owner", scopes={"tasks:send", "tasks:read", "approve", "directory:read"})
    sender, worker = await env.agent("laptop.s"), await env.agent("vps.w")
    task = (await env.send(sender, "vps.w", "push it"))["result"]["task"]
    status = {
        "state": "TASK_STATE_INPUT_REQUIRED",
        "message": {
            "messageId": "m-approval",
            "role": "ROLE_AGENT",
            "parts": [{"text": "Push 2 commits"}],
            "metadata": {
                "approval": {
                    "requestId": "r1",
                    "action": "git.push",
                    "summary": "Push 2 commits",
                    "risk": "low",
                    "approvers": ["vps.w"],
                }
            },
        },
    }
    await env.call(worker, "inbox/Update", {"taskId": task["id"], "status": status})
    return owner, sender, worker, task


async def test_approve_delivers_the_decision_to_the_worker_and_is_audited(env: Env) -> None:
    owner, _, worker, _ = await ask_approval(env)

    listed = await env.call(owner, "approval/List", {"state": "pending"})
    await env.call(owner, "approval/Decide", {"requestId": "r1", "decision": "approve", "note": "go"})
    with pytest.raises(RpcError) as again:
        await env.call(owner, "approval/Decide", {"requestId": "r1", "decision": "reject"})
    items = (await env.call(worker, "inbox/Poll", {}))["items"]

    assert [r["requestId"] for r in listed["requests"]] == ["r1"]
    assert listed["requests"][0]["approvers"] == ["owner"]
    assert again.value.code == 4141
    decision = items[-1]["message"]["metadata"]["approval"]
    assert decision["decision"] == "approve" and decision["decidedBy"] == "laptop.owner"
    async with env.hub.approvals._engine.connect() as conn:
        actions = list((await conn.execute(sa.select(audit_log.c.action, audit_log.c.actor))).all())
    assert [tuple(a) for a in actions] == [("approval.approve", "laptop.owner")]


async def test_reject_ends_the_task_and_workers_cannot_decide(env: Env) -> None:
    owner, sender, worker, task = await ask_approval(env)

    with pytest.raises(RpcError) as no_scope:
        await env.call(worker, "approval/Decide", {"requestId": "r1", "decision": "approve"})
    await env.call(owner, "approval/Decide", {"requestId": "r1", "decision": "reject", "note": "not now"})

    assert no_scope.value.code == 4142
    done = await get_task(env, sender, "vps.w", task["id"], "TASK_STATE_REJECTED")
    assert done["status"]["message"]["parts"][0]["text"] == "not now"


async def test_expired_approval_cancels_the_task(env: Env) -> None:
    _owner, sender, _, task = await ask_approval(env)
    async with env.hub.approvals._engine.begin() as conn:
        await conn.execute(approvals.update().values(expires_at=time.time() - 1))

    assert await env.hub.approvals.sweep() == 1

    done = await get_task(env, sender, "vps.w", task["id"], "TASK_STATE_CANCELED")
    assert done["status"]["message"]["metadata"]["approval"]["decision"] == "expired"


async def test_snapshots_are_versioned_and_stale_saves_are_refused(env: Env) -> None:
    a, b = await env.agent("laptop.a"), await env.agent("vps.b")
    task = (await env.send(a, "vps.b", "start"))["result"]["task"]
    ctx = task["contextId"]

    v1 = await env.call(
        a,
        "context/Snapshot",
        {
            "contextId": ctx,
            "parentVersion": None,
            "reason": "manual",
            "title": "job-hunt",
            "markdown": "# Goal\nship",
        },
    )
    with pytest.raises(RpcError) as stale:
        await env.call(
            b,
            "context/Snapshot",
            {"contextId": ctx, "parentVersion": None, "reason": "manual", "markdown": "# other"},
        )
    v2 = await env.call(
        b,
        "context/Snapshot",
        {"contextId": ctx, "parentVersion": 1, "reason": "manual", "markdown": "# Goal\nship v2"},
    )
    latest = await env.call(a, "context/Latest", {"title": "job-hunt"})
    history = await env.call(a, "context/History", {"contextId": ctx})
    events = [i for i in (await env.call(a, "inbox/Poll", {}))["items"] if i["kind"] == "event"]

    assert (
        v1["metadata"]["contextSnapshot"]["version"] == 1
        and v2["metadata"]["contextSnapshot"]["version"] == 2
    )
    assert stale.value.code == 4161 and stale.value.error["data"] == {"latestVersion": 1}
    assert latest["parts"][0]["text"] == "# Goal\nship v2"
    assert [h["version"] for h in history["snapshots"]] == [2, 1]
    assert events[0]["event"]["type"] == "context.snapshot.created"


async def test_snapshot_secrets_size_and_outsiders(env: Env) -> None:
    a, outsider = await env.agent("laptop.a"), await env.agent("laptop.x")
    base = {"contextId": "c1", "parentVersion": None, "reason": "manual"}
    secret = "token ghp_" + "a" * 36

    with pytest.raises(RpcError) as leak:
        await env.call(a, "context/Snapshot", {**base, "markdown": secret})
    with pytest.raises(RpcError) as big:
        await env.call(a, "context/Snapshot", {**base, "markdown": "x" * 300_000})
    await env.call(a, "context/Snapshot", {**base, "markdown": "ok"})
    with pytest.raises(RpcError) as hidden:
        await env.call(outsider, "context/Latest", {"contextId": "c1"})

    assert leak.value.code == 4163 and "ghp_" not in str(leak.value.error.get("message"))
    assert big.value.code == 4162
    assert hidden.value.code == 4160


async def test_handoff_moves_ownership_and_routes_new_tasks(env: Env) -> None:
    laptop, vps, other = await env.agent("laptop.a"), await env.agent("vps.a"), await env.agent("vps.o")
    task = (await env.send(other, "laptop.a", "begin"))["result"]["task"]
    ctx = task["contextId"]
    await env.call(
        laptop,
        "context/Snapshot",
        {"contextId": ctx, "parentVersion": None, "reason": "handoff", "markdown": "# state"},
    )

    with pytest.raises(RpcError) as stale:
        await env.call(
            laptop, "handoff/Offer", {"contextId": ctx, "to": "vps.a", "summary": "s", "snapshotVersion": 0}
        )
    with pytest.raises(RpcError) as not_owner:
        await env.call(
            vps, "handoff/Offer", {"contextId": ctx, "to": "laptop.a", "summary": "s", "snapshotVersion": 1}
        )
    offer = await env.call(
        laptop,
        "handoff/Offer",
        {"contextId": ctx, "to": "vps.a", "summary": "next: deploy", "snapshotVersion": 1},
    )
    offered = [i for i in (await env.call(vps, "inbox/Poll", {}))["items"] if i["kind"] == "event"]
    result = await env.call(vps, "handoff/Respond", {"offerId": offer["offerId"], "decision": "accept"})
    info = await env.call(laptop, "handoff/Get", {"contextId": ctx})
    routed = await env.send(
        other, "laptop.a", "continue", contextId=ctx, metadata={"handoff": {"toContextOwner": True}}
    )
    vps_items = [i for i in (await env.call(vps, "inbox/Poll", {}))["items"] if i["kind"] == "message"]

    assert stale.value.code == 4201 and not_owner.value.code == 4200
    assert offered[0]["event"]["type"] == "handoff.offered"
    assert result == {"contextId": ctx, "owner": "vps.a"}
    roles = {p["agentId"]: p["role"] for p in info["participants"]}
    assert info["owner"] == "vps.a" and roles["laptop.a"] == "read-only" and roles["vps.a"] == "owner"
    assert "result" in routed
    assert [i["message"]["parts"][0]["text"] for i in vps_items] == ["continue"]


async def test_group_send_fans_out_and_reports_status(env: Env) -> None:
    sender = await env.agent("laptop.s", groups={"all"})
    vps_b = None
    for name in ("vps.a", "vps.b"):
        vps_b = await env.agent(name, groups={"vps", "all"})
    await env.hub.groups.add_members("vps", ["laptop.s"])
    admin = await env.agent("hub.admin", groups=set(), scopes={"admin", "directory:read", "tasks:send"})
    assert vps_b is not None

    listed = await env.call(sender, "groups/List")
    sent = await env.call(
        sender,
        "groups/Send",
        {
            "groupId": "vps",
            "message": {"messageId": "g1", "role": "ROLE_USER", "parts": [{"text": "workspace.sync"}]},
        },
    )
    status = await env.call(sender, "groups/Status", {"groupSendId": sent["groupSendId"]})
    b_items = (await env.call(vps_b, "inbox/Poll", {}))["items"]
    await env.call(admin, "groups/Update", {"groupId": "vps", "sendPolicy": "admins"})
    with pytest.raises(RpcError) as refused:
        await env.call(sender, "groups/Send", {"groupId": "vps", "message": {"parts": [{"text": "x"}]}})

    assert {g["groupId"] for g in listed["groups"]} == {"all", "vps"}
    assert sorted(t["agentId"] for t in sent["tasks"]) == ["vps.a", "vps.b"]
    assert {t["state"] for t in status["tasks"]} == {"TASK_STATE_SUBMITTED"}
    assert b_items[0]["message"]["metadata"]["groups"]["groupId"] == "vps"
    assert refused.value.code == 4241
