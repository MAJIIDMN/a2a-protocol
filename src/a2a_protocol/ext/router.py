"""Serves extension methods over both bindings the spec defines: JSON-RPC `<ext>/<Method>` on the A2A
endpoint, and `POST /ext/<ext>/<method-in-kebab-case>` over HTTP+JSON. Streaming methods answer with SSE."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from a2a.types import AgentExtension
from google.protobuf import struct_pb2
from sse_starlette import EventSourceResponse, ServerSentEvent
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse, Response
from starlette.routing import BaseRoute, Route

from a2a_protocol.auth.http import AgentUser
from a2a_protocol.auth.scopes import agent_scope
from a2a_protocol.auth.streams import ReauthRequired, stream_until_expiry

logger = logging.getLogger(__name__)

EXTENSIONS_HEADER = "A2A-Extensions"
SELF = "agent:<self>"
"""Method scope meaning `agent:<caller's own id>`."""


@dataclass(frozen=True)
class Caller:
    agent_id: str
    scopes: frozenset[str]
    expires_at: int
    last_event_id: str | None = None
    token_id: str = ""

    def has(self, scope: str) -> bool:
        return scope in self.scopes


@dataclass(frozen=True)
class Event:
    event: str
    data: Any
    id: str | None = None


class ExtError(Exception):
    def __init__(self, code: int, status: int, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.status = status
        self.message = message
        self.data = data

    def body(self) -> dict[str, Any]:
        error: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.data is not None:
            error["data"] = self.data
        return error


def str_list(params: Mapping[str, Any], key: str) -> list[str]:
    """`params[key]` as a list of strings (empty when absent); a comma-separated string also works."""
    value = params.get(key)
    if value is None:
        return []
    if isinstance(value, str):
        return [v for v in value.split(",") if v]
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ExtError(-32602, 400, f"{key} must be a list of strings")
    return value


def _has_nul(value: Any) -> bool:
    """PostgreSQL text cannot hold U+0000, so a NUL anywhere in params would fail the write."""
    if isinstance(value, str):
        return "\x00" in value
    if isinstance(value, dict):
        return any(_has_nul(k) or _has_nul(v) for k, v in value.items())
    if isinstance(value, list):
        return any(_has_nul(v) for v in value)
    return False


def forbidden(message: str = "forbidden") -> ExtError:
    return ExtError(4003, 403, message)


Handler = Callable[[Caller, dict[str, Any]], Awaitable[Any]]


@dataclass(frozen=True)
class Method:
    name: str
    handler: Handler
    scope: str | None = None
    stream: bool = False

    @property
    def path(self) -> str:
        ext, method = self.name.split("/", 1)
        return f"/ext/{ext}/{re.sub(r'(?<!^)(?=[A-Z])', '-', method).lower()}"


@dataclass(frozen=True)
class Extension:
    uri: str
    description: str
    params: Mapping[str, Any] = field(default_factory=dict)
    methods: Sequence[Method] = ()
    routes: Sequence[BaseRoute] = ()

    def declaration(self) -> AgentExtension:
        params = struct_pb2.Struct()
        params.update(dict(self.params))
        return AgentExtension(uri=self.uri, description=self.description, params=params)


def _dumps(data: Any) -> str:
    return json.dumps(data, separators=(",", ":"))


class ExtensionRouter:
    def __init__(self, extensions: Sequence[Extension], heartbeat_seconds: float = 30) -> None:
        self._methods = {m.name: (ext, m) for ext in extensions for m in ext.methods}
        self._heartbeat = heartbeat_seconds

    def routes(self) -> list[BaseRoute]:
        routes: list[BaseRoute] = []
        for ext, method in self._methods.values():
            verbs = ["GET", "POST"] if method.stream else ["POST"]
            routes.append(Route(method.path, self._rest_endpoint(ext, method), methods=verbs))
        return routes

    def wrap_rpc(
        self, sdk_endpoint: Callable[[Request], Awaitable[Response]]
    ) -> Callable[[Request], Awaitable[Response]]:
        async def endpoint(request: Request) -> Response:
            try:
                body = json.loads(await request.body())
            except ClientDisconnect:
                return Response(status_code=400)  # nobody reads it; keeps a hang-up out of the error log
            except ValueError:
                return await sdk_endpoint(request)
            except RecursionError:  # the SDK would fail on it too, with a 500
                error = {"code": -32700, "message": "JSON nested too deeply"}
                return JSONResponse({"jsonrpc": "2.0", "id": None, "error": error}, 400)
            name = body.get("method") if isinstance(body, dict) else None
            if not isinstance(name, str) or "/" not in name:
                return await sdk_endpoint(request)
            return await self._rpc(request, body)

        return endpoint

    async def _rpc(self, request: Request, body: dict[str, Any]) -> Response:
        request_id = body.get("id")

        def error(code: int, message: str, data: Any = None) -> JSONResponse:
            return JSONResponse(
                {"jsonrpc": "2.0", "id": request_id, "error": ExtError(code, 200, message, data).body()}
            )

        found = self._methods.get(body["method"])
        if found is None or not self._activated(request, found[0]):
            return error(-32601, f"method not found: {body['method']}")
        ext, method = found
        params = body.get("params", {})
        if not isinstance(params, dict):
            return error(-32602, "params must be an object")
        try:
            result = await self._call(request, method, params)
        except ExtError as e:
            return error(e.code, e.message, e.data)
        except Exception:
            logger.exception("extension method %s failed", method.name)
            return error(-32603, "internal error")
        headers = {EXTENSIONS_HEADER: ext.uri}
        if method.stream:
            return self._sse(result, request, headers, rpc=True, rpc_id=request_id)
        return JSONResponse({"jsonrpc": "2.0", "id": request_id, "result": result}, headers=headers)

    def _rest_endpoint(self, ext: Extension, method: Method) -> Callable[[Request], Awaitable[Response]]:
        async def endpoint(request: Request) -> Response:
            if not self._activated(request, ext):
                return JSONResponse({"error": ExtError(-32601, 404, "extension not activated").body()}, 404)
            if request.method == "GET":
                params: Any = dict(request.query_params)
            else:
                try:
                    params = json.loads(await request.body() or b"{}")
                except ClientDisconnect:
                    return Response(status_code=400)
                except (ValueError, RecursionError):
                    params = None
            if not isinstance(params, dict):
                return JSONResponse({"error": {"code": -32602, "message": "body must be a JSON object"}}, 400)
            try:
                result = await self._call(request, method, params)
            except ExtError as e:
                return JSONResponse({"error": e.body()}, e.status)
            except Exception:
                logger.exception("extension method %s failed", method.name)
                return JSONResponse({"error": {"code": -32603, "message": "internal error"}}, 500)
            headers = {EXTENSIONS_HEADER: ext.uri}
            if method.stream:
                return self._sse(result, request, headers)
            return JSONResponse(result, headers=headers)

        return endpoint

    @staticmethod
    def _activated(request: Request, ext: Extension) -> bool:
        active = {
            uri.strip() for value in request.headers.getlist(EXTENSIONS_HEADER) for uri in value.split(",")
        }
        return ext.uri in active

    async def _call(self, request: Request, method: Method, params: dict[str, Any]) -> Any:
        user = request.scope.get("user")
        if not isinstance(user, AgentUser):
            raise ExtError(4001, 401, "authentication required")
        principal = user.principal
        caller = Caller(
            agent_id=principal.agent_id,
            scopes=principal.scopes,
            expires_at=principal.expires_at,
            last_event_id=request.headers.get("last-event-id") or params.get("lastEventId"),
            token_id=principal.token_id,
        )
        needed = agent_scope(caller.agent_id) if method.scope == SELF else method.scope
        if needed is not None and not caller.has(needed):
            raise ExtError(4003, 403, f"requires scope {needed}")
        if _has_nul(params):
            raise ExtError(-32602, 400, "text must not contain NUL characters")
        return await method.handler(caller, params)

    def _sse(
        self,
        events: AsyncIterator[Event],
        request: Request,
        headers: dict[str, str],
        rpc: bool = False,
        rpc_id: Any = None,
    ) -> EventSourceResponse:
        user = request.scope["user"]

        async def body() -> AsyncIterator[ServerSentEvent]:
            async for event in stream_until_expiry(events, user.principal.expires_at):
                if isinstance(event, ReauthRequired):
                    yield ServerSentEvent(event="reauth", data=_dumps({"expiresAt": event.expires_at}))
                    return
                data = {"jsonrpc": "2.0", "id": rpc_id, "result": event.data} if rpc else event.data
                yield ServerSentEvent(event=event.event, data=_dumps(data), id=event.id)

        return EventSourceResponse(body(), ping=self._heartbeat, headers=headers)
