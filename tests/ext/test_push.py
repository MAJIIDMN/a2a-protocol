"""push: browser devices subscribe, and their owner's approval requests reach them encrypted."""

import base64
import json
import logging
import os
from typing import Any

import http_ece
import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from a2a_protocol.server.sql import push_subscriptions
from tests.ext.conftest import Env, RpcError
from tests.ext.test_m5_m6 import ask_approval

pytestmark = pytest.mark.anyio


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class Browser:
    """A push subscription as a browser makes it, with the keys to read what arrives."""

    def __init__(self, endpoint: str) -> None:
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.auth = os.urandom(16)
        public = self.key.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
        )
        self.subscription = {"endpoint": endpoint, "keys": {"p256dh": b64(public), "auth": b64(self.auth)}}

    def read(self, body: bytes) -> Any:
        return json.loads(http_ece.decrypt(body, private_key=self.key, auth_secret=self.auth))


def push_service(env: Env, status: int = 201) -> list[httpx.Request]:
    sent: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(status)

    env.hub.push.http = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    return sent


async def test_the_owners_other_browsers_get_an_encrypted_push_for_an_approval_request(env: Env) -> None:
    sent = push_service(env)
    phone, stranger = await env.agent("phone"), await env.agent("budi.phone", owner="budi")
    browsers = {name: Browser(f"https://push.example/send/{name}") for name in ("phone", "vps", "budi")}
    await env.call(phone, "push/Subscribe", browsers["phone"].subscription)
    await env.call(stranger, "push/Subscribe", browsers["budi"].subscription)
    # The device that asks (vps.w, made by ask_approval) has a browser too, and must not hear itself.
    keys = browsers["vps"].subscription["keys"]
    async with env.hub.push.engine.begin() as conn:
        await conn.execute(
            push_subscriptions.insert().values(
                endpoint="https://push.example/send/vps", agent_id="vps.w", created_at=0, **keys
            )
        )

    await ask_approval(env)

    assert [str(r.url) for r in sent] == ["https://push.example/send/phone"]
    request = sent[0]
    note = browsers["phone"].read(request.content)
    token, key = request.headers["authorization"].removeprefix("vapid t=").split(", k=")
    vapid_key = (await env.call(phone, "push/Key"))["publicKey"]
    public = ec.EllipticCurvePublicKey.from_encoded_point(
        ec.SECP256R1(), base64.urlsafe_b64decode(vapid_key + "==")
    )
    claims = jwt.decode(token, public, algorithms=["ES256"], audience="https://push.example")
    assert key == vapid_key and claims["sub"] == "https://hub.test"
    assert request.headers["content-encoding"] == "aes128gcm" and int(request.headers["ttl"]) > 0
    assert note["requestId"] == "r1" and "git.push" in note["title"] and note["url"] == "/app"
    assert "Push 2 commits" in note["body"] and note["buttons"] is True


async def test_a_new_device_request_has_no_buttons_so_it_is_answered_in_the_app(env: Env) -> None:
    sent = push_service(env)
    phone, laptop = await env.agent("phone"), await env.agent("laptop")
    browser = Browser("https://push.example/send/phone")
    await env.call(phone, "push/Subscribe", browser.subscription)

    await env.call(laptop, "device/IssueEnrollmentCode")
    note = browser.read(sent[0].content)

    assert "device.add" in note["title"] and note["buttons"] is False


async def test_each_push_send_is_logged_without_the_endpoint(
    env: Env, caplog: pytest.LogCaptureFixture
) -> None:
    push_service(env)
    phone = await env.agent("phone")
    await env.call(phone, "push/Subscribe", Browser("https://push.example/send/secret-path").subscription)

    with caplog.at_level(logging.INFO, logger="a2a_protocol.ext.push"):
        await ask_approval(env)

    logged = [r.getMessage() for r in caplog.records]
    assert any("phone" in m and "201" in m for m in logged)
    assert not any("secret-path" in m for m in logged)


async def test_a_subscription_the_push_service_calls_gone_is_removed(env: Env) -> None:
    push_service(env, status=410)
    phone = await env.agent("phone")
    await env.call(phone, "push/Subscribe", Browser("https://push.example/send/old").subscription)

    await ask_approval(env)
    async with env.hub.push.engine.connect() as conn:
        left = (await conn.execute(push_subscriptions.select())).all()

    assert left == []


async def test_unsubscribe_removes_only_the_callers_subscription(env: Env) -> None:
    phone, tablet = await env.agent("phone"), await env.agent("tablet")
    browser = Browser("https://push.example/send/one")
    await env.call(phone, "push/Subscribe", browser.subscription)

    by_other = await env.call(tablet, "push/Unsubscribe", {"endpoint": browser.subscription["endpoint"]})
    by_owner = await env.call(phone, "push/Unsubscribe", {"endpoint": browser.subscription["endpoint"]})

    assert by_other == {"removed": 0} and by_owner == {"removed": 1}


