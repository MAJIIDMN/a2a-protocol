"""Client side of the client credentials grant: assertions, a renewing token source and an
httpx auth flow."""

from __future__ import annotations

import time
import uuid
from collections.abc import AsyncGenerator, Iterable
from dataclasses import dataclass

import anyio
import httpx
import jwt

from a2a_protocol.auth.keys import AgentKey
from a2a_protocol.auth.server import ASSERTION_TYPE, OAuthError
from a2a_protocol.auth.stores import Clock

DEFAULT_RENEW_BEFORE = 60
ASSERTION_LIFETIME = 60


def client_assertion(key: AgentKey, audience: str, clock: Clock = time.time) -> str:
    now = int(clock())
    claims = {
        "iss": key.kid,
        "sub": key.kid,
        "aud": audience,
        "iat": now,
        "exp": now + ASSERTION_LIFETIME,
        "jti": str(uuid.uuid4()),
    }
    return jwt.encode(claims, key.private_key, algorithm=key.alg, headers={"kid": key.kid})


@dataclass
class _Cached:
    token: str
    expires_at: float


class TokenSource:
    """Hands out a valid access token, fetching a new one shortly before the old one expires."""

    def __init__(
        self,
        *,
        key: AgentKey,
        token_url: str,
        http: httpx.AsyncClient,
        scopes: Iterable[str] | None = None,
        clock: Clock = time.time,
        renew_before: float = DEFAULT_RENEW_BEFORE,
    ) -> None:
        self._key = key
        self._token_url = token_url
        self._http = http
        self._scope = " ".join(scopes) if scopes is not None else None
        self._clock = clock
        self._renew_before = renew_before
        self._cached: _Cached | None = None
        self._lock = anyio.Lock()

    async def token(self, *, force: bool = False) -> str:
        async with self._lock:
            if force or self._cached is None or self._clock() >= self._cached.expires_at - self._renew_before:
                self._cached = await self._fetch()
            return self._cached.token

    def invalidate(self, token: str) -> None:
        if self._cached is not None and self._cached.token == token:
            self._cached = None

    async def _fetch(self) -> _Cached:
        form = {
            "grant_type": "client_credentials",
            "client_assertion_type": ASSERTION_TYPE,
            "client_assertion": client_assertion(self._key, self._token_url, self._clock),
        }
        if self._scope is not None:
            form["scope"] = self._scope
        requested_at = self._clock()
        response = await self._http.post(self._token_url, data=form)
        try:
            body = response.json()
        except ValueError:  # a proxy's error page while the hub restarts
            raise OAuthError("server_error", response.text[:200], response.status_code) from None
        if response.status_code != 200:
            raise OAuthError(
                body.get("error", "server_error"), body.get("error_description", ""), response.status_code
            )
        return _Cached(body["access_token"], requested_at + float(body["expires_in"]))


class BearerAuth(httpx.Auth):
    """Adds the bearer token; on a 401 it fetches a fresh token and retries once."""

    def __init__(self, tokens: TokenSource) -> None:
        self._tokens = tokens

    async def async_auth_flow(self, request: httpx.Request) -> AsyncGenerator[httpx.Request, httpx.Response]:
        token = await self._tokens.token()
        request.headers["Authorization"] = f"Bearer {token}"
        response = yield request
        if response.status_code == 401:
            self._tokens.invalidate(token)
            request.headers["Authorization"] = f"Bearer {await self._tokens.token()}"
            yield request
