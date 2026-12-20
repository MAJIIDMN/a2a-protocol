"""Run a hub for the A2A TCK on localhost, with throwaway keys and in-memory storage.

The TCK 1.0 alpha clients send no credentials, so a thin wrapper adds a real hub-issued bearer token
to every request. Requests still pass through the hub's own token check and scope rules.
"""

from __future__ import annotations

import argparse
import asyncio

import uvicorn
from a2a.server.tasks import InMemoryTaskStore
from a2a.types import (
    AgentCapabilities,
    AgentCard,
    AgentInterface,
    AgentSkill,
    HTTPAuthSecurityScheme,
    SecurityRequirement,
    SecurityScheme,
    StringList,
)
from starlette.types import ASGIApp, Receive, Scope, Send

from a2a_protocol.auth import (
    AgentKey,
    AuthorizationServer,
    InMemoryClientRegistry,
    InMemoryReplayCache,
    InMemoryRevocationList,
    TokenVerifier,
    client_assertion,
)
from a2a_protocol.auth.server import ASSERTION_TYPE
from a2a_protocol.server import create_hub_app
from a2a_protocol.server.app import REST_PREFIX, RPC_PATH
from conformance.tck_executor import TckExecutor

TCK_AGENT = "tck"
TOKEN_TTL = 3600  # longer than a full TCK run, so the static token never expires mid-run


def card(base: str) -> AgentCard:
    return AgentCard(
        name="a2a-protocol conformance hub",
        description="Hub app factory serving the A2A TCK executor",
        version="0.0.0",
        supported_interfaces=[
            AgentInterface(url=f"{base}{RPC_PATH}", protocol_binding="JSONRPC", protocol_version="1.0"),
            AgentInterface(url=f"{base}{REST_PREFIX}", protocol_binding="HTTP+JSON", protocol_version="1.0"),
        ],
        capabilities=AgentCapabilities(streaming=True, push_notifications=False),
        default_input_modes=["text"],
        default_output_modes=["text"],
        skills=[AgentSkill(id="tck", name="TCK", description="Answers TCK test messages", tags=["tck"])],
        security_schemes={
            "bearer": SecurityScheme(
                http_auth_security_scheme=HTTPAuthSecurityScheme(scheme="Bearer", bearer_format="JWT")
            )
        },
        security_requirements=[SecurityRequirement(schemes={"bearer": StringList(list=[])})],
    )


def with_token(app: ASGIApp, token: str) -> ASGIApp:
    async def wrapped(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            headers = [(k, v) for k, v in scope["headers"] if k != b"authorization"]
            scope = {**scope, "headers": [*headers, (b"authorization", f"Bearer {token}".encode())]}
        await app(scope, receive, send)

    return wrapped


async def main(port: int) -> None:
    base = f"http://localhost:{port}"
    hub_key = AgentKey.generate(kid="conformance-hub")
    tck_key = AgentKey.generate(kid=TCK_AGENT)
    clients = InMemoryClientRegistry()
    await clients.register(TCK_AGENT, [tck_key.public_jwk()], {"tasks:send", "tasks:read"})
    auth_server = AuthorizationServer(
        issuer=base,
        token_endpoint=f"{base}/oauth/token",
        audience=base,
        signing_key=hub_key,
        clients=clients,
        replay_cache=InMemoryReplayCache(),
        token_ttl=TOKEN_TTL,
    )
    form = {
        "grant_type": "client_credentials",
        "client_assertion_type": ASSERTION_TYPE,
        "client_assertion": client_assertion(tck_key, auth_server.token_endpoint),
    }
    token = (await auth_server.issue_token(form)).access_token

    app = create_hub_app(
        card=card(base),
        signing_key=hub_key,
        auth_server=auth_server,
        verifier=TokenVerifier(
            issuer=base, audience=base, keys=[hub_key.public_jwk()], revocations=InMemoryRevocationList()
        ),
        executor=TckExecutor(),
        task_store=InMemoryTaskStore(),
    )
    await uvicorn.Server(
        uvicorn.Config(with_token(app, token), host="127.0.0.1", port=port, log_level="warning")
    ).serve()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=9999)
    args = parser.parse_args()
    asyncio.run(main(args.port))
