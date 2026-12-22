"""Approvals asked by an interactive agent (no task) and the owner's away switch."""

import time

import pytest

from a2a_protocol.server.sql import push_subscriptions
from tests.ext.conftest import Agent, Env, RpcError

pytestmark = pytest.mark.anyio


async def setup(env: Env) -> tuple[Agent, Agent, str]:
    laptop, phone = await env.agent("laptop.claude"), await env.agent("phone")
    return laptop, phone, await env.session(laptop)


async def ask(env: Env, agent: Agent, session: str | None, action: str = "git.push") -> dict:  # type: ignore[type-arg]
    params = {"action": action, "summary": "git push origin main", "details": {"cwd": "/work"}}
    if session:
        params["session"] = session
    return dict(await env.call(agent, "approval/Request", params))


async def test_an_agent_asks_without_a_task_and_another_device_decides(env: Env) -> None:
    laptop, phone, session = await setup(env)

    asked = await ask(env, laptop, session)
    listed = (await env.call(phone, "approval/List", {"state": "pending"}))["requests"]
    with pytest.raises(RpcError) as own:
        await env.call(laptop, "approval/Decide", {"requestId": asked["requestId"], "decision": "approve"})
    await env.call(phone, "approval/Decide", {"requestId": asked["requestId"], "decision": "approve"})
    got = await env.call(laptop, "approval/Get", {"requestId": asked["requestId"]})

    assert asked["state"] == "pending" and asked["requestedBy"] == "laptop.claude"
    assert [r["requestId"] for r in listed] == [asked["requestId"]]
    assert own.value.code == 4142
    assert got["state"] == "approved" and got["decision"]["decidedBy"] == "phone"


async def test_this_session_grants_the_action_for_twelve_hours(env: Env) -> None:
    laptop, phone, session = await setup(env)

    first = await ask(env, laptop, session)
    await env.call(
        phone, "approval/Decide", {"requestId": first["requestId"], "decision": "approve", "grant": "session"}
    )
    second = await ask(env, laptop, session)
    other = await ask(env, laptop, session, action="file.write")
    grants = (await env.call(phone, "approval/Grants"))["grants"]

    assert second["state"] == "approved" and other["state"] == "pending"
    assert [(g["deviceId"], g["action"], g["expiresSoon"]) for g in grants] == [
        ("laptop.claude", "git.push", True)
    ]


async def test_always_grants_without_expiry_and_a_rejection_grants_nothing(env: Env) -> None:
    laptop, phone, session = await setup(env)

    no = await ask(env, laptop, session, action="bash.rm")
    await env.call(
        phone, "approval/Decide", {"requestId": no["requestId"], "decision": "reject", "grant": "always"}
    )
    yes = await ask(env, laptop, session)
    await env.call(
        phone, "approval/Decide", {"requestId": yes["requestId"], "decision": "approve", "grant": "always"}
    )
    grants = (await env.call(phone, "approval/Grants"))["grants"]
    rejected = await env.call(laptop, "approval/Get", {"requestId": no["requestId"]})

    assert rejected["state"] == "rejected"
    assert [(g["action"], g["expiresAt"]) for g in grants] == [("git.push", None)]


async def test_a_request_outside_a_session_can_be_approved_once(env: Env) -> None:
    laptop, phone, _ = await setup(env)

    asked = await ask(env, laptop, None)
    with pytest.raises(RpcError) as no_grant:
        await env.call(
            phone,
            "approval/Decide",
            {"requestId": asked["requestId"], "decision": "approve", "grant": "session"},
        )
    await env.call(phone, "approval/Decide", {"requestId": asked["requestId"], "decision": "approve"})

    assert no_grant.value.code == 4144
    assert (await env.call(laptop, "approval/Get", {"requestId": asked["requestId"]}))["state"] == "approved"


async def test_an_unanswered_request_expires(env: Env) -> None:
    laptop, _, session = await setup(env)
    asked = dict(
        await env.call(
            laptop, "approval/Request", {"action": "git.push", "session": session, "expiresInSeconds": 60}
        )
    )

    await env.hub.approvals.sweep(now=time.time() + 61)

    assert (await env.call(laptop, "approval/Get", {"requestId": asked["requestId"]}))["state"] == "expired"


async def test_another_owner_cannot_see_the_request(env: Env) -> None:
    laptop, _, session = await setup(env)
    stranger = await env.agent("budi.phone", owner="budi")
    asked = await ask(env, laptop, session)

    with pytest.raises(RpcError) as hidden:
        await env.call(stranger, "approval/Get", {"requestId": asked["requestId"]})

    assert hidden.value.code == 4140


async def test_away_is_one_switch_per_owner_and_needs_a_push_device(env: Env) -> None:
    laptop, phone, _ = await setup(env)
    stranger = await env.agent("budi.laptop", owner="budi")

    with pytest.raises(RpcError) as no_push:
        await env.call(laptop, "approval/SetAway", {"away": True})
    async with env.hub.push.engine.begin() as conn:
        await conn.execute(
            push_subscriptions.insert().values(
                endpoint="https://push.example/p", agent_id="phone", p256dh="k", auth="a", created_at=0
            )
        )
    turned_on = await env.call(laptop, "approval/SetAway", {"away": True})
    seen_by_phone = await env.call(phone, "approval/Away")
    seen_by_stranger = await env.call(stranger, "approval/Away")
    await env.call(phone, "approval/SetAway", {"away": False})

    assert no_push.value.code == 4145
    assert turned_on == {"away": True, "pushDevices": 1}
    assert seen_by_phone["away"] is True and seen_by_stranger["away"] is False
    assert (await env.call(laptop, "approval/Away"))["away"] is False
