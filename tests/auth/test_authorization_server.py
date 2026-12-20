import jwt
import pytest

from a2a_protocol.auth import (
    AgentKey,
    AuthorizationServer,
    InMemoryClientRegistry,
    InMemoryReplayCache,
    OAuthError,
)

from .conftest import AUDIENCE, ISSUER, TOKEN_URL, FakeClock, make_assertion, token_form

AGENT = "laptop.job-hunt"
SCOPES = {"agent:laptop.job-hunt", "tasks:send", "tasks:read", "directory:read"}


@pytest.fixture
def agent_key() -> AgentKey:
    return AgentKey.generate(kid=AGENT)


@pytest.fixture
def hub_key() -> AgentKey:
    return AgentKey.generate(kid="hub-2026-12")


@pytest.fixture
def clients(agent_key: AgentKey) -> InMemoryClientRegistry:
    registry = InMemoryClientRegistry()
    registry.register(AGENT, [agent_key.public_jwk()], SCOPES)
    return registry


@pytest.fixture
def server(hub_key: AgentKey, clients: InMemoryClientRegistry, clock: FakeClock) -> AuthorizationServer:
    return AuthorizationServer(
        issuer=ISSUER,
        token_endpoint=TOKEN_URL,
        audience=AUDIENCE,
        signing_key=hub_key,
        clients=clients,
        replay_cache=InMemoryReplayCache(clock),
        clock=clock,
    )


def decode(token: str, hub_key: AgentKey) -> dict[str, object]:
    return jwt.decode(
        token,
        jwt.PyJWK(hub_key.public_jwk()),
        algorithms=["EdDSA"],
        audience=AUDIENCE,
        issuer=ISSUER,
        options={"verify_exp": False, "verify_iat": False},
    )


def test_valid_assertion_gets_a_15_minute_access_token(
    server: AuthorizationServer, agent_key: AgentKey, hub_key: AgentKey, clock: FakeClock
) -> None:
    response = server.issue_token(token_form(make_assertion(agent_key, clock.now)))

    claims = decode(response.access_token, hub_key)
    assert response.token_type == "Bearer"
    assert response.expires_in == 900
    assert claims["sub"] == AGENT
    assert claims["client_id"] == AGENT
    assert claims["exp"] == int(clock.now) + 900
    assert set(str(claims["scope"]).split()) == SCOPES
    assert claims["jti"]
    assert jwt.get_unverified_header(response.access_token)["typ"] == "at+jwt"


def test_requested_scopes_narrow_the_token(
    server: AuthorizationServer, agent_key: AgentKey, hub_key: AgentKey, clock: FakeClock
) -> None:
    form = token_form(make_assertion(agent_key, clock.now), scope="tasks:read directory:read")

    response = server.issue_token(form)

    assert decode(response.access_token, hub_key)["scope"] == "directory:read tasks:read"
    assert response.scope == "directory:read tasks:read"


def test_scope_outside_the_registration_is_refused(
    server: AuthorizationServer, agent_key: AgentKey, clock: FakeClock
) -> None:
    form = token_form(make_assertion(agent_key, clock.now), scope="tasks:read admin")

    with pytest.raises(OAuthError) as exc:
        server.issue_token(form)

    assert exc.value.error == "invalid_scope"
    assert exc.value.status == 400


def test_replayed_assertion_is_refused(
    server: AuthorizationServer, agent_key: AgentKey, clock: FakeClock
) -> None:
    assertion = make_assertion(agent_key, clock.now)
    server.issue_token(token_form(assertion))

    with pytest.raises(OAuthError) as exc:
        server.issue_token(token_form(assertion))

    assert exc.value.error == "invalid_client"
    assert exc.value.status == 401


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"aud": "https://elsewhere.test/token"}, id="wrong-audience"),
        pytest.param({"exp": 1_800_000_000 - 1}, id="expired"),
        pytest.param({"exp": 1_800_000_000 + 3600}, id="lifetime-too-long"),
        pytest.param({"jti": None}, id="no-jti"),
        pytest.param({"sub": "vps.job-hunt"}, id="sub-differs-from-iss"),
    ],
)
def test_malformed_assertion_is_refused(
    server: AuthorizationServer, agent_key: AgentKey, clock: FakeClock, overrides: dict[str, object]
) -> None:
    with pytest.raises(OAuthError) as exc:
        server.issue_token(token_form(make_assertion(agent_key, clock.now, **overrides)))

    assert exc.value.error == "invalid_client"


def test_assertion_signed_by_an_unregistered_key_is_refused(
    server: AuthorizationServer, clock: FakeClock
) -> None:
    impostor = AgentKey.generate(kid=AGENT)

    with pytest.raises(OAuthError) as exc:
        server.issue_token(token_form(make_assertion(impostor, clock.now)))

    assert exc.value.error == "invalid_client"


def test_unknown_or_disabled_client_is_refused(
    server: AuthorizationServer, clients: InMemoryClientRegistry, agent_key: AgentKey, clock: FakeClock
) -> None:
    stranger = AgentKey.generate(kid="stranger")
    with pytest.raises(OAuthError, match="invalid_client"):
        server.issue_token(token_form(make_assertion(stranger, clock.now)))

    clients.disable(AGENT)
    with pytest.raises(OAuthError, match="invalid_client"):
        server.issue_token(token_form(make_assertion(agent_key, clock.now)))


def test_unsigned_assertion_is_refused(server: AuthorizationServer, clock: FakeClock) -> None:
    claims = {"iss": AGENT, "sub": AGENT, "aud": TOKEN_URL, "exp": int(clock.now) + 60, "jti": "x"}
    unsigned = jwt.encode(claims, None, algorithm="none")

    with pytest.raises(OAuthError, match="invalid_client"):
        server.issue_token(token_form(unsigned))


@pytest.mark.parametrize(
    ("form", "error"),
    [
        pytest.param({"grant_type": "password"}, "unsupported_grant_type", id="grant"),
        pytest.param({"client_assertion_type": "basic"}, "invalid_request", id="assertion-type"),
        pytest.param({"client_assertion": ""}, "invalid_request", id="no-assertion"),
    ],
)
def test_bad_request_shape_is_refused(
    server: AuthorizationServer, agent_key: AgentKey, clock: FakeClock, form: dict[str, str], error: str
) -> None:
    with pytest.raises(OAuthError) as exc:
        server.issue_token({**token_form(make_assertion(agent_key, clock.now)), **form})

    assert exc.value.error == error
    assert exc.value.status == 400


def test_client_id_must_match_the_assertion(
    server: AuthorizationServer, agent_key: AgentKey, clock: FakeClock
) -> None:
    form = token_form(make_assertion(agent_key, clock.now), client_id="vps.job-hunt")

    with pytest.raises(OAuthError, match="invalid_client"):
        server.issue_token(form)
