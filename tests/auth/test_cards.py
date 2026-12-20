import pytest
from a2a.types import AgentCard, AgentInterface
from a2a.utils.signing import create_agent_card_signer

from a2a_protocol.auth import AgentKey, CardVerificationError, sign_card, verify_card


@pytest.fixture
def card() -> AgentCard:
    return AgentCard(
        name="vps.job-hunt",
        description="Checks job listings on the VPS",
        version="0.0.1",
        supported_interfaces=[
            AgentInterface(url="https://a2a.majiidmn.tech/agents/vps.job-hunt", protocol_binding="JSONRPC")
        ],
    )


@pytest.mark.parametrize("alg", ["EdDSA", "ES256"])
def test_signed_card_verifies_against_the_signer_public_key(card: AgentCard, alg: str) -> None:
    key = AgentKey.generate(kid="hub-2026-12", alg=alg)

    signed = sign_card(card, key)

    verify_card(signed, [key.public_jwk()])
    assert len(signed.signatures) == 1


def test_signing_leaves_the_original_card_untouched(card: AgentCard) -> None:
    sign_card(card, AgentKey.generate(kid="k"))

    assert len(card.signatures) == 0


def test_card_changed_after_signing_fails(card: AgentCard) -> None:
    key = AgentKey.generate(kid="k")
    signed = sign_card(card, key)

    signed.description = "Something else"

    with pytest.raises(CardVerificationError):
        verify_card(signed, [key.public_jwk()])


def test_card_signed_by_an_unknown_key_fails(card: AgentCard) -> None:
    signed = sign_card(card, AgentKey.generate(kid="k"))

    with pytest.raises(CardVerificationError):
        verify_card(signed, [AgentKey.generate(kid="other").public_jwk()])


def test_unsigned_card_fails(card: AgentCard) -> None:
    with pytest.raises(CardVerificationError):
        verify_card(card, [AgentKey.generate(kid="k").public_jwk()])


def test_hmac_signature_under_a_known_kid_is_refused(card: AgentCard) -> None:
    key = AgentKey.generate(kid="k")
    forged = AgentCard()
    forged.CopyFrom(card)
    create_agent_card_signer(
        b"forger-knows-this-32-byte-secret", {"kid": "k", "alg": "HS256", "jku": None, "typ": "JOSE"}
    )(forged)

    with pytest.raises(CardVerificationError):
        verify_card(forged, [key.public_jwk()])
