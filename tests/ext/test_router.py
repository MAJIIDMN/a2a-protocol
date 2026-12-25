"""The extension router through the hub app: JSON-RPC on /a2a, REST on /ext/..., activation, errors, SSE."""

from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest

from a2a_protocol.ext.router import Caller, Event, Extension, ExtError, Method
from tests.server.conftest import A2A_HEADERS, BASE, AgentFactory, build_hub

pytestmark = pytest.mark.anyio

URI = "https://example.test/ext/demo/v1"


async def echo(caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
    if params.get("fail"):
        raise ExtError(4999, 409, "demo conflict", {"latest": 3})
    return {"caller": caller.agent_id, "params": params}


async def ticks(caller: Caller, params: dict[str, Any]) -> AsyncIterator[Event]:
    async def events() -> AsyncIterator[Event]:
        for i in range(int(params.get("n", 2))):
            yield Event("tick", {"i": i}, id=str(i))

    return events()


DEMO = Extension(
    uri=URI,
    description="demo",
    params={"x": 1},
    methods=[
        Method("demo/Echo", echo, scope="tasks:read"),
        Method("demo/Ticks", ticks, scope=None, stream=True),
    ],
)

HEADERS = {**A2A_HEADERS, "A2A-Extensions": URI}


@pytest.fixture
async def http(tmp_path: Any) -> AsyncIterator[httpx.AsyncClient]:
    hub = build_hub(tmp_path, extensions=[DEMO])
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=hub.app), base_url=BASE) as client:
        client.hub = hub  # type: ignore[attr-defined]
        yield client


@pytest.fixture
def agent(http: httpx.AsyncClient) -> AgentFactory:
    from tests.server.conftest import agent_factory

    return agent_factory(http.hub, http)  # type: ignore[attr-defined]


