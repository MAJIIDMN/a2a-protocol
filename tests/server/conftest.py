import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
from a2a.server.tasks import InMemoryTaskStore
from a2a.types import AgentCapabilities, AgentCard, AgentInterface, AgentSkill
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from a2a_protocol.auth import (
    AgentKey,
    AuthorizationServer,
    BearerAuth,
    InMemoryClientRegistry,
    InMemoryReplayCache,
    InMemoryRevocationList,
    TokenSource,
    TokenVerifier,
)
from a2a_protocol.ext.router import Extension
from a2a_protocol.server import EchoExecutor, create_hub_app

BASE = "https://hub.test"
TOKEN_URL = f"{BASE}/oauth/token"


MAX_FILE_BYTES = 6 * 1024 * 1024


@dataclass
class Hub:
    app: Starlette
    hub_key: AgentKey
    clients: InMemoryClientRegistry
    upload_dir: Path


def upload_route(upload_dir: Path) -> Route:
    """Stands in for the artifact-store upload: streams the body to disk chunk by chunk."""

    async def put(request: Request) -> JSONResponse:
        path = upload_dir / request.path_params["file_id"]
        with path.open("wb") as out:
            async for chunk in request.stream():
                out.write(chunk)
        return JSONResponse({"bytes": path.stat().st_size})

    return Route("/files/{file_id}", put, methods=["PUT"])


def build_hub(tmp_path: Path, extensions: Sequence[Extension] = (), **options: Any) -> Hub:
    hub_key = AgentKey.generate(kid="hub-2026-12")
    clients = InMemoryClientRegistry()
    revocations = InMemoryRevocationList()
    card = AgentCard(
        name="hub",
        description="Test hub",
        version="0.0.1",
        capabilities=AgentCapabilities(streaming=True),
        supported_interfaces=[
            AgentInterface(url=f"{BASE}/a2a", protocol_binding="JSONRPC", protocol_version="1.0")
        ],
        skills=[AgentSkill(id="echo", name="Echo", description="Returns the text it gets", tags=["test"])],
        default_input_modes=["text/plain"],
        default_output_modes=["text/plain"],
    )
    app = create_hub_app(
        card=card,
        signing_key=hub_key,
        auth_server=AuthorizationServer(
            issuer=BASE,
            token_endpoint=TOKEN_URL,
            audience=BASE,
            signing_key=hub_key,
            clients=clients,
            replay_cache=InMemoryReplayCache(),
        ),
        verifier=TokenVerifier(
            issuer=BASE, audience=BASE, keys=[hub_key.public_jwk()], revocations=revocations
        ),
        executor=EchoExecutor(),
        task_store=InMemoryTaskStore(),
        extra_routes=[upload_route(tmp_path)],
        max_file_bytes=MAX_FILE_BYTES,
        extensions=extensions,
        **options,
    )
    return Hub(app, hub_key, clients, tmp_path)


@pytest.fixture
def hub(tmp_path: Path) -> Hub:
    return build_hub(tmp_path)


@pytest.fixture
async def http(hub: Hub) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=hub.app), base_url=BASE) as client:
        yield client


AgentFactory = Callable[..., Awaitable[BearerAuth]]


def agent_factory(hub: Hub, http: httpx.AsyncClient) -> AgentFactory:
    """Registers an agent and returns httpx auth that acts as it."""

    async def make(agent_id: str, scopes: set[str] | None = None) -> BearerAuth:
        key = AgentKey.generate(kid=agent_id)
        await hub.clients.register(agent_id, [key.public_jwk()], scopes or {"tasks:send", "tasks:read"})
        return BearerAuth(TokenSource(key=key, token_url=TOKEN_URL, http=http))

    return make


@pytest.fixture
def agent(hub: Hub, http: httpx.AsyncClient) -> AgentFactory:
    return agent_factory(hub, http)


def rpc(method: str, params: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": str(uuid.uuid4()), "method": method, "params": params}


def send_message(text: str) -> dict[str, Any]:
    message = {"messageId": str(uuid.uuid4()), "role": "ROLE_USER", "parts": [{"text": text}]}
    return rpc("SendMessage", {"message": message})


A2A_HEADERS = {"A2A-Version": "1.0"}
