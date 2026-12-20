"""The client and the server pieces wired together over ASGI, with no network."""

from collections.abc import AsyncIterator
from dataclasses import dataclass

import anyio
import httpx
import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from a2a_protocol.auth import (
    AgentKey,
    AuthorizationServer,
    BearerAuth,
    BearerAuthMiddleware,
    InMemoryClientRegistry,
    InMemoryReplayCache,
    InMemoryRevocationList,
    OAuthError,
    TokenSource,
    TokenVerifier,
    token_route,
)

from .conftest import AUDIENCE, ISSUER, TOKEN_URL, FakeClock

AGENT = "laptop.job-hunt"
BASE = "https://hub.test"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@dataclass
class Hub:
    app: Starlette
    revocations: InMemoryRevocationList
    clients: InMemoryClientRegistry
    token_requests: list[httpx.Request]


@pytest.fixture
def hub(clock: FakeClock) -> Hub:
    hub_key = AgentKey.generate(kid="hub-2026-12")
    clients = InMemoryClientRegistry()
    revocations = InMemoryRevocationList(clock)
    server = AuthorizationServer(
        issuer=ISSUER,
        token_endpoint=TOKEN_URL,
        audience=AUDIENCE,
        signing_key=hub_key,
        clients=clients,
        replay_cache=InMemoryReplayCache(clock),
        clock=clock,
    )
    verifier = TokenVerifier(
        issuer=ISSUER, audience=AUDIENCE, keys=[hub_key.public_jwk()], revocations=revocations, clock=clock
    )

    async def whoami(request: Request) -> JSONResponse:
        return JSONResponse({"agent": request.user.display_name, "scopes": sorted(request.auth.scopes)})

    async def card(request: Request) -> JSONResponse:
        return JSONResponse({"name": "hub"})

    app = Starlette(
        routes=[
            token_route(server, path="/oauth/token"),
            Route("/whoami", whoami),
            Route("/.well-known/agent-card.json", card),
        ]
    )
    app.add_middleware(
        BearerAuthMiddleware,
        verifier=verifier,
        public_paths=("/oauth/token", "/.well-known/agent-card.json"),
    )
    return Hub(app, revocations, clients, [])


@pytest.fixture
def agent_key(hub: Hub) -> AgentKey:
    key = AgentKey.generate(kid=AGENT)
    hub.clients.register(AGENT, [key.public_jwk()], {"tasks:read", "tasks:send"})
    return key


@pytest.fixture
async def http(hub: Hub) -> AsyncIterator[httpx.AsyncClient]:
    async def record(request: httpx.Request) -> None:
        if request.url.path == "/oauth/token":
            hub.token_requests.append(request)

    transport = httpx.ASGITransport(app=hub.app)
    async with httpx.AsyncClient(transport=transport, base_url=BASE, event_hooks={"request": [record]}) as c:
        yield c


def source(
    agent_key: AgentKey, http: httpx.AsyncClient, clock: FakeClock, scopes: list[str] | None = None
) -> TokenSource:
    return TokenSource(key=agent_key, token_url=TOKEN_URL, http=http, clock=clock, scopes=scopes)


@pytest.mark.anyio
async def test_agent_reaches_a_protected_route_as_itself(
    http: httpx.AsyncClient, agent_key: AgentKey, clock: FakeClock
) -> None:
    response = await http.get("/whoami", auth=BearerAuth(source(agent_key, http, clock)))

    assert response.status_code == 200
    assert response.json() == {"agent": AGENT, "scopes": ["tasks:read", "tasks:send"]}


@pytest.mark.anyio
async def test_token_is_reused_until_close_to_expiry_then_renewed(
    hub: Hub, http: httpx.AsyncClient, agent_key: AgentKey, clock: FakeClock
) -> None:
    auth = BearerAuth(source(agent_key, http, clock))

    for _ in range(3):
        assert (await http.get("/whoami", auth=auth)).status_code == 200
    assert len(hub.token_requests) == 1

    clock.advance(900 - 59)
    assert (await http.get("/whoami", auth=auth)).status_code == 200
    assert len(hub.token_requests) == 2


@pytest.mark.anyio
async def test_requested_scopes_are_sent(
    http: httpx.AsyncClient, agent_key: AgentKey, clock: FakeClock
) -> None:
    auth = BearerAuth(source(agent_key, http, clock, scopes=["tasks:read"]))

    assert (await http.get("/whoami", auth=auth)).json()["scopes"] == ["tasks:read"]


@pytest.mark.anyio
async def test_concurrent_callers_share_one_token_request(
    hub: Hub, http: httpx.AsyncClient, agent_key: AgentKey, clock: FakeClock
) -> None:
    tokens = source(agent_key, http, clock)
    results: list[str] = []

    async def fetch() -> None:
        results.append(await tokens.token())

    async with anyio.create_task_group() as tg:
        for _ in range(5):
            tg.start_soon(fetch)

    assert len(set(results)) == 1
    assert len(hub.token_requests) == 1


@pytest.mark.anyio
async def test_revoked_token_is_replaced_once_and_the_request_retried(
    hub: Hub, http: httpx.AsyncClient, agent_key: AgentKey, clock: FakeClock
) -> None:
    auth = BearerAuth(source(agent_key, http, clock))
    await http.get("/whoami", auth=auth)
    hub.revocations.revoke_agent(AGENT)
    clock.advance(1)

    response = await http.get("/whoami", auth=auth)

    assert response.status_code == 200
    assert len(hub.token_requests) == 2


@pytest.mark.anyio
async def test_missing_token_gets_401_with_a_bearer_challenge(http: httpx.AsyncClient) -> None:
    response = await http.get("/whoami")

    assert response.status_code == 401
    assert response.headers["www-authenticate"].startswith("Bearer")
    assert response.json()["error"] == "invalid_token"


@pytest.mark.anyio
async def test_public_paths_need_no_token(http: httpx.AsyncClient) -> None:
    assert (await http.get("/.well-known/agent-card.json")).status_code == 200


@pytest.mark.anyio
async def test_unregistered_agent_cannot_get_a_token(http: httpx.AsyncClient, clock: FakeClock) -> None:
    stranger = AgentKey.generate(kid="stranger")

    with pytest.raises(OAuthError) as exc:
        await source(stranger, http, clock).token()

    assert exc.value.error == "invalid_client"


@pytest.mark.anyio
async def test_token_endpoint_speaks_rfc_6749(http: httpx.AsyncClient) -> None:
    response = await http.post("/oauth/token", data={"grant_type": "password"})

    assert response.status_code == 400
    assert response.json()["error"] == "unsupported_grant_type"
    assert response.headers["cache-control"] == "no-store"
    assert (await http.get("/oauth/token")).status_code == 405


@pytest.mark.anyio
async def test_token_endpoint_rejects_json_and_repeated_parameters(http: httpx.AsyncClient) -> None:
    as_json = await http.post("/oauth/token", json={"grant_type": "client_credentials"})
    repeated = await http.post(
        "/oauth/token",
        content="grant_type=client_credentials&grant_type=client_credentials",
        headers={"content-type": "application/x-www-form-urlencoded"},
    )

    assert as_json.json()["error"] == "invalid_request"
    assert repeated.json()["error"] == "invalid_request"
