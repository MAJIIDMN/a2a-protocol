"""Per-method scope checks, as an a2a-sdk server plugin."""

from __future__ import annotations

from a2a.plugins.base import ServerPlugin
from a2a.plugins.types import ServerRequest
from a2a.server.jsonrpc_models import JSONRPCError
from a2a.server.request_handlers import response_helpers
from a2a.utils import errors

from a2a_protocol.auth.scopes import TASKS_READ, TASKS_SEND

METHOD_SCOPES: dict[str, str | None] = {
    "send_message": TASKS_SEND,
    "send_message_streaming": TASKS_SEND,
    "cancel_task": TASKS_SEND,
    "create_task_push_notification_config": TASKS_SEND,
    "delete_task_push_notification_config": TASKS_SEND,
    "get_task": TASKS_READ,
    "list_tasks": TASKS_READ,
    "subscribe": TASKS_READ,
    "get_task_push_notification_config": TASKS_READ,
    "list_task_push_notification_configs": TASKS_READ,
    "get_extended_agent_card": None,
}


class InsufficientScopeError(errors.A2AError):
    message = "Token lacks the scope this method needs"


class SessionRequiredError(errors.A2AError):
    message = "Messages need a session ID as contextId"


class NotInSessionError(errors.A2AError):
    message = "Sender and target must both be members of the session"


def _register(cls: type[errors.A2AError], code: int, status: int, grpc: str, reason: str) -> None:
    # The SDK maps error classes to codes through these tables, so a new error has to be added to each.
    # a2a-sdk is pinned to one minor version and tests cover both bindings.
    errors.JSON_RPC_ERROR_CODE_MAP[cls] = code
    errors.A2A_ERROR_MAPPING[cls] = errors.ErrorMapping(status, grpc, reason)
    errors.A2A_ERROR_REASONS[cls] = reason
    response_helpers.EXCEPTION_MAP[cls] = JSONRPCError


_register(InsufficientScopeError, 4003, 403, "PERMISSION_DENIED", "INSUFFICIENT_SCOPE")
_register(SessionRequiredError, 4285, 400, "INVALID_ARGUMENT", "SESSION_REQUIRED")
_register(NotInSessionError, 4283, 403, "PERMISSION_DENIED", "NOT_IN_SESSION")


class ScopePlugin(ServerPlugin):
    name = "scopes"

    async def before_handler_run(self, request: ServerRequest) -> None:
        if request.method not in METHOD_SCOPES:
            raise InsufficientScopeError(f"no scope rule for {request.method}")
        needed = METHOD_SCOPES[request.method]
        auth = request.context.state.get("auth")
        granted = set(auth.scopes) if auth is not None else set()
        if needed is not None and needed not in granted:
            raise InsufficientScopeError(f"requires {needed}")
