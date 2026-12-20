"""Agent Card signatures (JWS over RFC 8785 canonical JSON), on top of the a2a-sdk signer."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, cast

import jwt
from a2a.types import AgentCard
from a2a.utils.signing import (
    ProtectedHeader,
    SignatureVerificationError,
    create_agent_card_signer,
    create_signature_verifier,
)
from cryptography.hazmat.primitives import serialization

from a2a_protocol.auth.keys import SUPPORTED_ALGORITHMS, AgentKey


class CardVerificationError(Exception):
    pass


def sign_card(card: AgentCard, key: AgentKey) -> AgentCard:
    pem = key.private_key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    header = cast(ProtectedHeader, {"kid": key.kid, "alg": key.alg, "typ": "JOSE"})
    signed = AgentCard()
    signed.CopyFrom(card)
    return create_agent_card_signer(pem, header)(signed)


def verify_card(card: AgentCard, keys: Iterable[dict[str, Any]]) -> None:
    by_kid = {k["kid"]: jwt.PyJWK(k) for k in keys}

    def key_for(kid: str | None, jku: str | None) -> jwt.PyJWK:
        # jku is ignored on purpose: fetching keys from a URL the card names would let the card
        # vouch for itself.
        if kid is None or kid not in by_kid:
            raise jwt.InvalidKeyError(f"unknown signing key {kid!r}")
        return by_kid[kid]

    try:
        create_signature_verifier(key_for, list(SUPPORTED_ALGORITHMS))(card)
    except SignatureVerificationError as e:
        raise CardVerificationError(str(e)) from e
