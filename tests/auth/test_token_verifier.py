from collections.abc import Awaitable, Callable

import jwt
import pytest

from a2a_protocol.auth import (
    AgentKey,
    AuthError,
    AuthorizationServer,
    InMemoryClientRegistry,
    InMemoryReplayCache,
    InMemoryRevocationList,
    TokenVerifier,
)

from .conftest import AUDIENCE, ISSUER, TOKEN_URL, FakeClock, make_assertion, token_form

pytestmark = pytest.mark.anyio

AGENT = "vps.job-hunt"
Issue = Callable[..., str]


@pytest.fixture
def hub_key() -> AgentKey:
    return AgentKey.generate(kid="hub-2026-12")


@pytest.fixture
def revocations(clock: FakeClock) -> InMemoryRevocationList:
    return InMemoryRevocationList(clock)


@pytest.fixture
def verifier(hub_key: AgentKey, revocations: InMemoryRevocationList, clock: FakeClock) -> TokenVerifier:
    return TokenVerifier(
        issuer=ISSUER, audience=AUDIENCE, keys=[hub_key.public_jwk()], revocations=revocations, clock=clock
    )


@pytest.fixture
async def issue(hub_key: AgentKey, clock: FakeClock) -> Callable[..., Awaitable[str]]:
    agent_key = AgentKey.generate(kid=AGENT)
    clients = InMemoryClientRegistry()
    await clients.register(AGENT, [agent_key.public_jwk()], {"tasks:read", "tasks:send"})
    server = AuthorizationServer(
        issuer=ISSUER,
        token_endpoint=TOKEN_URL,
        audience=AUDIENCE,
        signing_key=hub_key,
        clients=clients,
        replay_cache=InMemoryReplayCache(clock),
        clock=clock,
    )

    async def _issue(scope: str | None = None) -> str:
        extra = {"scope": scope} if scope else {}
        return (
            await server.issue_token(token_form(make_assertion(agent_key, clock.now), **extra))
        ).access_token

    return _issue


async def test_valid_token_yields_the_calling_agent(
    verifier: TokenVerifier, issue: Issue, clock: FakeClock
) -> None:
    principal = await verifier.verify(await issue(), required_scopes={"tasks:read"})

    assert principal.agent_id == AGENT
    assert principal.scopes == frozenset({"tasks:read", "tasks:send"})
    assert principal.expires_at == int(clock.now) + 900


async def test_missing_scope_is_forbidden(verifier: TokenVerifier, issue: Issue) -> None:
    with pytest.raises(AuthError) as exc:
        await verifier.verify(await issue(scope="tasks:read"), required_scopes={"tasks:send"})

    assert exc.value.status == 403
    assert exc.value.error == "insufficient_scope"


async def test_expired_token_is_rejected(verifier: TokenVerifier, issue: Issue, clock: FakeClock) -> None:
    token = await issue()
    clock.advance(900)

    with pytest.raises(AuthError) as exc:
        await verifier.verify(token)

    assert exc.value.status == 401
    assert exc.value.error == "invalid_token"


async def test_revoked_token_is_rejected_at_once(
    verifier: TokenVerifier, issue: Issue, revocations: InMemoryRevocationList, clock: FakeClock
) -> None:
    token = await issue()
    principal = await verifier.verify(token)

    await revocations.revoke_token(principal.token_id, principal.expires_at)

    with pytest.raises(AuthError, match="invalid_token"):
        await verifier.verify(token)


async def test_revoking_an_agent_rejects_tokens_issued_before(
    verifier: TokenVerifier, issue: Issue, revocations: InMemoryRevocationList, clock: FakeClock
) -> None:
    old = await issue()
    clock.advance(10)
    await revocations.revoke_agent(AGENT)
    clock.advance(1)
    new = await issue()

    with pytest.raises(AuthError, match="invalid_token"):
        await verifier.verify(old)
    assert (await verifier.verify(new)).agent_id == AGENT


