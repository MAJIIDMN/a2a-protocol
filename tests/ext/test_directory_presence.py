"""directory and presence through the hub."""

import time

import pytest
import sqlalchemy as sa

from a2a_protocol.server.sql import presence
from tests.ext.conftest import Env, RpcError

pytestmark = pytest.mark.anyio


async def test_list_shows_only_agents_sharing_a_group(env: Env) -> None:
    a = await env.agent("vps.a", groups={"vps", "all"})
    await env.agent("vps.b", groups={"vps"})
    await env.agent("laptop.c", groups={"laptop"})

    ids = [e["agentId"] for e in (await env.call(a, "directory/List"))["entries"]]

    assert ids == ["vps.a", "vps.b"]


async def test_admin_sees_disabled_agents_others_do_not(env: Env) -> None:
    admin = await env.agent("hub.admin", groups=set(), scopes={"admin", "directory:read"})
    a = await env.agent("vps.a")
    await env.agent("vps.b")
    await env.hub.clients.disable("vps.b")

    seen_by_admin = {
        e["agentId"]: e.get("disabled", False) for e in (await env.call(admin, "directory/List"))["entries"]
    }
    seen_by_a = [e["agentId"] for e in (await env.call(a, "directory/List"))["entries"]]

    assert seen_by_admin["vps.b"] is True
    assert "vps.b" not in seen_by_a


async def test_get_accepts_aliases_and_hides_invisible_agents(env: Env) -> None:
    a = await env.agent("vps.a", groups={"vps"})
    await env.agent("vps.b", groups={"vps"})
    await env.agent("laptop.c", groups={"laptop"})
    await env.hub.directory.set_alias("b", "vps.b")

    entry = await env.call(a, "directory/Get", {"agentId": "b"})
    with pytest.raises(RpcError) as hidden:
        await env.call(a, "directory/Get", {"agentId": "laptop.c"})
    with pytest.raises(RpcError) as missing:
        await env.call(a, "directory/Get", {"agentId": "nobody"})

    assert entry["agentId"] == "vps.b" and entry["aliases"] == ["b"]
    assert entry["card"]["signatures"]
    assert hidden.value.error == missing.value.error
    assert hidden.value.code == 4120


async def test_resolve_and_paging(env: Env) -> None:
    a = await env.agent("vps.a")
    for i in range(3):
        await env.agent(f"vps.p{i}")

    resolved = await env.call(a, "directory/Resolve", {"agentIds": ["vps.p0", "ghost"]})
    first = await env.call(a, "directory/List", {"pageSize": 2})
    second = await env.call(a, "directory/List", {"pageSize": 2, "pageToken": first["nextPageToken"]})
    with pytest.raises(RpcError) as bad:
        await env.call(a, "directory/List", {"pageToken": "%%%"})

    assert [e["agentId"] for e in resolved["entries"]] == ["vps.p0"] and resolved["missing"] == ["ghost"]
    assert [e["agentId"] for e in first["entries"] + second["entries"]] == [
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

    assert [e["agentId"] for e in found["entries"]] == ["vps.jobs"]


async def test_heartbeat_then_silence_turns_offline(env: Env) -> None:
    a, b = await env.agent("vps.a"), await env.agent("vps.b")

    beat = await env.call(b, "presence/Heartbeat", {"status": "busy", "note": "tests", "activeTasks": 1})
    seen = await env.call(a, "presence/Get", {"agentIds": ["vps.b"]})
    entry = await env.call(a, "directory/Get", {"agentId": "vps.b"})
    async with env.hub.presence._engine.begin() as conn:
        await conn.execute(presence.update().values(last_seen=sa.literal(time.time() - 1000)))
    later = await env.call(a, "presence/Get", {"agentIds": ["vps.b"]})

    assert beat["status"] == "busy" and beat["note"] == "tests"
    assert seen["presence"][0]["status"] == "busy"
    assert entry["presence"] == "busy"
    assert later["presence"][0]["status"] == "offline"


async def test_agents_cannot_report_offline_or_speak_for_others(env: Env) -> None:
    a = await env.agent("vps.a")
    await env.agent("laptop.hidden", groups={"laptop"})

    with pytest.raises(RpcError) as e:
        await env.call(a, "presence/Heartbeat", {"status": "offline"})
    hidden = await env.call(a, "presence/Get", {"agentIds": ["laptop.hidden"]})

    assert e.value.code == 4180
    assert hidden == {"presence": []}
