"""OAuth scopes a hub can grant. Which methods need which scope is listed in each spec document."""

from typing import Final

TASKS_SEND: Final = "tasks:send"
TASKS_READ: Final = "tasks:read"
DIRECTORY_READ: Final = "directory:read"
ARTIFACTS_WRITE: Final = "artifacts:write"
APPROVE: Final = "approve"
ADMIN: Final = "admin"

STANDARD_SCOPES: Final = frozenset({TASKS_SEND, TASKS_READ, DIRECTORY_READ, ARTIFACTS_WRITE, APPROVE, ADMIN})


def agent_scope(agent_id: str) -> str:
    """Scope that lets a token act for one hosted agent, for example to read its inbox."""
    return f"agent:{agent_id}"
