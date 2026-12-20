"""Resource-side check of hub access tokens."""

from __future__ import annotations

import time
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

import jwt

from a2a_protocol.auth.stores import Clock, RevocationList
from a2a_protocol.auth.timing import check_times, options_without_time_checks


class AuthError(Exception):
    """An RFC 6750 bearer token error: 401 invalid_token or 403 insufficient_scope."""

    def __init__(self, error: str, description: str, status: int) -> None:
        super().__init__(f"{error}: {description}")
        self.error = error
        self.description = description
        self.status = status

    def www_authenticate(self) -> str:
        return f'Bearer error="{self.error}", error_description="{self.description}"'


def _invalid(description: str) -> AuthError:
    return AuthError("invalid_token", description, 401)


@dataclass(frozen=True)
class Principal:
    agent_id: str
    scopes: frozenset[str]
    token_id: str
    expires_at: int


class TokenVerifier:
    def __init__(
        self,
        *,
        issuer: str,
        audience: str,
        keys: Iterable[dict[str, Any]],
        revocations: RevocationList,
        clock: Clock = time.time,
    ) -> None:
        self._issuer = issuer
        self._audience = audience
        self._keys = {k["kid"]: jwt.PyJWK(k) for k in keys}
        self._revocations = revocations
        self._clock = clock

    async def verify(self, token: str, required_scopes: Iterable[str] = ()) -> Principal:
        claims = self._decode(token)
        principal = Principal(
            agent_id=claims["sub"],
            scopes=frozenset(str(claims.get("scope", "")).split()),
            token_id=claims["jti"],
            expires_at=int(claims["exp"]),
        )
        if await self._revocations.is_revoked(principal.token_id, principal.agent_id, claims.get("iat", 0)):
            raise _invalid("token has been revoked")
        missing = set(required_scopes) - principal.scopes
        if missing:
            raise AuthError("insufficient_scope", f"requires {' '.join(sorted(missing))}", 403)
        return principal

    def _decode(self, token: str) -> dict[str, Any]:
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as e:
            raise _invalid("malformed token") from e
        # RFC 9068: the typ header keeps other JWTs signed by the same key, such as client
        # assertions, from being replayed as access tokens.
        if str(header.get("typ", "")).lower() not in ("at+jwt", "application/at+jwt"):
            raise _invalid("not an access token")
        key = self._keys.get(header.get("kid", ""))
        if key is None:
            raise _invalid("unknown signing key")
        try:
            claims: dict[str, Any] = jwt.decode(
                token,
                key,
                algorithms=[key.algorithm_name],
                audience=self._audience,
                issuer=self._issuer,
                options=options_without_time_checks(["exp", "sub", "jti"]),
            )
            check_times(claims, self._clock())
        except jwt.PyJWTError as e:
            raise _invalid(str(e)) from e
        return claims
