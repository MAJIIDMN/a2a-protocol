"""OAuth 2.0 client credentials grant with private_key_jwt client authentication (RFC 7523)
that issues JWT access tokens (RFC 9068)."""

from __future__ import annotations

import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import jwt

from a2a_protocol.auth.keys import SUPPORTED_ALGORITHMS, AgentKey
from a2a_protocol.auth.stores import ClientRegistry, Clock, RegisteredClient, ReplayCache
from a2a_protocol.auth.timing import check_times, options_without_time_checks

ASSERTION_TYPE = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
DEFAULT_TOKEN_TTL = 900
MAX_ASSERTION_LIFETIME = 300


class OAuthError(Exception):
    """An RFC 6749 section 5.2 error response."""

    def __init__(self, error: str, description: str, status: int = 400) -> None:
        super().__init__(f"{error}: {description}")
        self.error = error
        self.description = description
        self.status = status

    def to_json(self) -> dict[str, str]:
        return {"error": self.error, "error_description": self.description}


def _invalid_client(description: str) -> OAuthError:
    return OAuthError("invalid_client", description, status=401)


@dataclass(frozen=True)
class TokenResponse:
    access_token: str
    expires_in: int
    scope: str
    token_type: str = "Bearer"

    def to_json(self) -> dict[str, str | int]:
        return {
            "access_token": self.access_token,
            "token_type": self.token_type,
            "expires_in": self.expires_in,
            "scope": self.scope,
        }


class AuthorizationServer:
    def __init__(
        self,
        *,
        issuer: str,
        token_endpoint: str,
        audience: str,
        signing_key: AgentKey,
        clients: ClientRegistry,
        replay_cache: ReplayCache,
        clock: Clock = time.time,
        token_ttl: int = DEFAULT_TOKEN_TTL,
    ) -> None:
        self.issuer = issuer
        self.token_endpoint = token_endpoint
        self.audience = audience
        self._key = signing_key
        self._clients = clients
        self._replay = replay_cache
        self._clock = clock
        self._ttl = token_ttl

    async def issue_token(self, form: Mapping[str, str]) -> TokenResponse:
        if form.get("grant_type") != "client_credentials":
            raise OAuthError("unsupported_grant_type", "only client_credentials is supported")
        if form.get("client_assertion_type") != ASSERTION_TYPE:
            raise OAuthError("invalid_request", f"client_assertion_type must be {ASSERTION_TYPE}")
        assertion = form.get("client_assertion")
        if not assertion:
            raise OAuthError("invalid_request", "client_assertion is required")

        client = await self._authenticate(assertion, form.get("client_id"))
        scopes = self._grant_scopes(client.scopes, form.get("scope"))
        return self._mint(client.agent_id, scopes, client.owner)

    async def _authenticate(self, assertion: str, client_id: str | None) -> RegisteredClient:
        try:
            header = jwt.get_unverified_header(assertion)
            unverified = jwt.decode(assertion, options={"verify_signature": False})
        except jwt.PyJWTError as e:
            raise _invalid_client("client_assertion is not a valid JWT") from e

        agent_id = unverified.get("iss")
        if not isinstance(agent_id, str) or unverified.get("sub") != agent_id:
            raise _invalid_client("iss and sub must both name the client")
        if client_id is not None and client_id != agent_id:
            raise _invalid_client("client_id does not match the assertion")

        client = await self._clients.get(agent_id)
        if client is None or client.disabled:
            raise _invalid_client("unknown or disabled client")

        claims = self._verify_signature(assertion, header, client.jwks)
        now = self._clock()
        try:
            check_times(claims, now)
        except jwt.PyJWTError as e:
            raise _invalid_client(f"client_assertion rejected: {e}") from e
        if claims["exp"] - now > MAX_ASSERTION_LIFETIME:
            raise _invalid_client(f"assertion lifetime exceeds {MAX_ASSERTION_LIFETIME} seconds")
        if not await self._replay.add(f"{agent_id}:{claims['jti']}", claims["exp"]):
            raise _invalid_client("client_assertion was already used")
        return client

    def _verify_signature(
        self, assertion: str, header: dict[str, Any], jwks: tuple[dict[str, Any], ...]
    ) -> dict[str, Any]:
        kid = header.get("kid")
        candidates = [k for k in jwks if kid is None or k.get("kid") == kid]
        for jwk in candidates:
            try:
                claims: dict[str, Any] = jwt.decode(
                    assertion,
                    jwt.PyJWK(jwk),
                    algorithms=list(SUPPORTED_ALGORITHMS),
                    audience=[self.token_endpoint, self.issuer],
                    options=options_without_time_checks(["exp", "jti"]),
                )
            except (jwt.InvalidSignatureError, jwt.InvalidAlgorithmError):
                continue  # another key of the client, maybe of another type, may have signed it
            except jwt.PyJWTError as e:
                raise _invalid_client(f"client_assertion rejected: {e}") from e
            return claims
        raise _invalid_client("client_assertion is not signed by a registered key")

    def _grant_scopes(self, allowed: frozenset[str], requested: str | None) -> list[str]:
        if requested is None or not requested.strip():
            return sorted(allowed)
        wanted = set(requested.split())
        extra = wanted - allowed
        if extra:
            raise OAuthError("invalid_scope", f"not registered for: {' '.join(sorted(extra))}")
        return sorted(wanted)

    def _mint(self, agent_id: str, scopes: list[str], owner: str | None = None) -> TokenResponse:
        issued = self._clock()
        now = int(issued)
        scope = " ".join(scopes)
        claims: dict[str, Any] = {
            "iss": self.issuer,
            "sub": agent_id,
            "aud": self.audience,
            "client_id": agent_id,
            "scope": scope,
            # Not rounded, so a token issued just after a key revocation outlives that second's cutoff.
            "iat": issued,
            "exp": now + self._ttl,
            "jti": str(uuid.uuid4()),
        }
        if owner is not None:
            claims["owner"] = owner
        token = jwt.encode(
            claims,
            self._key.private_key,
            algorithm=self._key.alg,
            headers={"kid": self._key.kid, "typ": "at+jwt"},
        )
        return TokenResponse(access_token=token, expires_in=self._ttl, scope=scope)
