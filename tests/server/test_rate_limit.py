from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from a2a_protocol.server.limits import RateLimitMiddleware

from .conftest import A2A_HEADERS, BASE, agent_factory, build_hub, send_message

pytestmark = pytest.mark.anyio


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def as_agent(app: ASGIApp) -> ASGIApp:
    """Stands in for the bearer middleware: the X-Agent header becomes the verified user."""

    async def wrapped(scope: Scope, receive: Receive, send: Send) -> None:
        agent = dict(scope["headers"]).get(b"x-agent")
        if agent:
            scope["user"] = SimpleNamespace(identity=agent.decode())
        await app(scope, receive, send)

    return wrapped


def client(clock: Clock, per_minute: int = 60, burst: int = 2) -> httpx.AsyncClient:
    async def ok(request: Request) -> PlainTextResponse:
        return PlainTextResponse("ok")

    app = Starlette(routes=[Route("/", ok)])
    limited = RateLimitMiddleware(app, per_minute=per_minute, burst=burst, clock=clock)
    return httpx.AsyncClient(transport=httpx.ASGITransport(as_agent(limited)), base_url="http://hub")


async def test_agent_over_its_burst_gets_429_with_retry_after() -> None:
    async with client(Clock()) as http:
        codes = [(await http.get("/", headers={"x-agent": "vps.a"})).status_code for _ in range(3)]
        last = await http.get("/", headers={"x-agent": "vps.a"})

    assert codes == [200, 200, 429]
    assert last.json() == {"error": "rate_limited"}
    assert last.headers["retry-after"] == "1"


async def test_each_agent_has_its_own_bucket() -> None:
    async with client(Clock()) as http:
        for _ in range(2):
            await http.get("/", headers={"x-agent": "vps.a"})
        other = await http.get("/", headers={"x-agent": "vps.b"})

    assert other.status_code == 200


async def test_bucket_refills_over_time() -> None:
    clock = Clock()
    async with client(clock) as http:
        for _ in range(2):
            await http.get("/", headers={"x-agent": "vps.a"})
        clock.now += 1  # 60 per minute: one request back each second
        again = await http.get("/", headers={"x-agent": "vps.a"})

    assert again.status_code == 200


async def test_requests_without_an_agent_share_a_bucket_per_client_address() -> None:
    async with client(Clock()) as http:
        codes = [(await http.get("/")).status_code for _ in range(3)]

    assert codes == [200, 200, 429]


async def test_zero_per_minute_turns_the_limit_off() -> None:
    async with client(Clock(), per_minute=0) as http:
        codes = {(await http.get("/", headers={"x-agent": "vps.a"})).status_code for _ in range(10)}

    assert codes == {200}


async def test_hub_limits_each_verified_agent(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, rate_per_minute=60, rate_burst=3)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(hub.app), base_url=BASE) as http:
        a, b = agent_factory(hub, http), agent_factory(hub, http)
        auth_a, auth_b = await a("vps.a"), await b("vps.b")
        codes = [
            (await http.post("/a2a", json=send_message("hi"), headers=A2A_HEADERS, auth=auth_a)).status_code
            for _ in range(4)
        ]
        other = await http.post("/a2a", json=send_message("hi"), headers=A2A_HEADERS, auth=auth_b)

    assert codes == [200, 200, 200, 429]
    assert other.status_code == 200
