"""Sessions: codes, membership, owner rights, and what membership gates in other extensions."""

import pytest

from tests.ext.conftest import Agent, Env, RpcError

pytestmark = pytest.mark.anyio


async def items(env: Env, agent: Agent, **params: object) -> list[dict]:  # type: ignore[type-arg]
    return list((await env.call(agent, "inbox/Poll", dict(params)))["items"])


async def test_a_device_of_another_owner_joins_with_the_code_and_they_can_talk(env: Env) -> None:
    laptop = await env.agent("laptop", owner="majiid")
    budi = await env.agent("budi-laptop", owner="budi")
    created = await env.call(laptop, "session/Create", {"slug": "brainstorm"})

    joined = await env.call(budi, "session/Join", {"code": created["code"]})
    entry = await env.call(budi, "directory/Get", {"device": "laptop"})
    sent = await env.send(budi, "laptop", "hello", contextId=joined["sessionId"])
    received = await items(env, laptop)

    assert created["session"]["sessionName"] == "majiid/brainstorm" and created["session"]["role"] == "owner"
    assert joined["role"] == "member" and joined["sessionId"] == created["session"]["sessionId"]
    assert entry["sharedSessions"] == [joined["sessionId"]]
    assert "result" in sent
    kinds = [(i["kind"], i.get("event", {}).get("type")) for i in received]
    assert kinds == [("event", "session.joined"), ("message", None)]
    assert received[1]["sessionName"] == "majiid/brainstorm" and received[1]["fromName"] == "budi.budi-laptop"


async def test_messages_need_a_session_both_devices_are_in(env: Env) -> None:
    laptop, vps = await env.agent("laptop"), await env.agent("vps")
    mine = await env.session(laptop)

    no_session = await env.send(laptop, "vps", "hi", contextId="")
    target_outside = await env.send(laptop, "vps", "hi", contextId=mine)
    sender_outside = await env.send(vps, "laptop", "hi", contextId=mine)

    assert no_session["error"]["code"] == 4285
    assert target_outside["error"]["code"] == 4283
    assert sender_outside["error"]["code"] == 4283


async def test_rotating_the_code_keeps_members_and_kills_the_old_code(env: Env) -> None:
    laptop = await env.agent("laptop", owner="majiid")
    a, b = await env.agent("a", owner="budi"), await env.agent("b", owner="budi")
    created = await env.call(laptop, "session/Create", {"slug": "s"})
    await env.call(a, "session/Join", {"code": created["code"]})

    rotated = await env.call(laptop, "session/Code", {"session": "s", "rotate": True})
    with pytest.raises(RpcError) as old:
        await env.call(b, "session/Join", {"code": created["code"]})
    await env.call(b, "session/Join", {"code": rotated["code"]})
    shown = await env.call(laptop, "session/Code", {"session": "majiid/s"})
    members = await env.call(a, "session/Members", {"session": "majiid/s"})

    assert old.value.code == 4281
    assert "code" not in shown and shown["codeExpiresAt"] == rotated["codeExpiresAt"]
    assert [m["deviceName"] for m in members["members"]] == ["majiid.laptop", "budi.a", "budi.b"]
    assert "revoked" not in members


async def test_revoked_member_is_cut_off_and_needs_a_newer_code(env: Env) -> None:
    laptop, budi = await env.agent("laptop", owner="majiid"), await env.agent("budi", owner="budi")
    created = await env.call(laptop, "session/Create", {"slug": "s"})
    session_id = created["session"]["sessionId"]
    await env.call(budi, "session/Join", {"code": created["code"]})
    await env.send(laptop, "budi", "pending work", contextId=session_id)

    recap = await env.call(laptop, "session/Revoke", {"session": "s", "device": "budi.budi"})
    left_waiting = await items(env, budi)
    refused = await env.send(budi, "laptop", "still here?", contextId=session_id)
    with pytest.raises(RpcError) as snapshot:
        await env.call(budi, "context/Latest", {"contextId": session_id})
    with pytest.raises(RpcError) as rejoin:
        await env.call(budi, "session/Join", {"code": created["code"]})
    fresh = await env.call(laptop, "session/Code", {"session": "s", "rotate": True})
    back = await env.call(budi, "session/Join", {"code": fresh["code"]})
    members = await env.call(laptop, "session/Members", {"session": "s"})

    assert [m["deviceId"] for m in recap["members"]] == ["laptop"]
    assert left_waiting == []
    assert refused["error"]["code"] == 4283
    assert snapshot.value.code == 4160
    assert rejoin.value.code == 4288
    assert back["role"] == "member"
    assert [r["deviceId"] for r in members["revoked"]] == ["budi"]