@pytest.mark.parametrize(
    "change",
    [
        {"endpoint": "http://push.example/send/x"},
        {"endpoint": "https://localhost/send/x"},
        {"endpoint": "https://10.0.0.5/send/x"},
        {"keys": {"p256dh": "AAAA", "auth": b64(os.urandom(16))}},
        {"keys": None},
    ],
)
async def test_subscribe_refuses_what_is_not_a_browser_push_subscription(env: Env, change: dict) -> None:  # type: ignore[type-arg]
    phone = await env.agent("phone")
    subscription = {**Browser("https://push.example/send/x").subscription, **change}

    with pytest.raises(RpcError) as refused:
        await env.call(phone, "push/Subscribe", subscription)

    assert refused.value.code == 4401


async def test_push_key_says_when_the_hub_has_push_turned_off(env: Env) -> None:
    phone = await env.agent("phone")
    env.hub.push.vapid_key = None

    with pytest.raises(RpcError) as off:
        await env.call(phone, "push/Key")

    assert off.value.code == 4400


async def test_the_approval_app_is_served_with_a_strict_content_policy(env: Env) -> None:
    app = await env.http.get("/app")
    script = await env.http.get("/app.js")
    worker = await env.http.get("/sw.js")
    shared = await env.http.get("/hub.js")
    manifest = await env.http.get("/manifest.webmanifest")

    assert app.status_code == 200 and app.headers["content-type"].startswith("text/html")
    assert "script-src 'self'" in app.headers["content-security-policy"]
    assert script.headers["content-type"].startswith("text/javascript")
    assert worker.status_code == 200 and "showNotification" in worker.text
    assert 'importScripts("/hub.js")' in worker.text and "async function rpc" in shared.text
    assert manifest.json()["start_url"] == "/app"


async def test_a_key_exported_by_a_browser_enrolls_a_device(env: Env) -> None:
    _, code = await env.hub.devices.create_owner("majiid")
    key = ec.generate_private_key(ec.SECP256R1()).public_key().public_numbers()
    jwk = {
        "kty": "EC",
        "crv": "P-256",
        "x": b64(key.x.to_bytes(32, "big")),
        "y": b64(key.y.to_bytes(32, "big")),
        "ext": True,
        "key_ops": ["verify"],
    }

    enrolled = await env.http.post("/enroll", json={"code": code, "label": "phone", "publicJwk": jwk})

    assert enrolled.status_code == 201 and enrolled.json()["deviceName"] == "majiid.phone"


async def finish(env: Env, worker: Any, task_id: str, state: str, text: str, **metadata: Any) -> None:
    message = {"messageId": os.urandom(4).hex(), "role": "ROLE_AGENT", "parts": [{"text": text}]}
    if metadata:
        message["metadata"] = metadata
    status = {"state": state, "message": message}
    await env.call(worker, "inbox/Update", {"taskId": task_id, "status": status})


async def test_the_browser_that_sent_a_task_hears_when_it_ends_or_needs_an_answer(env: Env) -> None:
    sent = push_service(env)
    phone, laptop, worker = await env.agent("phone"), await env.agent("laptop"), await env.agent("vps.w")
    browsers = {name: Browser(f"https://push.example/send/{name}") for name in ("phone", "laptop")}
    await env.call(phone, "push/Subscribe", browsers["phone"].subscription)
    await env.call(laptop, "push/Subscribe", browsers["laptop"].subscription)
    task = (await env.send(phone, "vps.w", "run the tests"))["result"]["task"]

    await finish(env, worker, task["id"], "TASK_STATE_WORKING", "running")
    await finish(env, worker, task["id"], "TASK_STATE_INPUT_REQUIRED", "Which branch?")
    await finish(env, worker, task["id"], "TASK_STATE_COMPLETED", "All 12 tests pass. " + "x" * 300)

    assert [str(r.url) for r in sent] == ["https://push.example/send/phone"] * 2
    asked, done = (browsers["phone"].read(r.content) for r in sent)
    assert asked["type"] == "task" and asked["taskId"] == task["id"] and "answer" in asked["title"]
    assert asked["body"] == "Which branch?" and asked["url"] == f"/app#task={task['id']}"
    assert "vps.w" in done["title"] and done["body"].startswith("All 12 tests pass.")
    assert len(done["body"]) <= 200


async def test_an_approval_pause_is_pushed_once_as_an_approval(env: Env) -> None:
    sent = push_service(env)
    phone, worker = await env.agent("phone"), await env.agent("vps.w")
    browser = Browser("https://push.example/send/phone")
    await env.call(phone, "push/Subscribe", browser.subscription)
    task = (await env.send(phone, "vps.w", "push it"))["result"]["task"]

    pause = {"action": "git.push"}
    await finish(env, worker, task["id"], "TASK_STATE_INPUT_REQUIRED", "Push?", approval=pause)

    assert [browser.read(r.content)["type"] for r in sent] == ["approval"]
