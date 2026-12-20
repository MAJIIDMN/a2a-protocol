"""OAuth 2.0 client credentials with private_key_jwt, token issuing and checking, and Agent Card
signing."""

from a2a_protocol.auth import scopes
from a2a_protocol.auth.cards import CardVerificationError, sign_card, verify_card
from a2a_protocol.auth.client import BearerAuth, TokenSource, client_assertion
from a2a_protocol.auth.http import AgentUser, BearerAuthMiddleware, token_route
from a2a_protocol.auth.keys import AgentKey
from a2a_protocol.auth.server import AuthorizationServer, OAuthError, TokenResponse
from a2a_protocol.auth.stores import (
    ClientRegistry,
    InMemoryClientRegistry,
    InMemoryReplayCache,
    InMemoryRevocationList,
    RegisteredClient,
    ReplayCache,
    RevocationList,
)
from a2a_protocol.auth.streams import ReauthRequired, stream_until_expiry
from a2a_protocol.auth.verifier import AuthError, Principal, TokenVerifier

__all__ = [
    "AgentKey",
    "AgentUser",
    "AuthError",
    "AuthorizationServer",
    "BearerAuth",
    "BearerAuthMiddleware",
    "CardVerificationError",
    "ClientRegistry",
    "InMemoryClientRegistry",
    "InMemoryReplayCache",
    "InMemoryRevocationList",
    "OAuthError",
    "Principal",
    "ReauthRequired",
    "RegisteredClient",
    "ReplayCache",
    "RevocationList",
    "TokenResponse",
    "TokenSource",
    "TokenVerifier",
    "client_assertion",
    "scopes",
    "sign_card",
    "stream_until_expiry",
    "token_route",
    "verify_card",
]
