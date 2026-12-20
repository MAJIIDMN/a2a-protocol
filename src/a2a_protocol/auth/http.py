"""Starlette pieces: the token endpoint and bearer token authentication."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from typing import Any
from urllib.parse import parse_qsl

from starlette.authentication import AuthCredentials, BaseUser
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from a2a_protocol.auth.server import AuthorizationServer, OAuthError
from a2a_protocol.auth.verifier import AuthError, Principal, TokenVerifier

MAX_TOKEN_REQUEST_BYTES = 16 * 1024
NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}


def token_route(server: AuthorizationServer, path: str = "/oauth/token") -> Route:
    async def endpoint(request: Request) -> JSONResponse:
        try:
            response = await server.issue_token(await _read_form(request))
        except OAuthError as e:
            headers = dict(NO_STORE)
            if e.status == 401:
                headers["WWW-Authenticate"] = 'Bearer error="invalid_client"'
            return JSONResponse(e.to_json(), status_code=e.status, headers=headers)
        return JSONResponse(response.to_json(), headers=NO_STORE)

    return Route(path, endpoint, methods=["POST"])


async def _read_form(request: Request) -> dict[str, str]:
    content_type = request.headers.get("content-type", "").split(";")[0].strip()
    if content_type != "application/x-www-form-urlencoded":
        raise OAuthError("invalid_request", "body must be application/x-www-form-urlencoded")
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_TOKEN_REQUEST_BYTES:
            raise OAuthError("invalid_request", "request body too large")
    pairs = parse_qsl(body.decode("utf-8", errors="replace"), keep_blank_values=True)
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise OAuthError("invalid_request", "a parameter appears more than once")
    return fields


class AgentUser(BaseUser):
    def __init__(self, principal: Principal) -> None:
        self.principal = principal

    @property
    def is_authenticated(self) -> bool:
        return True

    @property
    def display_name(self) -> str:
        # a2a-sdk uses this as the owner of stored tasks, so it must be the verified agent id.
        return self.principal.agent_id

    @property
    def identity(self) -> str:
        return self.principal.agent_id


class BearerAuthMiddleware:
    """Pure ASGI, so streaming responses pass through unbuffered. Public paths match exactly."""

    def __init__(
        self,
        app: ASGIApp,
        verifier: TokenVerifier,
        public_paths: Iterable[str] = (),
        public_when: Callable[[Scope], bool] = lambda scope: False,
    ) -> None:
        self.app = app
        self.verifier = verifier
        self.public_paths = frozenset(public_paths)
        self.public_when = public_when

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        if scope["path"] in self.public_paths or self.public_when(scope):
            await self.app(scope, receive, send)
            return
        try:
            principal = await self.verifier.verify(_bearer_token(scope))
        except AuthError as e:
            await _reject(e, send)
            return
        scope["user"] = AgentUser(principal)
        scope["auth"] = AuthCredentials(sorted(principal.scopes))
        await self.app(scope, receive, send)


def _bearer_token(scope: Scope) -> str:
    headers: list[tuple[bytes, bytes]] = scope.get("headers", [])
    for name, value in headers:
        if name == b"authorization":
            scheme, _, token = value.decode("latin-1").partition(" ")
            if scheme.lower() == "bearer" and token:
                return token.strip()
    raise AuthError("invalid_token", "missing bearer token", 401)


async def _reject(error: AuthError, send: Send) -> None:
    body = json.dumps({"error": error.error, "error_description": error.description}).encode()
    headers: list[tuple[bytes, bytes]] = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode()),
        (b"www-authenticate", error.www_authenticate().encode()),
    ]
    start: dict[str, Any] = {"type": "http.response.start", "status": error.status, "headers": headers}
    await send(start)
    await send({"type": "http.response.body", "body": body})