def rpc(method: str, params: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": 7, "method": method, "params": params}


async def test_json_rpc_call_reaches_the_handler_as_the_token_subject(
    http: httpx.AsyncClient, agent: AgentFactory
) -> None:
    response = await http.post(
        "/a2a",
        json=rpc("demo/Echo", {"a": 1, "agentId": "spoofed"}),
        headers=HEADERS,
        auth=await agent("vps.a"),
    )

    body = response.json()
    assert body["id"] == 7
    assert body["result"] == {"caller": "vps.a", "params": {"a": 1, "agentId": "spoofed"}}
    assert response.headers["A2A-Extensions"] == URI


async def test_rest_binding_uses_kebab_case_path(http: httpx.AsyncClient, agent: AgentFactory) -> None:
    response = await http.post("/ext/demo/echo", json={"a": 1}, headers=HEADERS, auth=await agent("vps.a"))

    assert response.status_code == 200
    assert response.json() == {"caller": "vps.a", "params": {"a": 1}}


async def test_method_without_activation_is_method_not_found(
    http: httpx.AsyncClient, agent: AgentFactory
) -> None:
    auth = await agent("vps.a")

    over_rpc = await http.post("/a2a", json=rpc("demo/Echo", {}), headers=A2A_HEADERS, auth=auth)
    over_rest = await http.post("/ext/demo/echo", json={}, headers=A2A_HEADERS, auth=auth)

    assert over_rpc.json()["error"]["code"] == -32601
    assert over_rest.status_code == 404


async def test_unknown_extension_method_is_method_not_found(
    http: httpx.AsyncClient, agent: AgentFactory
) -> None:
    response = await http.post("/a2a", json=rpc("demo/Nope", {}), headers=HEADERS, auth=await agent("vps.a"))

    assert response.json()["error"]["code"] == -32601


async def test_missing_scope_is_4003_and_403(http: httpx.AsyncClient, agent: AgentFactory) -> None:
    auth = await agent("vps.a", scopes={"tasks:send"})

    over_rpc = await http.post("/a2a", json=rpc("demo/Echo", {}), headers=HEADERS, auth=auth)
    over_rest = await http.post("/ext/demo/echo", json={}, headers=HEADERS, auth=auth)

    assert over_rpc.json()["error"]["code"] == 4003
    assert over_rest.status_code == 403
    assert over_rest.json()["error"]["code"] == 4003


async def test_extension_error_keeps_code_status_and_data(
    http: httpx.AsyncClient, agent: AgentFactory
) -> None:
    auth = await agent("vps.a")

    over_rpc = await http.post("/a2a", json=rpc("demo/Echo", {"fail": True}), headers=HEADERS, auth=auth)
    over_rest = await http.post("/ext/demo/echo", json={"fail": True}, headers=HEADERS, auth=auth)

    assert over_rpc.json()["error"] == {"code": 4999, "message": "demo conflict", "data": {"latest": 3}}
    assert over_rest.status_code == 409
    assert over_rest.json() == {"error": {"code": 4999, "message": "demo conflict", "data": {"latest": 3}}}


async def test_params_must_be_an_object(http: httpx.AsyncClient, agent: AgentFactory) -> None:
    response = await http.post("/ext/demo/echo", json=[1, 2], headers=HEADERS, auth=await agent("vps.a"))

    assert response.status_code == 400


async def test_core_methods_still_reach_the_sdk(http: httpx.AsyncClient, agent: AgentFactory) -> None:
    message = {"messageId": "m1", "role": "ROLE_USER", "parts": [{"text": "hi"}]}
    response = await http.post(
        "/a2a", json=rpc("SendMessage", {"message": message}), headers=HEADERS, auth=await agent("vps.a")
    )

    assert response.json()["result"]["task"]["status"]["state"] == "TASK_STATE_COMPLETED"


async def test_card_declares_the_extension(http: httpx.AsyncClient) -> None:
    card = (await http.get("/.well-known/agent-card.json")).json()

    assert {"uri": URI, "description": "demo", "params": {"x": 1}} in card["capabilities"]["extensions"]


async def test_stream_over_rest_is_sse(http: httpx.AsyncClient, agent: AgentFactory) -> None:
    async with http.stream(
        "POST", "/ext/demo/ticks", json={"n": 2}, headers=HEADERS, auth=await agent("vps.a")
    ) as response:
        text = (await response.aread()).decode()

    assert response.headers["content-type"].startswith("text/event-stream")
    assert "event: tick" in text
    assert 'data: {"i":1}' in text.replace(" ", "").replace("data:", "data: ")
    assert "id: 0" in text


async def test_stream_over_json_rpc_wraps_each_event(http: httpx.AsyncClient, agent: AgentFactory) -> None:
    async with http.stream(
        "POST", "/a2a", json=rpc("demo/Ticks", {"n": 1}), headers=HEADERS, auth=await agent("vps.a")
    ) as response:
        text = (await response.aread()).decode()

    assert '"jsonrpc":"2.0"' in text.replace(" ", "")
    assert '"result":{"i":0}' in text.replace(" ", "")


async def test_a_client_that_hangs_up_mid_body_is_not_a_server_error(
    http: httpx.AsyncClient, agent: AgentFactory
) -> None:
    auth = await agent("a1")
    token = await auth._tokens.token()
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    headers = [(b"authorization", f"Bearer {token}".encode()), (b"content-type", b"application/json")]
    for path in ("/a2a", "/ext/demo/echo"):
        scope = {
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
            "scheme": "https", "path": path, "raw_path": path.encode(), "query_string": b"",
            "root_path": "", "headers": [*headers, (b"a2a-extensions", URI.encode())],
            "server": ("hub.test", 443), "client": ("127.0.0.1", 1),
        }  # fmt: skip
        await http.hub.app(scope, receive, send)  # type: ignore[attr-defined]

    statuses = [m["status"] for m in sent if m["type"] == "http.response.start"]
    assert statuses and all(s < 500 for s in statuses), statuses