async def test_only_the_owner_device_manages_the_session(env: Env) -> None:
    laptop, vps = await env.agent("laptop"), await env.agent("vps")
    created = await env.call(laptop, "session/Create", {"slug": "s"})
    await env.call(vps, "session/Join", {"code": created["code"]})

    refused = []
    for method, params in (
        ("session/Code", {"rotate": True}),
        ("session/Revoke", {"device": "laptop"}),
        ("session/Rename", {"slug": "x"}),
        ("session/Transfer", {"device": "vps"}),
    ):
        with pytest.raises(RpcError) as e:
            await env.call(vps, method, {"session": "s", **params})
        refused.append(e.value.code)
    with pytest.raises(RpcError) as owner_leaves:
        await env.call(laptop, "session/Leave", {"session": "s"})
    renamed = await env.call(laptop, "session/Rename", {"session": "s", "slug": "renamed"})
    await env.call(vps, "session/Leave", {"session": "renamed"})
    with pytest.raises(RpcError) as gone:
        await env.call(vps, "session/Get", {"session": "renamed"})

    assert refused == [4282, 4282, 4282, 4282]
    assert owner_leaves.value.code == 4287
    assert renamed["sessionName"] == "tester/renamed"
    assert gone.value.code == 4280


async def test_transfer_to_another_owner_renames_and_refuses_a_taken_slug(env: Env) -> None:
    laptop, budi = await env.agent("laptop", owner="majiid"), await env.agent("budi", owner="budi")
    notes = await env.call(laptop, "session/Create", {"slug": "notes"})
    await env.call(budi, "session/Create", {"slug": "plans"})
    plans = await env.call(laptop, "session/Create", {"slug": "plans"})
    await env.call(budi, "session/Join", {"code": notes["code"]})
    await env.call(budi, "session/Join", {"code": plans["code"]})

    moved = await env.call(laptop, "session/Transfer", {"session": "notes", "device": "budi"})
    with pytest.raises(RpcError) as taken:
        await env.call(laptop, "session/Transfer", {"session": "majiid/plans", "device": "budi"})
    as_budi = await env.call(budi, "session/Get", {"session": "budi/notes"})

    assert moved["sessionName"] == "budi/notes" and moved["role"] == "member"
    assert as_budi["role"] == "owner"
    assert taken.value.code == 4284


async def test_ambiguous_short_names_list_the_candidates(env: Env) -> None:
    mine = await env.agent("m-1", owner="majiid", label="laptop")
    theirs = await env.agent("b-1", owner="budi", label="laptop")
    session_id = await env.session(theirs, "m-1")

    with pytest.raises(RpcError) as e:
        await env.call(mine, "directory/Get", {"device": "laptop"})
    by_full = await env.call(mine, "directory/Get", {"device": "budi.laptop"})

    assert e.value.code == 4010
    assert sorted(c["name"] for c in e.value.error["data"]["candidates"]) == ["budi.laptop", "majiid.laptop"]
    assert by_full["deviceId"] == "b-1" and by_full["sharedSessions"] == [session_id]


async def test_disabled_owner_device_hands_the_session_to_a_device_of_the_same_owner(env: Env) -> None:
    laptop, vps = await env.agent("laptop"), await env.agent("vps")
    budi = await env.agent("budi", owner="budi")
    mine = await env.session(laptop, "budi", "vps")
    lonely = await env.session(laptop, "budi")

    await env.hub.devices.disable("laptop")
    kept = await env.call(vps, "session/Get", {"session": mine})
    orphan = await env.call(budi, "session/Get", {"session": lonely})

    assert kept["ownerDeviceId"] == "vps" and kept["role"] == "owner"
    assert orphan["ownerDeviceId"] is None


