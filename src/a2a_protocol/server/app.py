"""Starlette app for an A2A hub: the a2a-sdk routes behind hub auth."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager
from importlib import resources
from typing import Any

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
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.routing import BaseRoute, Route
from starlette.types import Scope

from a2a_protocol.auth import (
    AgentKey,
    AuthorizationServer,
    BearerAuthMiddleware,
    TokenVerifier,
    sign_card,
    token_route,
)
from a2a_protocol.ext.router import Extension, ExtensionRouter
from a2a_protocol.server.access_log import AccessLogMiddleware
from a2a_protocol.server.limits import BodyLimitMiddleware, RateLimitMiddleware
from a2a_protocol.server.scopes import ScopePlugin

CARD_PATH = "/.well-known/agent-card.json"
TOKEN_PATH = "/oauth/token"
HEALTH_PATH = "/healthz"
JWKS_PATH = "/.well-known/jwks.json"
ENROLL_PATH = "/enroll"
JOIN_PATH = "/join"
RPC_PATH = "/a2a"
REST_PREFIX = "/a2a/rest"
FILES_PREFIX = "/files/"
MAX_BODY_BYTES = 1024 * 1024
MAX_FILE_BYTES = 50 * 1024 * 1024


def _jwks_endpoint(keys: list[dict[str, Any]]) -> Callable[[Request], Awaitable[Response]]:
    """Public keys that verify tokens and cards signed by this hub, so clients can check hosted cards."""

    async def endpoint(request: Request) -> Response:
        return JSONResponse({"keys": keys}, headers={"Cache-Control": "max-age=300"})

    return endpoint


def _public(scope: Scope) -> bool:
    """Hosted agent cards, and file URLs that carry their own signature, need no bearer token."""
    path: str = scope["path"]
    if path.startswith("/agents/") and path.endswith(CARD_PATH):
        return True
    return path.startswith(FILES_PREFIX) and b"sig=" in scope.get("query_string", b"")


class ContextBuilder(DefaultServerCallContextBuilder):
    """Drops the Authorization header from the call context; the a2a-sdk logs that context at DEBUG."""

    def build(self, request: Request) -> ServerCallContext:
        context = super().build(request)
        context.state["headers"].pop("authorization", None)
        return context


async def _health(request: Request) -> JSONResponse:
    return JSONResponse({"status": "ok"})


GUIDE = "https://github.com/MAJIIDMN/a2a-protocol#join-a-hub"
JOIN_PAGE = f"""This link invites a device to a session on an A2A hub.
The code after the # stays in your browser.

From a device already on this hub, run:

  a2a session join 'THIS LINK'

or give the link to your agent, which joins with the a2a_session_join tool. Guide: {GUIDE}
"""


WEB = resources.files("a2a_protocol.server") / "web"
WEB_FILES = {
    "/app": ("app.html", "text/html; charset=utf-8"),
    ENROLL_PATH: ("app.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/hub.js": ("hub.js", "text/javascript; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/sw.js": ("sw.js", "text/javascript; charset=utf-8"),
    "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json"),
    "/icon.svg": ("icon.svg", "image/svg+xml"),
}
WEB_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; "
        "manifest-src 'self'; worker-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-cache",
}


def _web_file(name: str, media_type: str) -> Callable[[Request], Awaitable[Response]]:
    """The approval app's files; the invite page is the app too, so a browser can enroll itself."""
    body = (WEB / name).read_bytes()

    async def page(request: Request) -> Response:
        return Response(body, media_type=media_type, headers=WEB_HEADERS)

    return page


def _invite_page(text: str) -> Callable[[Request], Awaitable[Response]]:
    async def page(request: Request) -> Response:
        return PlainTextResponse(text)

    return page


def create_hub_app(
    *,
    card: AgentCard,
    signing_key: AgentKey,
    auth_server: AuthorizationServer,
    verifier: TokenVerifier,
    executor: AgentExecutor,
    task_store: TaskStore,
    extra_routes: Sequence[BaseRoute] = (),
    extensions: Sequence[Extension] = (),
    max_body_bytes: int = MAX_BODY_BYTES,
    max_file_bytes: int = MAX_FILE_BYTES,
    lifespan: Callable[[Starlette], AbstractAsyncContextManager[None]] | None = None,
    jwks: Sequence[dict[str, Any]] = (),
    rate_per_minute: int = 0,
    rate_burst: int = 60,
) -> Starlette:
    """Routes under FILES_PREFIX get `max_file_bytes`; every other body is capped at `max_body_bytes`.
    `rate_per_minute` above 0 limits each agent, or each client address before it has a token."""
    declared = AgentCard()
    declared.CopyFrom(card)
    declared.capabilities.extensions.extend(ext.declaration() for ext in extensions)
    signed = sign_card(declared, signing_key)
    router = ExtensionRouter(extensions)
    handler = DefaultRequestHandler(
        agent_executor=executor,
        task_store=task_store,
        agent_card=signed,
        plugins=sequential(ScopePlugin()),
    )
    rpc = create_jsonrpc_routes(handler, rpc_url=RPC_PATH, context_builder=ContextBuilder())
    rpc_endpoint = router.wrap_rpc(rpc[0].endpoint)
    routes: list[BaseRoute] = [
        # Before the SDK routes: its REST routes end in a catch-all /{tenant} mount.
        *extra_routes,
        *router.routes(),
        *(route for ext in extensions for route in ext.routes),
        *create_agent_card_routes(signed, card_url=CARD_PATH),
        token_route(auth_server, path=TOKEN_PATH),
        Route(HEALTH_PATH, _health),
        *(Route(path, _web_file(*file), methods=["GET"]) for path, file in WEB_FILES.items()),
        Route(JOIN_PATH, _invite_page(JOIN_PAGE), methods=["GET"]),
        Route(JWKS_PATH, _jwks_endpoint([signing_key.public_jwk(), *jwks])),
        # httpx clients with base_url set to the interface URL post to '/a2a/'.
        *(Route(path, rpc_endpoint, methods=["POST"]) for path in (RPC_PATH, RPC_PATH + "/")),
        *create_rest_routes(handler, context_builder=ContextBuilder(), path_prefix=REST_PREFIX),
    ]
    app = Starlette(routes=routes, lifespan=lifespan)
    app.add_middleware(RateLimitMiddleware, per_minute=rate_per_minute, burst=rate_burst)  # inside auth
    app.add_middleware(
        BearerAuthMiddleware,
        verifier=verifier,
        public_paths=(CARD_PATH, TOKEN_PATH, HEALTH_PATH, JWKS_PATH, JOIN_PATH, *WEB_FILES),
        public_when=_public,
    )
    app.add_middleware(
        BodyLimitMiddleware, default_limit=max_body_bytes, prefix_limits={FILES_PREFIX: max_file_bytes}
    )
    app.add_middleware(AccessLogMiddleware)  # outermost, so rejected requests are logged too
    return app
