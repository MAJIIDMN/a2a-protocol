"""budget: daily limits a device spends against; schedule: tasks the hub sends on a device's behalf."""

import time
from datetime import datetime

import pytest

from tests.ext.conftest import Env, RpcError

pytestmark = pytest.mark.anyio


async def test_a_device_spends_until_the_limit_its_owner_set(env: Env) -> None:
    laptop, vps = await env.agent("laptop", owner="majiid"), await env.agent("vps", owner="majiid")
    budi = await env.agent("budi", owner="budi")
    session = await env.session(laptop, "vps", "budi")

    unlimited = await env.call(vps, "budget/Spend", {"session": session})
    with pytest.raises(RpcError) as stranger:
        await env.call(budi, "budget/Set", {"session": session, "device": "vps", "unitsPerDay": 1})
    limit = await env.call(laptop, "budget/Set", {"session": session, "device": "vps", "unitsPerDay": 2})
    second = await env.call(vps, "budget/Spend", {"session": session})
    with pytest.raises(RpcError) as third:
        await env.call(vps, "budget/Spend", {"session": session})
    seen = await env.call(vps, "budget/Get", {"session": session})
    cleared = await env.call(laptop, "budget/Set", {"session": session, "device": "vps", "unitsPerDay": None})

    assert unlimited["unitsPerDay"] is None and unlimited["usedToday"] == 1
    assert stranger.value.code == 4301
    assert limit["unitsPerDay"] == 2 and limit["remaining"] == 1
    assert second["remaining"] == 0
    assert third.value.code == 4300 and third.value.error["data"]["unitsPerDay"] == 2
    assert seen["usedToday"] == 2 and seen["resetsAt"].endswith("T00:00:00Z")
    assert cleared["unitsPerDay"] is None


async def test_usage_starts_over_each_utc_day(env: Env) -> None:
    laptop = await env.agent("laptop")
    session = await env.session(laptop)
    await env.call(laptop, "budget/Set", {"session": session, "unitsPerDay": 1})
    today = time.time()

    await env.hub.budgets.spend(session, "laptop", 1, now=today)
    tomorrow = await env.hub.budgets.spend(session, "laptop", 1, now=today + 86400)

    assert tomorrow["usedToday"] == 1


async def test_a_schedule_sends_its_task_each_interval_until_deleted(env: Env) -> None:
    laptop, vps = await env.agent("laptop"), await env.agent("vps")
    session = await env.session(laptop, "vps")
    with pytest.raises(RpcError) as too_often:
        await env.call(
            laptop, "schedule/Create", {"session": session, "to": "vps", "text": "x", "intervalSeconds": 5}
        )
    with pytest.raises(RpcError) as no_zone:  # which zone 09:00 means is the caller's to say
        await env.call(
            laptop,
            "schedule/Create",
            {"session": session, "to": "vps", "text": "x", "at": "2030-01-01T09:00"},
        )

    created = await env.call(
        laptop,
        "schedule/Create",
        {"session": session, "to": "vps", "text": "check new jobs", "intervalSeconds": 3600},
    )
    start = time.time()
    early = await env.hub.schedules.fire_due(now=start)
    late = await env.hub.schedules.fire_due(now=start + 3 * 3600 + 60)  # the hub slept through two runs
    items = (await env.call(vps, "inbox/Poll"))["items"]
    listed = (await env.call(vps, "schedule/List"))["schedules"]
    deleted = await env.call(vps, "schedule/Delete", {"scheduleId": created["scheduleId"]})
    after = await env.hub.schedules.fire_due(now=start + 10 * 3600)

    assert too_often.value.code == no_zone.value.code == 4322
    assert early == 0 and late == 1 and after == 0
    assert [i["message"]["parts"][0]["text"] for i in items] == ["check new jobs"]
    assert items[0]["message"]["metadata"]["schedule"]["scheduleId"] == created["scheduleId"]
    assert listed[0]["runs"] == 1 and listed[0]["lastTaskId"] == items[0]["taskId"]
    next_run = datetime.fromisoformat(listed[0]["nextRunAt"].replace("Z", "+00:00")).timestamp()
    assert next_run > start + 3 * 3600 + 60
    assert deleted["state"] == "stopped" and deleted["stoppedReason"] == "deleted by tester.vps"


async def test_a_one_shot_runs_once_and_stops_when_the_target_leaves(env: Env) -> None:
    laptop, vps = await env.agent("laptop"), await env.agent("vps")
    session = await env.session(laptop, "vps")
    once = await env.call(
        laptop,
        "schedule/Create",
        {"session": session, "to": "vps", "text": "once", "at": "2020-01-01T00:00:00Z"},
    )
    repeat = await env.call(
        laptop, "schedule/Create", {"session": session, "to": "vps", "text": "again", "intervalSeconds": 600}
    )

    await env.hub.schedules.fire_due()
    await env.call(vps, "session/Leave", {"session": session})
    await env.hub.schedules.fire_due(now=time.time() + 700)
    ended = {
        s["scheduleId"]: s
        for s in (await env.call(laptop, "schedule/List", {"includeEnded": True}))["schedules"]
    }

    assert ended[once["scheduleId"]]["state"] == "done" and ended[once["scheduleId"]]["runs"] == 1
    assert ended[repeat["scheduleId"]]["stoppedReason"] == "the target left the session"
