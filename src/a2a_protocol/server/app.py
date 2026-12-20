"""Starlette app for an A2A hub: the a2a-sdk routes behind hub auth."""

from __future__ import annotations

from collections.abc import Sequence

from a2a.plugins.manager import sequential
from a2a.server.agent_execution import AgentExecutor
from a2a.server.context import ServerCallContext
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes, create_rest_routes
from a2a.server.routes.common import DefaultServerCallContextBuilder
from a2a.server.tasks import TaskStore
from a2a.types import AgentCard
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import BaseRoute, Route

from a2a_protocol.auth import (
    AgentKey,
    AuthorizationServer,
    BearerAuthMiddleware,
    TokenVerifier,
    sign_card,
    token_route,
)
from a2a_protocol.server.access_log import AccessLogMiddleware
from a2a_protocol.server.limits import BodyLimitMiddleware
from a2a_protocol.server.scopes import ScopePlugin

CARD_PATH = "/.well-known/agent-card.json"
TOKEN_PATH = "/oauth/token"
HEALTH_PATH = "/healthz"
RPC_PATH = "/a2a"
REST_PREFIX = "/a2a/rest"
FILES_PREFIX = "/files/"
MAX_BODY_BYTES = 1024 * 1024
MAX_FILE_BYTES = 50 * 1024 * 1024


class _ContextBuilder(DefaultServerCallContextBuilder):
    """Drops the Authorization header from the call context; the a2a-sdk logs that context at DEBUG."""

    def build(self, request: Request) -> ServerCallContext:
        context = super().build(request)
        context.state["headers"].pop("authorization", None)
        return context


async def _health(request: Request) -> JSONResponse:
    return JSONResponse({"status": "ok"})


def create_hub_app(
    *,
    card: AgentCard,
    signing_key: AgentKey,
    auth_server: AuthorizationServer,
    verifier: TokenVerifier,
    executor: AgentExecutor,
    task_store: TaskStore,
    extra_routes: Sequence[BaseRoute] = (),
    max_body_bytes: int = MAX_BODY_BYTES,
    max_file_bytes: int = MAX_FILE_BYTES,
) -> Starlette:
    """Routes under FILES_PREFIX get `max_file_bytes`; every other body is capped at `max_body_bytes`."""
    signed = sign_card(card, signing_key)
    handler = DefaultRequestHandler(
        agent_executor=executor,
        task_store=task_store,
        agent_card=signed,
        plugins=sequential(ScopePlugin()),
    )
    rpc = create_jsonrpc_routes(handler, rpc_url=RPC_PATH, context_builder=_ContextBuilder())
    routes: list[BaseRoute] = [
        # Before the SDK routes: its REST routes end in a catch-all /{tenant} mount.
        *extra_routes,
        *create_agent_card_routes(signed, card_url=CARD_PATH),
        token_route(auth_server, path=TOKEN_PATH),
        Route(HEALTH_PATH, _health),
        *rpc,
        # httpx clients with base_url set to the interface URL post to '/a2a/'.
        Route(RPC_PATH + "/", rpc[0].endpoint, methods=["POST"]),
        *create_rest_routes(handler, context_builder=_ContextBuilder(), path_prefix=REST_PREFIX),
    ]
    app = Starlette(routes=routes)
    app.add_middleware(
        BearerAuthMiddleware, verifier=verifier, public_paths=(CARD_PATH, TOKEN_PATH, HEALTH_PATH)
    )
    app.add_middleware(
        BodyLimitMiddleware, default_limit=max_body_bytes, prefix_limits={FILES_PREFIX: max_file_bytes}
    )
    app.add_middleware(AccessLogMiddleware)  # outermost, so rejected requests are logged too
    return app
