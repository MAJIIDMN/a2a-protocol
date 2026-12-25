"""Owners, enrollment, the device extension, name resolution and owner visibility."""

import time

import jwt
import pytest
import sqlalchemy as sa

from a2a_protocol.auth import AgentKey, BearerAuth, OAuthError, TokenSource
from a2a_protocol.server.sql import enrollment_codes
from tests.ext.conftest import BASE, Agent, Env, RpcError

pytestmark = pytest.mark.anyio


async def enroll(env: Env, code: str, label: str, key: AgentKey | None = None) -> tuple[int, dict]:
    key = key or AgentKey.generate(kid="pending")
    body = {"code": code, "label": label, "publicJwk": key.public_jwk()}
    response = await env.http.post("/enroll", json=body)
    return response.status_code, response.json()


def as_device(env: Env, device_id: str, key: AgentKey) -> Agent:
    tokens = TokenSource(key=key, token_url=f"{BASE}/oauth/token", http=env.http)
    return Agent(device_id, BearerAuth(tokens), key)


async def shut_out(env: Env, agent: Agent) -> bool:
    """True when the hub refuses the device: its token is rejected and no new one is issued."""
    try:
        await env.call(agent, "device/List")
    except OAuthError:
        return True
    return False


async def enrolled(env: Env, code: str, label: str) -> Agent:
    key = AgentKey.generate(kid="pending")
    status, body = await enroll(env, code, label, key)
    assert status == 201, body
    return as_device(env, body["deviceId"], AgentKey(body["deviceId"], key.alg, key.private_key))


async def admin_code(env: Env, handle: str) -> str:
    owner = await env.hub.devices.owner(handle)
    return (await env.hub.devices.issue_code(owner["ownerId"], "admin"))[0]


async def device_code(env: Env, issuer: Agent, approver: Agent) -> str:
    """A code issued by one device and approved on another, as the owner does on the phone."""
    issued = await env.call(issuer, "device/IssueEnrollmentCode")
    await env.call(approver, "approval/Decide", {"requestId": issued["requestId"], "decision": "approve"})
    return str(issued["code"])


async def test_first_device_enrolls_with_the_admin_code(env: Env) -> None:
    owner, code = await env.hub.devices.create_owner("majiid")

    laptop = await enrolled(env, code, "laptop")
    token = await TokenSource(key=laptop.key, token_url=f"{BASE}/oauth/token", http=env.http).token()
    devices = (await env.call(laptop, "device/List"))["devices"]

    assert laptop.id.startswith("dev_") and len(laptop.id) == 16
    assert jwt.decode(token, options={"verify_signature": False})["owner"] == owner["ownerId"]
    assert [(d["deviceId"], d["deviceName"], d["enrolledBy"]) for d in devices] == [
        (laptop.id, "majiid.laptop", "admin")
    ]


async def test_enroll_refuses_bad_requests(env: Env) -> None:
    _, code = await env.hub.devices.create_owner("majiid")
    _, expired = await env.hub.devices.create_owner("budi")
    budi = await env.hub.devices.owner("budi")
    async with env.hub.devices.engine.begin() as conn:
        stale = enrollment_codes.update().where(enrollment_codes.c.owner_id == budi["ownerId"])
        await conn.execute(stale.values(expires_at=time.time() - 1))
    private = AgentKey.generate(kid="x")
    with_private_part = {**private.public_jwk(), "d": "secret"}

    bad_label = await enroll(env, code, "Laptop!")
    body = {"code": code, "label": "a", "publicJwk": with_private_part}
    private_key = await env.http.post("/enroll", json=body)
    ok = await enroll(env, code, "laptop")
    reused = await enroll(env, code, "desk")
    old = await enroll(env, expired, "desk")
    unknown = await enroll(env, "enr_nothing", "desk")

    assert bad_label == (400, {"error": "invalid_label"})
    assert (private_key.status_code, private_key.json()) == (400, {"error": "invalid_key"})
    assert ok[0] == 201
    assert reused == old == unknown == (400, {"error": "invalid_code"})


async def test_a_device_issued_code_works_only_after_another_device_approves(env: Env) -> None:
    _, code = await env.hub.devices.create_owner("majiid")
    laptop = await enrolled(env, code, "laptop")
    phone = await enrolled(env, await admin_code(env, "majiid"), "phone")
    issued = await env.call(laptop, "device/IssueEnrollmentCode")
    refused = await env.call(laptop, "device/IssueEnrollmentCode")

    early = await enroll(env, issued["code"], "vps")
    with pytest.raises(RpcError) as own:
        await env.call(laptop, "approval/Decide", {"requestId": issued["requestId"], "decision": "approve"})
    asked = await env.call(phone, "approval/Get", {"requestId": issued["requestId"]})
    await env.call(phone, "approval/Decide", {"requestId": issued["requestId"], "decision": "approve"})
    await env.call(phone, "approval/Decide", {"requestId": refused["requestId"], "decision": "reject"})

    assert (issued["state"], asked["action"], asked["state"]) == ("pending", "device.add", "pending")
    assert early == (400, {"error": "code_not_approved"})
    assert own.value.code == 4142
    assert (await enroll(env, issued["code"], "vps"))[0] == 201
    assert await enroll(env, refused["code"], "desk") == (400, {"error": "code_not_approved"})


