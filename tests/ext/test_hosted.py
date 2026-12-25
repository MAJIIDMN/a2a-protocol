"""Hosted agents through the inbox: send, receive, update, cancel, redelivery."""

from typing import Any

import anyio
import pytest

from a2a_protocol.ext.router import Caller
from tests.ext.conftest import HEADERS, Env, RpcError

pytestmark = pytest.mark.anyio


async def test_message_to_hosted_agent_reaches_its_inbox_and_updates_reach_the_sender(env: Env) -> None:
    alice, bob = await env.agent("vps.a"), await env.agent("laptop.b")

    sent = await env.send(alice, "laptop.b", "run the tests")
    task = sent["result"]["task"]
    assert task["status"]["state"] == "TASK_STATE_SUBMITTED"

    items = (await env.call(bob, "inbox/Poll", {}))["items"]
    assert [(i["kind"], i["from"], i["taskId"]) for i in items] == [("message", "vps.a", task["id"])]
    assert items[0]["message"]["parts"][0]["text"] == "run the tests"

    await env.call(bob, "inbox/Ack", {"itemIds": [items[0]["itemId"]]})
    await env.call(bob, "inbox/Update", {"taskId": task["id"], "status": {"state": "TASK_STATE_WORKING"}})
    await env.call(
        bob,
        "inbox/Update",
        {"taskId": task["id"], "artifact": {"artifactId": "r", "parts": [{"text": "12 passed"}]}},
    )
    await env.call(bob, "inbox/Update", {"taskId": task["id"], "status": {"state": "TASK_STATE_COMPLETED"}})

    with anyio.fail_after(5):
        while True:
            got = await env.http.post(
                "/agents/laptop.b/a2a",
                json={"jsonrpc": "2.0", "id": 2, "method": "GetTask", "params": {"id": task["id"]}},
                headers=HEADERS,
                auth=alice.auth,
            )
            state = got.json()["result"]["status"]["state"]
            if state == "TASK_STATE_COMPLETED":
                break
            await anyio.sleep(0.05)
    assert got.json()["result"]["artifacts"][0]["parts"][0]["text"] == "12 passed"
    assert (await env.call(bob, "inbox/Stats"))["pending"] == 0


async def test_only_the_addressed_agent_can_update_a_task(env: Env) -> None:
    alice, bob, eve = await env.agent("vps.a"), await env.agent("laptop.b"), await env.agent("laptop.eve")
    task = (await env.send(alice, "laptop.b", "hi"))["result"]["task"]

    with pytest.raises(RpcError) as e:
        await env.call(
            eve, "inbox/Update", {"taskId": task["id"], "status": {"state": "TASK_STATE_COMPLETED"}}
        )
    assert e.value.code == 4100
    assert (await env.call(eve, "inbox/Poll", {}))["items"] == []
    assert len((await env.call(bob, "inbox/Poll", {}))["items"]) == 1


async def test_terminal_task_cannot_change(env: Env) -> None:
    alice, bob = await env.agent("vps.a"), await env.agent("laptop.b")
    task = (await env.send(alice, "laptop.b", "hi"))["result"]["task"]
    await env.call(bob, "inbox/Update", {"taskId": task["id"], "status": {"state": "TASK_STATE_COMPLETED"}})
    await anyio.sleep(0.1)

    with pytest.raises(RpcError) as e:
        await env.call(bob, "inbox/Update", {"taskId": task["id"], "status": {"state": "TASK_STATE_WORKING"}})
    assert e.value.code == 4101


async def test_devices_of_different_owners_cannot_reach_each_other(env: Env) -> None:
    alice = await env.agent("vps.a")
    await env.agent("laptop.b", owner="someone")

    alone = await env.session(alice)
    refused = await env.send(alice, "laptop.b", "hi", contextId=alone)
    missing = await env.send(alice, "laptop.nobody", "hi", contextId=alone)

    assert refused["error"]["code"] == missing["error"]["code"] == 4003


