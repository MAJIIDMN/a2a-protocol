import uuid
from typing import Any

import jwt
import pytest

from a2a_protocol.auth import AgentKey

ISSUER = "https://hub.test"
TOKEN_URL = "https://hub.test/oauth/token"
AUDIENCE = "https://hub.test"
ASSERTION_TYPE = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"


class FakeClock:
    def __init__(self, now: float = 1_800_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


def make_assertion(key: AgentKey, now: float, **overrides: Any) -> str:
    """A client assertion built by hand from RFC 7523, independent of the library's client."""
    claims: dict[str, Any] = {
        "iss": key.kid,
        "sub": key.kid,
        "aud": TOKEN_URL,
        "iat": int(now),
        "exp": int(now) + 60,
        "jti": str(uuid.uuid4()),
    }
    claims.update(overrides)
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(claims, key.private_key, algorithm=key.alg, headers={"kid": key.kid})


def token_form(assertion: str, **extra: str) -> dict[str, str]:
    return {
        "grant_type": "client_credentials",
        "client_assertion_type": ASSERTION_TYPE,
        "client_assertion": assertion,
        **extra,
    }
