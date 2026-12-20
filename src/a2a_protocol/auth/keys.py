"""Agent key pairs. Holding the private key is what makes a process that agent."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519
from jwt.algorithms import ECAlgorithm, OKPAlgorithm

PrivateKey = ed25519.Ed25519PrivateKey | ec.EllipticCurvePrivateKey
SUPPORTED_ALGORITHMS = ("EdDSA", "ES256")


@dataclass(frozen=True, repr=False)
class AgentKey:
    kid: str
    alg: str
    private_key: PrivateKey

    @classmethod
    def generate(cls, kid: str, alg: str = "EdDSA") -> AgentKey:
        if alg == "EdDSA":
            return cls(kid, alg, ed25519.Ed25519PrivateKey.generate())
        if alg == "ES256":
            return cls(kid, alg, ec.generate_private_key(ec.SECP256R1()))
        raise ValueError(f"unsupported key algorithm {alg!r}; use one of {SUPPORTED_ALGORITHMS}")

    @classmethod
    def load(cls, path: Path, kid: str) -> AgentKey:
        key = serialization.load_pem_private_key(path.read_bytes(), password=None)
        if isinstance(key, ed25519.Ed25519PrivateKey):
            return cls(kid, "EdDSA", key)
        if isinstance(key, ec.EllipticCurvePrivateKey) and isinstance(key.curve, ec.SECP256R1):
            return cls(kid, "ES256", key)
        raise ValueError(f"{path} holds an unsupported key type; use Ed25519 or P-256")

    def save(self, path: Path) -> None:
        pem = self.private_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        # O_EXCL refuses an existing file and the mode is set at creation, so the key is never
        # readable by others, not even for a moment.
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(pem)

    def public_jwk(self) -> dict[str, Any]:
        public = self.private_key.public_key()
        if isinstance(public, ed25519.Ed25519PublicKey):
            jwk: dict[str, Any] = json.loads(OKPAlgorithm.to_jwk(public))
        else:
            jwk = json.loads(ECAlgorithm.to_jwk(public))
        jwk.update(kid=self.kid, alg=self.alg, use="sig")
        return jwk

    def __repr__(self) -> str:
        return f"AgentKey(kid={self.kid!r}, alg={self.alg!r})"