@pytest.mark.parametrize("claim", ["aud", "iss"])
async def test_token_for_another_audience_or_issuer_is_rejected(
    hub_key: AgentKey, verifier: TokenVerifier, clock: FakeClock, claim: str
) -> None:
    claims = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": AGENT,
        "scope": "tasks:read",
        "exp": int(clock.now) + 60,
        "iat": int(clock.now),
        "jti": "j1",
        claim: "https://elsewhere.test",
    }
    token = jwt.encode(
        claims, hub_key.private_key, algorithm="EdDSA", headers={"typ": "at+jwt", "kid": hub_key.kid}
    )

    with pytest.raises(AuthError, match="invalid_token"):
        await verifier.verify(token)


async def test_client_assertion_is_not_accepted_as_an_access_token(
    hub_key: AgentKey, verifier: TokenVerifier, clock: FakeClock
) -> None:
    claims = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": AGENT,
        "exp": int(clock.now) + 60,
        "jti": "j2",
        "scope": "",
    }
    token = jwt.encode(claims, hub_key.private_key, algorithm="EdDSA", headers={"kid": hub_key.kid})

    with pytest.raises(AuthError, match="invalid_token"):
        await verifier.verify(token)


async def test_token_signed_by_another_key_is_rejected(verifier: TokenVerifier, clock: FakeClock) -> None:
    other = AgentKey.generate(kid="hub-2026-12")
    claims = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": AGENT,
        "exp": int(clock.now) + 60,
        "jti": "j3",
        "scope": "",
    }
    token = jwt.encode(
        claims, other.private_key, algorithm="EdDSA", headers={"kid": other.kid, "typ": "at+jwt"}
    )

    with pytest.raises(AuthError, match="invalid_token"):
        await verifier.verify(token)


async def test_garbage_is_rejected(verifier: TokenVerifier) -> None:
    with pytest.raises(AuthError) as exc:
        await verifier.verify("not-a-jwt")

    assert exc.value.status == 401


def hub_token(hub_key: AgentKey, clock: FakeClock, **drop_or_set: object) -> str:
    claims: dict[str, object] = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": AGENT,
        "iat": int(clock.now),
        "exp": int(clock.now) + 60,
        "jti": "j9",
        "scope": "",
    }
    claims.update(drop_or_set)
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(
        claims, hub_key.private_key, algorithm="EdDSA", headers={"kid": hub_key.kid, "typ": "at+jwt"}
    )


@pytest.mark.parametrize("claim", ["exp", "sub", "jti"])
async def test_an_access_token_without_a_required_claim_is_rejected(
    verifier: TokenVerifier, hub_key: AgentKey, clock: FakeClock, claim: str
) -> None:
    assert (await verifier.verify(hub_token(hub_key, clock))).agent_id == AGENT

    with pytest.raises(AuthError, match="invalid_token"):
        await verifier.verify(hub_token(hub_key, clock, **{claim: None}))


async def test_a_token_without_iat_counts_as_issued_before_an_agent_revocation(
    verifier: TokenVerifier, hub_key: AgentKey, revocations: InMemoryRevocationList, clock: FakeClock
) -> None:
    token = hub_token(hub_key, clock, iat=None)
    assert (await verifier.verify(token)).agent_id == AGENT

    await revocations.revoke_agent(AGENT)

    with pytest.raises(AuthError, match="invalid_token"):
        await verifier.verify(token)


async def test_an_access_token_in_another_algorithm_is_rejected(
    verifier: TokenVerifier, hub_key: AgentKey, clock: FakeClock
) -> None:
    claims = {"iss": ISSUER, "aud": AUDIENCE, "sub": AGENT, "exp": int(clock.now) + 60, "jti": "j8"}
    token = jwt.encode(
        claims,
        "a-shared-secret-of-thirty-two-bytes!",
        algorithm="HS256",
        headers={"kid": hub_key.kid, "typ": "at+jwt"},
    )

    with pytest.raises(AuthError, match="invalid_token"):
        await verifier.verify(token)
