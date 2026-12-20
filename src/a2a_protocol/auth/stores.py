"""Storage seams for the authorization server. In-memory adapters here; SQL adapters live with
the server storage."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from typing import Any, Protocol

Clock = Callable[[], float]


@dataclass(frozen=True)
class RegisteredClient:
    agent_id: str
    jwks: tuple[dict[str, Any], ...]
    scopes: frozenset[str]
    disabled: bool = False


class ClientRegistry(Protocol):
    def get(self, agent_id: str) -> RegisteredClient | None: ...


class ReplayCache(Protocol):
    def add(self, jti: str, expires_at: float) -> bool:
        """Record a token id; return False if it was already seen and has not expired."""
        ...


class InMemoryClientRegistry:
    def __init__(self) -> None:
        self._clients: dict[str, RegisteredClient] = {}

    def register(self, agent_id: str, jwks: Iterable[dict[str, Any]], scopes: Iterable[str]) -> None:
        self._clients[agent_id] = RegisteredClient(agent_id, tuple(jwks), frozenset(scopes))

    def disable(self, agent_id: str) -> None:
        self._clients[agent_id] = replace(self._clients[agent_id], disabled=True)

    def revoke_key(self, agent_id: str, kid: str) -> None:
        client = self._clients[agent_id]
        jwks = tuple(k for k in client.jwks if k.get("kid") != kid)
        self._clients[agent_id] = replace(client, jwks=jwks)

    def get(self, agent_id: str) -> RegisteredClient | None:
        return self._clients.get(agent_id)


class InMemoryReplayCache:
    def __init__(self, clock: Clock = time.time) -> None:
        self._clock = clock
        self._seen: dict[str, float] = {}

    def add(self, jti: str, expires_at: float) -> bool:
        now = self._clock()
        self._seen = {k: exp for k, exp in self._seen.items() if exp > now}
        if jti in self._seen:
            return False
        self._seen[jti] = expires_at
        return True
