"""directory and presence through the hub."""

import time

import pytest
import sqlalchemy as sa

from a2a_protocol.server.sql import presence
from tests.ext.conftest import Env, RpcError

pytestmark = pytest.mark.anyio


async def test_list_shows_only_devices_of_the_same_owner(env: Env) -> None:
    a = await env.agent("vps.a")
    await env.agent("vps.b")
    await env.agent("laptop.c", owner="someone")

    ids = [e["deviceId"] for e in (await env.call(a, "directory/List"))["entries"]]

    assert ids == ["vps.a", "vps.b"]


async def test_admin_sees_disabled_devices_others_do_not(env: Env) -> None:
    admin = await env.agent("hub.admin", scopes={"admin", "directory:read"}, owner="operator")
    a = await env.agent("vps.a")
    await env.agent("vps.b")
    await env.hub.clients.disable("vps.b")

    seen_by_admin = {
        e["deviceId"]: e.get("disabled", False) for e in (await env.call(admin, "directory/List"))["entries"]
    }
    seen_by_a = [e["deviceId"] for e in (await env.call(a, "directory/List"))["entries"]]

    assert seen_by_admin["vps.b"] is True
    assert "vps.b" not in seen_by_a


async def test_get_hides_devices_of_other_owners(env: Env) -> None:
    a = await env.agent("vps.a")
    await env.agent("vps.b")
    await env.agent("laptop.c", owner="someone")

    entry = await env.call(a, "directory/Get", {"device": "tester.vps.b"})
    with pytest.raises(RpcError) as hidden:
        await env.call(a, "directory/Get", {"device": "laptop.c"})
    with pytest.raises(RpcError) as missing:
        await env.call(a, "directory/Get", {"device": "nobody"})

    assert entry["deviceId"] == "vps.b" and entry["deviceName"] == "tester.vps.b"
    assert entry["card"]["signatures"]
    assert hidden.value.error == missing.value.error
    assert hidden.value.code == 4120


async def test_resolve_and_paging(env: Env) -> None:
    a = await env.agent("vps.a")
    for i in range(3):
        await env.agent(f"vps.p{i}")

    resolved = await env.call(a, "directory/Resolve", {"devices": ["vps.p0", "ghost"]})
    first = await env.call(a, "directory/List", {"pageSize": 2})
    second = await env.call(a, "directory/List", {"pageSize": 2, "pageToken": first["nextPageToken"]})
    with pytest.raises(RpcError) as bad:
        await env.call(a, "directory/List", {"pageToken": "%%%"})

    assert [e["deviceId"] for e in resolved["entries"]] == ["vps.p0"] and resolved["missing"] == ["ghost"]
    assert [e["deviceId"] for e in first["entries"] + second["entries"]] == [
        "vps.a",
        "vps.p0",
        "vps.p1",
        "vps.p2",
    ]
    assert "nextPageToken" not in second
    assert bad.value.code == 4121


async def test_query_matches_card_text(env: Env) -> None:
    a = await env.agent("vps.a")
    await env.agent("vps.jobs")
    await env.hub.directory.set_card("vps.jobs", {"name": "Job hunter", "description": "Finds roles"})

    found = await env.call(a, "directory/List", {"query": "hunter"})

    assert [e["deviceId"] for e in found["entries"]] == ["vps.jobs"]


async def test_heartbeat_then_silence_turns_offline(env: Env) -> None:
    a, b = await env.agent("vps.a"), await env.agent("vps.b")

    beat = await env.call(b, "presence/Heartbeat", {"status": "busy", "note": "tests", "activeTasks": 1})
    seen = await env.call(a, "presence/Get", {"devices": ["vps.b"]})
    entry = await env.call(a, "directory/Get", {"device": "vps.b"})
    async with env.hub.presence._engine.begin() as conn:
        await conn.execute(presence.update().values(last_seen=sa.literal(time.time() - 1000)))
    later = await env.call(a, "presence/Get", {"devices": ["vps.b"]})

    assert beat["status"] == "busy" and beat["note"] == "tests"
    assert seen["presence"][0]["status"] == "busy"
    assert entry["presence"] == "busy"
    assert later["presence"][0]["status"] == "offline"


async def test_agents_cannot_report_offline_or_speak_for_others(env: Env) -> None:
    a = await env.agent("vps.a")
    await env.agent("laptop.hidden", owner="someone")

    with pytest.raises(RpcError) as e:
        await env.call(a, "presence/Heartbeat", {"status": "offline"})
    hidden = await env.call(a, "presence/Get", {"devices": ["laptop.hidden"]})

    assert e.value.code == 4180
    assert hidden == {"presence": []}