async def first_streamed(env: Env, agent_id: str) -> list[int]:
    """Opens a stream, as a reconnecting device does, and returns the attempt of the first item."""
    caller = Caller(agent_id, frozenset({f"agent:{agent_id}"}), expires_at=2**31)
    events = await env.hub.inbox._subscribe(caller, {})
    got: list[int] = []
    with anyio.move_on_after(0.5):
        async for event in events:
            got.append(event.data["deliveryAttempt"])
            break
    await events.aclose()  # type: ignore[attr-defined]
    return got


async def test_unacked_items_are_redelivered_then_parked_and_the_task_fails(env: Env) -> None:
    env.hub.inbox.max_delivery_attempts = 2
    alice, bob = await env.agent("vps.a"), await env.agent("laptop.b")
    task = (await env.send(alice, "laptop.b", "hi"))["result"]["task"]

    polled = [len((await env.call(bob, "inbox/Poll", {}))["items"]) for _ in range(5)]
    attempts = [a for _ in range(3) for a in await first_streamed(env, "laptop.b")]

    assert polled == [1] * 5  # a poll only looks, so a busy poller never loses an item
    assert attempts == [1, 2]
    with anyio.fail_after(5):
        while True:
            got = await env.http.post(
                "/agents/laptop.b/a2a",
                json={"jsonrpc": "2.0", "id": 2, "method": "GetTask", "params": {"id": task["id"]}},
                headers=HEADERS,
                auth=alice.auth,
            )
            if got.json()["result"]["status"]["state"] == "TASK_STATE_FAILED":
                break
            await anyio.sleep(0.05)
    assert got.json()["result"]["metadata"]["inbox"] == {"reason": "undeliverable"}


async def test_cancel_reaches_the_hosted_agent(env: Env) -> None:
    alice, bob = await env.agent("vps.a"), await env.agent("laptop.b")
    task = (await env.send(alice, "laptop.b", "hi"))["result"]["task"]

    cancel = await env.http.post(
        "/agents/laptop.b/a2a",
        json={"jsonrpc": "2.0", "id": 3, "method": "CancelTask", "params": {"id": task["id"]}},
        headers=HEADERS,
        auth=alice.auth,
    )

    assert cancel.json()["result"]["status"]["state"] == "TASK_STATE_CANCELED"
    kinds = [i["kind"] for i in (await env.call(bob, "inbox/Poll", {}))["items"]]
    assert kinds == ["message", "cancel"]


async def test_subscribe_replays_pending_then_streams_new_items(env: Env) -> None:
    # httpx's ASGI transport buffers whole responses, so the stream is read from the inbox directly;
    # the uvicorn E2E suite covers it over HTTP.
    alice = await env.agent("vps.a")
    await env.agent("laptop.b")
    await env.send(alice, "laptop.b", "first")
    caller = Caller("laptop.b", frozenset({"agent:laptop.b"}), expires_at=2**31)

    texts = []
    with anyio.fail_after(5):
        events = await env.hub.inbox._subscribe(caller, {})
        async for event in events:
            texts.append(event.data["message"]["parts"][0]["text"])
            if len(texts) == 1:
                await env.send(alice, "laptop.b", "second")
            else:
                break
        await events.aclose()  # type: ignore[attr-defined]
    assert texts == ["first", "second"]


async def test_long_poll_wakes_up_on_a_new_item(env: Env) -> None:
    alice, bob = await env.agent("vps.a"), await env.agent("laptop.b")

    async def late_send() -> None:
        await anyio.sleep(0.2)
        await env.send(alice, "laptop.b", "late")

    with anyio.fail_after(5):
        async with anyio.create_task_group() as tg:
            tg.start_soon(late_send)
            polled = await env.call(bob, "inbox/Poll", {"waitSeconds": 3})
    assert [i["message"]["parts"][0]["text"] for i in polled["items"]] == ["late"]