async def test_inbox_filters_by_session_claims_on_first_ack_and_summarises(env: Env) -> None:
    laptop, vps = await env.agent("laptop"), await env.agent("vps")
    one, two = await env.session(laptop, "vps"), await env.session(laptop, "vps")
    await env.send(laptop, "vps", "a", contextId=one)
    await env.send(laptop, "vps", "b", contextId=two)
    await env.send(laptop, "vps", "c", contextId=two)

    summary = await env.call(vps, "inbox/Summary")
    only_two = await items(env, vps, sessions=[two])
    first = await env.call(vps, "inbox/Ack", {"itemIds": [only_two[0]["itemId"]], "client": "window-1"})
    second = await env.call(vps, "inbox/Ack", {"itemIds": [only_two[0]["itemId"]], "client": "window-2"})
    again = await env.call(vps, "inbox/Ack", {"itemIds": [only_two[0]["itemId"]], "client": "window-1"})
    stats = await env.call(vps, "inbox/Stats", {"sessions": [two]})

    assert [(s["sessionId"], s["pending"]) for s in summary["sessions"]] == [(one, 1), (two, 2)]
    assert [i["message"]["parts"][0]["text"] for i in only_two] == ["b", "c"]
    assert first == {"acked": [only_two[0]["itemId"]], "taken": []}
    assert second["acked"] == [] and second["taken"][0]["client"] == "window-1"
    assert again["acked"] == [only_two[0]["itemId"]]
    assert stats["pending"] == 1


async def test_an_archived_session_is_gone_for_everyone_until_the_owner_restores_it(env: Env) -> None:
    laptop, budi = await env.agent("laptop", owner="majiid"), await env.agent("budi", owner="budi")
    created = await env.call(laptop, "session/Create", {"slug": "old"})
    session_id = created["session"]["sessionId"]
    await env.call(budi, "session/Join", {"code": created["code"]})
    with pytest.raises(RpcError) as not_owner:
        await env.call(budi, "session/Archive", {"session": session_id})

    archived = await env.call(laptop, "session/Archive", {"session": "old"})
    listed = await env.call(laptop, "session/List")
    everything = await env.call(laptop, "session/List", {"includeArchived": True})
    refused = await env.send(budi, "laptop", "hi", contextId=session_id)
    budi_sees = await env.call(budi, "directory/List")
    with pytest.raises(RpcError) as rejoin:
        await env.call(budi, "session/Join", {"code": created["code"]})
    with pytest.raises(RpcError) as twice:
        await env.call(laptop, "session/Archive", {"session": "old"})
    restored = await env.call(laptop, "session/Archive", {"session": "old", "restore": True})
    talks_again = await env.send(budi, "laptop", "back", contextId=session_id)

    assert not_owner.value.code == 4282
    assert "archivedAt" in archived and listed["sessions"] == []
    assert [s["sessionName"] for s in everything["sessions"]] == ["majiid/old"]
    assert refused["error"]["code"] == 4283
    assert "majiid.laptop" not in [e["deviceName"] for e in budi_sees["entries"]]
    assert rejoin.value.code == 4281 and twice.value.code == 4289
    assert "archivedAt" not in restored and "result" in talks_again


async def test_items_of_an_archived_session_wait_hidden_until_it_is_restored(env: Env) -> None:
    laptop, budi = await env.agent("laptop", owner="majiid"), await env.agent("budi", owner="budi")
    created = await env.call(laptop, "session/Create", {"slug": "old"})
    session_id = created["session"]["sessionId"]
    await env.call(budi, "session/Join", {"code": created["code"]})
    await env.send(budi, "laptop", "left over", contextId=session_id)

    await env.call(laptop, "session/Archive", {"session": "old"})
    hidden = await items(env, laptop)
    hidden_summary = await env.call(laptop, "inbox/Summary")
    hidden_stats = await env.call(laptop, "inbox/Stats")
    await env.call(laptop, "session/Archive", {"session": "old", "restore": True})
    back = await items(env, laptop)

    assert hidden == [] and hidden_summary["sessions"] == [] and hidden_stats["pending"] == 0
    assert [i["message"]["parts"][0]["text"] for i in back if i["kind"] == "message"] == ["left over"]


async def test_a_revoked_device_loses_its_grants_and_handoff_offers(env: Env) -> None:
    laptop, vps = await env.agent("laptop"), await env.agent("vps")
    session = await env.session(laptop, "vps")
    await env.call(laptop, "approval/Grant", {"session": session, "device": "vps", "action": "git.push"})
    await env.call(laptop, "context/Snapshot", {"contextId": session, "markdown": "notes"})
    offer = await env.call(
        laptop, "handoff/Offer", {"contextId": session, "to": "vps", "summary": "s", "snapshotVersion": 1}
    )

    await env.call(laptop, "session/Revoke", {"session": session, "device": "vps"})
    grants = (await env.call(laptop, "approval/Grants"))["grants"]
    with pytest.raises(RpcError) as accept:
        await env.call(vps, "handoff/Respond", {"offerId": offer["offerId"], "decision": "accept"})

    assert [g["state"] for g in grants] == ["revoked"]
    assert accept.value.code == 4203
