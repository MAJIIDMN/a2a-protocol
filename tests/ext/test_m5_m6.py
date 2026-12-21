"""approval, context-snapshot and handoff through the hub."""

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
    owner = await env.agent("laptop.owner", scopes={"tasks:send", "tasks:read", "directory:read"})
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
    assert "approvers" not in listed["requests"][0]
    assert listed["requests"][0]["requestedByName"] == "tester.vps.w"
    assert again.value.code == 4141
    decision = items[-1]["message"]["metadata"]["approval"]
    assert decision["decision"] == "approve" and decision["decidedBy"] == "laptop.owner"
    async with env.hub.approvals._engine.connect() as conn:
        actions = list((await conn.execute(sa.select(audit_log.c.action, audit_log.c.actor))).all())
    assert [tuple(a) for a in actions] == [("approval.approve", "laptop.owner")]


async def test_reject_ends_the_task_and_workers_cannot_decide(env: Env) -> None:
    owner, sender, worker, task = await ask_approval(env)

    with pytest.raises(RpcError) as own_request:
        await env.call(worker, "approval/Decide", {"requestId": "r1", "decision": "approve"})
    await env.call(owner, "approval/Decide", {"requestId": "r1", "decision": "reject", "note": "not now"})

    assert own_request.value.code == 4142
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
    ctx = await env.session(a)
    base = {"contextId": ctx, "parentVersion": None, "reason": "manual"}
    secret = "token ghp_" + "a" * 36

    with pytest.raises(RpcError) as leak:
        await env.call(a, "context/Snapshot", {**base, "markdown": secret})
    with pytest.raises(RpcError) as big:
        await env.call(a, "context/Snapshot", {**base, "markdown": "x" * 300_000})
    await env.call(a, "context/Snapshot", {**base, "markdown": "ok"})
    with pytest.raises(RpcError) as hidden:
        await env.call(outsider, "context/Latest", {"contextId": ctx})

    assert leak.value.code == 4163 and "ghp_" not in str(leak.value.error.get("message"))
    assert big.value.code == 4162
    assert hidden.value.code == 4160


async def test_handoff_moves_the_lead_and_routes_new_tasks(env: Env) -> None:
    laptop, vps, other = await env.agent("laptop.a"), await env.agent("vps.a"), await env.agent("vps.o")
    ctx = await env.session(laptop, "vps.o")
    await env.send(other, "laptop.a", "begin", contextId=ctx)
    await env.call(
        laptop,
        "context/Snapshot",
        {"contextId": ctx, "parentVersion": None, "reason": "handoff", "markdown": "# state"},
    )

    with pytest.raises(RpcError) as stale:
        await env.call(
            laptop, "handoff/Offer", {"contextId": ctx, "to": "vps.a", "summary": "s", "snapshotVersion": 0}
        )
    with pytest.raises(RpcError) as not_lead:
        await env.call(
            other, "handoff/Offer", {"contextId": ctx, "to": "laptop.a", "summary": "s", "snapshotVersion": 1}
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
        other, "laptop.a", "continue", contextId=ctx, metadata={"handoff": {"toLead": True}}
    )
    vps_items = [i for i in (await env.call(vps, "inbox/Poll", {}))["items"] if i["kind"] == "message"]

    assert stale.value.code == 4201 and not_lead.value.code == 4200
    assert offered[0]["event"]["type"] == "handoff.offered"
    assert result == {"contextId": ctx, "lead": "vps.a", "leadName": "tester.vps.a"}
    assert info["lead"] == "vps.a" and await env.hub.sessions.is_member(ctx, "vps.a")
    assert "result" in routed
    assert [i["message"]["parts"][0]["text"] for i in vps_items] == ["continue"]


async def raise_request(env: Env, worker: Agent, task: dict, request_id: str) -> None:  # type: ignore[type-arg]
    approval = {"requestId": request_id, "action": "git.push", "summary": "push"}
    status = {
        "state": "TASK_STATE_INPUT_REQUIRED",
        "message": {"messageId": request_id, "role": "ROLE_AGENT", "parts": [{"text": "push"}]},
    }
    status["message"]["metadata"] = {"approval": approval}
    await env.call(worker, "inbox/Update", {"taskId": task["id"], "status": status})


async def test_another_owner_cannot_see_or_decide_my_requests(env: Env) -> None:
    _, _, _, task = await ask_approval(env)
    stranger = await env.agent("budi", owner="budi")
    await env.hub.sessions.add_member(task["contextId"], "budi")

    seen = await env.call(stranger, "approval/List", {"state": "pending"})
    with pytest.raises(RpcError) as e:
        await env.call(stranger, "approval/Decide", {"requestId": "r1", "decision": "approve"})

    assert seen["requests"] == [] and e.value.code == 4142


async def test_a_grant_approves_matching_requests_until_revoked(env: Env) -> None:
    owner, sender, worker, task = await ask_approval(env)
    session = task["contextId"]
    await env.hub.sessions.add_member(session, "laptop.owner")

    with pytest.raises(RpcError) as self_grant:
        await env.call(
            worker, "approval/Grant", {"session": session, "device": "vps.w", "action": "git.push"}
        )
    grant = await env.call(
        owner, "approval/Grant", {"session": session, "device": "vps.w", "action": "git.push"}
    )
    again = await env.call(
        owner,
        "approval/Grant",
        {"session": session, "device": "vps.w", "action": "git.push", "expiresInSeconds": 60},
    )
    second = (await env.send(sender, "vps.w", "push again", contextId=session))["result"]["task"]
    await raise_request(env, worker, second, "r2")
    decided = (await env.call(owner, "approval/List", {"state": "decided"}))["requests"]
    await env.call(owner, "approval/RevokeGrant", {"grantId": grant["grantId"]})
    third = (await env.send(sender, "vps.w", "and again", contextId=session))["result"]["task"]
    await raise_request(env, worker, third, "r3")
    pending = (await env.call(owner, "approval/List", {"state": "pending"}))["requests"]
    recap = await env.call(owner, "approval/Grants", {"history": True})

    assert self_grant.value.code == 4143
    assert grant["state"] == "active" and grant["deviceName"] == "tester.vps.w" and grant["expiresAt"] is None
    assert again["grantId"] == grant["grantId"] and again["expiresSoon"] is True
    assert [(r["requestId"], r["decision"]["decidedBy"]) for r in decided] == [("r2", grant["grantId"])]
    assert sorted(r["requestId"] for r in pending) == ["r1", "r3"]
    assert recap["grants"][0]["state"] == "revoked" and recap["grants"][0]["uses"] == 1
    assert [h["event"] for h in recap["history"]] == ["created", "used", "revoked"]


async def test_repeated_human_approvals_suggest_a_grant(env: Env) -> None:
    owner, sender, worker, task = await ask_approval(env)
    env.hub.approvals.suggest_grant_after = 2
    await env.call(owner, "approval/Decide", {"requestId": "r1", "decision": "approve"})
    second = (await env.send(sender, "vps.w", "push again", contextId=task["contextId"]))["result"]["task"]
    await raise_request(env, worker, second, "r2")
    await env.call(owner, "approval/Decide", {"requestId": "r2", "decision": "approve"})

    listed = await env.call(owner, "approval/List", {})

    assert listed["suggestions"] == [
        {
            "sessionId": task["contextId"],
            "deviceId": "vps.w",
            "deviceName": "tester.vps.w",
            "action": "git.push",
            "approvedCount": 2,
        }
    ]