async def test_poll_limits_are_checked(env: Env) -> None:
    bob = await env.agent("laptop.b")

    with pytest.raises(RpcError) as e:
        await env.call(bob, "inbox/Poll", {"limit": 0})

    assert e.value.code == 4103


async def test_hosted_card_is_public_and_signed_by_the_hub(env: Env) -> None:
    await env.agent("laptop.b")

    card = (await env.http.get("/agents/laptop.b/.well-known/agent-card.json")).json()

    assert card["supportedInterfaces"][0]["url"] == "https://hub.test/agents/laptop.b/a2a"
    assert card["signatures"]
    assert (await env.http.get("/agents/nobody/.well-known/agent-card.json")).status_code == 404


async def test_sender_can_answer_an_input_required_task(env: Env) -> None:
    alice, bob = await env.agent("vps.a"), await env.agent("laptop.b")
    task = (await env.send(alice, "laptop.b", "deploy?"))["result"]["task"]
    question = {
        "state": "TASK_STATE_INPUT_REQUIRED",
        "message": {"messageId": "q", "role": "ROLE_AGENT", "parts": [{"text": "which env?"}]},
    }
    await env.call(bob, "inbox/Update", {"taskId": task["id"], "status": question})
    await anyio.sleep(0.1)

    answer = await env.send(alice, "laptop.b", "staging", taskId=task["id"], contextId=task["contextId"])
    texts = [i["message"]["parts"][0]["text"] for i in (await env.call(bob, "inbox/Poll", {}))["items"]]
    await env.call(bob, "inbox/Update", {"taskId": task["id"], "status": {"state": "TASK_STATE_COMPLETED"}})

    assert "error" not in answer, answer
    assert texts == ["deploy?", "staging"]


async def test_long_poll_wakes_up_for_an_item_queued_while_it_looked(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    alice, bob = await env.agent("vps.a"), await env.agent("laptop.b")
    real, looks = env.hub.inbox.deliver, 0

    async def deliver(*args: Any, **kwargs: Any) -> Any:
        nonlocal looks
        found = await real(*args, **kwargs)
        looks += 1
        if looks == 1:  # the item lands after the first look and before the wait starts
            await env.send(alice, "laptop.b", "in between")
        return found

    monkeypatch.setattr(env.hub.inbox, "deliver", deliver)
    with anyio.fail_after(2):
        polled = await env.call(bob, "inbox/Poll", {"waitSeconds": 10})

    assert [i["message"]["parts"][0]["text"] for i in polled["items"]] == ["in between"]


async def test_a_task_left_open_frees_its_memory_and_still_takes_updates_and_replies(env: Env) -> None:
    # The SDK keeps an in-memory copy of every task until it ends; an agent that only acks never ends it.
    env.hub.inbox.live_idle_seconds = 0.2
    alice, bob = await env.agent("vps.a"), await env.agent("laptop.b")
    task = (await env.send(alice, "laptop.b", "fyi"))["result"]["task"]
    registry = env.hub.inbox._handlers[0]._active_task_registry

    with anyio.fail_after(5):
        while await registry.get(task["id"]) is not None:
            await anyio.sleep(0.05)
    await env.call(bob, "inbox/Update", {"taskId": task["id"], "status": {"state": "TASK_STATE_WORKING"}})
    reply = await env.send(alice, "laptop.b", "and this", taskId=task["id"], contextId=task["contextId"])
    await env.call(bob, "inbox/Update", {"taskId": task["id"], "status": {"state": "TASK_STATE_COMPLETED"}})
    got = await env.http.post(
        "/agents/laptop.b/a2a",
        json={"jsonrpc": "2.0", "id": 2, "method": "GetTask", "params": {"id": task["id"]}},
        headers=HEADERS,
        auth=alice.auth,
    )

    assert "error" not in reply, reply
    assert got.json()["result"]["status"]["state"] == "TASK_STATE_COMPLETED"