async def test_a_device_revokes_an_unused_invite_approved_or_not(env: Env) -> None:
    _, code = await env.hub.devices.create_owner("majiid")
    _, budi_code = await env.hub.devices.create_owner("budi")
    laptop = await enrolled(env, code, "laptop")
    phone = await enrolled(env, await admin_code(env, "majiid"), "phone")
    budi = await enrolled(env, budi_code, "laptop")
    approved = await env.call(laptop, "device/IssueEnrollmentCode")
    await env.call(phone, "approval/Decide", {"requestId": approved["requestId"], "decision": "approve"})
    pending = await env.call(laptop, "device/IssueEnrollmentCode")

    with pytest.raises(RpcError) as foreign:
        await env.call(budi, "device/RevokeEnrollmentCode", {"requestId": approved["requestId"]})
    first = await env.call(phone, "device/RevokeEnrollmentCode", {"requestId": approved["requestId"]})
    second = await env.call(laptop, "device/RevokeEnrollmentCode", {"requestId": pending["requestId"]})
    asked = await env.call(phone, "approval/Get", {"requestId": pending["requestId"]})

    assert foreign.value.code == 4263
    assert first == second == {"revoked": True}
    assert asked["state"] == "rejected"
    assert await enroll(env, approved["code"], "vps") == (400, {"error": "invalid_code"})
    assert await enroll(env, pending["code"], "desk") == (400, {"error": "invalid_code"})


async def test_enrolled_device_adds_another_and_owners_stay_apart(env: Env) -> None:
    _, code = await env.hub.devices.create_owner("majiid")
    _, budi_code = await env.hub.devices.create_owner("budi")
    laptop = await enrolled(env, code, "laptop")
    phone = await enrolled(env, await admin_code(env, "majiid"), "phone")
    budi = await enrolled(env, budi_code, "laptop")

    vps = await enrolled(env, await device_code(env, laptop, phone), "vps")
    taken = await enroll(env, await device_code(env, laptop, phone), "vps")
    seen = [e["deviceName"] for e in (await env.call(laptop, "directory/List"))["entries"]]
    with pytest.raises(RpcError) as hidden:
        await env.call(laptop, "directory/Get", {"device": budi.id})

    assert seen == ["majiid.laptop", "majiid.phone", "majiid.vps"]
    assert (await env.call(vps, "device/List"))["devices"][2]["enrolledBy"] == laptop.id
    assert taken == (400, {"error": "name_taken"})
    assert hidden.value.code == 4120


async def test_devices_resolve_by_id_full_name_and_label(env: Env) -> None:
    _, code = await env.hub.devices.create_owner("majiid")
    laptop = await enrolled(env, code, "laptop")
    vps = await enrolled(env, await admin_code(env, "majiid"), "vps")
    await enrolled(env, await admin_code(env, "majiid"), "vps.backup")

    by_full = await env.call(laptop, "directory/Get", {"device": "majiid.vps"})
    by_label = await env.call(laptop, "directory/Get", {"device": "vps"})
    by_id = await env.call(laptop, "directory/Get", {"device": vps.id})

    assert by_full["deviceId"] == by_label["deviceId"] == by_id["deviceId"] == vps.id
    assert by_id["ownerHandle"] == "majiid" and by_id["sharedSessions"] == []


async def test_rename_disable_and_wrong_owner(env: Env) -> None:
    _, code = await env.hub.devices.create_owner("majiid")
    _, budi_code = await env.hub.devices.create_owner("budi")
    laptop = await enrolled(env, code, "laptop")
    vps = await enrolled(env, await admin_code(env, "majiid"), "vps")
    budi = await enrolled(env, budi_code, "laptop")

    renamed = await env.call(laptop, "device/Rename", {"device": "vps", "label": "server"})
    with pytest.raises(RpcError) as foreign:
        await env.call(budi, "device/Disable", {"device": vps.id})
    disabled = await env.call(laptop, "device/Disable", {"device": "server"})

    assert renamed["deviceName"] == "majiid.server"
    assert foreign.value.code == 4260
    assert disabled["disabled"] is True
    assert await shut_out(env, vps)


async def test_rotate_key_replaces_the_old_key(env: Env) -> None:
    _, code = await env.hub.devices.create_owner("majiid")
    laptop = await enrolled(env, code, "laptop")
    fresh = AgentKey.generate(kid="pending")

    rotated = await env.call(laptop, "device/RotateKey", {"publicJwk": fresh.public_jwk(), "revokeOld": True})
    again = as_device(env, laptop.id, AgentKey(laptop.id, fresh.alg, fresh.private_key))

    assert rotated["keyIds"] == [laptop.id]
    assert (await env.call(again, "device/List"))["devices"][0]["deviceId"] == laptop.id
    assert await shut_out(env, laptop)


async def test_disabling_an_owner_stops_its_devices(env: Env) -> None:
    _, code = await env.hub.devices.create_owner("majiid")
    laptop = await enrolled(env, code, "laptop")
    await env.call(laptop, "device/List")

    await env.hub.devices.disable_owner("majiid")
    async with env.hub.devices.engine.connect() as conn:
        codes = (await conn.execute(sa.select(sa.func.count()).select_from(enrollment_codes))).scalar()

    assert await shut_out(env, laptop)
    assert codes == 1


async def test_an_invite_link_opened_in_a_browser_shows_how_to_use_it(env: Env) -> None:
    enroll = await env.http.get("/enroll")
    join = await env.http.get("/join")

    assert enroll.status_code == 200 and "a2a setup AGENT --invite" in enroll.text
    assert join.status_code == 200 and "a2a session join" in join.text
