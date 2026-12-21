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
    owner: str | None = None


class ClientRegistry(Protocol):
    async def get(self, agent_id: str) -> RegisteredClient | None: ...


class ReplayCache(Protocol):
    async def add(self, jti: str, expires_at: float) -> bool:
        """Record a token id; return False if it was already seen and has not expired."""
        ...


class InMemoryClientRegistry:
    def __init__(self) -> None:
        self._clients: dict[str, RegisteredClient] = {}

    async def register(self, agent_id: str, jwks: Iterable[dict[str, Any]], scopes: Iterable[str]) -> None:
        self._clients[agent_id] = RegisteredClient(agent_id, tuple(jwks), frozenset(scopes))

    async def disable(self, agent_id: str) -> None:
        self._clients[agent_id] = replace(self._clients[agent_id], disabled=True)

    async def revoke_key(self, agent_id: str, kid: str) -> None:
        client = self._clients[agent_id]
        jwks = tuple(k for k in client.jwks if k.get("kid") != kid)
        self._clients[agent_id] = replace(client, jwks=jwks)

    async def get(self, agent_id: str) -> RegisteredClient | None:
        return self._clients.get(agent_id)


class InMemoryReplayCache:
    def __init__(self, clock: Clock = time.time) -> None:
        self._clock = clock
        self._seen: dict[str, float] = {}

    async def add(self, jti: str, expires_at: float) -> bool:
        now = self._clock()
        self._seen = {k: exp for k, exp in self._seen.items() if exp > now}
        if jti in self._seen:
            return False
        self._seen[jti] = expires_at
        return True


class RevocationList(Protocol):
    async def is_revoked(self, token_id: str, agent_id: str, issued_at: float) -> bool: ...


class InMemoryRevocationList:
    def __init__(self, clock: Clock = time.time) -> None:
        self._clock = clock
        self._tokens: dict[str, float] = {}
        self._agents: dict[str, float] = {}

    async def revoke_token(self, token_id: str, expires_at: float) -> None:
        self._tokens[token_id] = expires_at

    async def revoke_agent(self, agent_id: str) -> None:
        """Reject every token the agent got up to now, for example after its key was revoked."""
        self._agents[agent_id] = self._clock()

    async def is_revoked(self, token_id: str, agent_id: str, issued_at: float) -> bool:
        if token_id in self._tokens:
            return True
        cutoff = self._agents.get(agent_id)
        return cutoff is not None and issued_at <= cutoff
