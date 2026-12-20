import stat
from pathlib import Path

import jwt
import pytest

from a2a_protocol.auth import AgentKey


@pytest.mark.parametrize("alg", ["EdDSA", "ES256"])
def test_saved_key_loads_back_and_signs_verifiably(tmp_path: Path, alg: str) -> None:
    path = tmp_path / "agent.key"
    AgentKey.generate(kid="laptop.job-hunt", alg=alg).save(path)

    key = AgentKey.load(path, kid="laptop.job-hunt")
    token = jwt.encode({"sub": "laptop.job-hunt"}, key.private_key, algorithm=key.alg)

    public = jwt.PyJWK(key.public_jwk())
    assert jwt.decode(token, public, algorithms=[alg])["sub"] == "laptop.job-hunt"
    assert key.alg == alg


def test_private_key_file_is_readable_by_owner_only(tmp_path: Path) -> None:
    path = tmp_path / "agent.key"
    AgentKey.generate(kid="a").save(path)

    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_save_refuses_to_overwrite_an_existing_key(tmp_path: Path) -> None:
    path = tmp_path / "agent.key"
    AgentKey.generate(kid="a").save(path)

    with pytest.raises(FileExistsError):
        AgentKey.generate(kid="a").save(path)


def test_public_jwk_has_no_private_part_and_names_the_key(tmp_path: Path) -> None:
    jwk = AgentKey.generate(kid="vps.job-hunt").public_jwk()

    assert "d" not in jwk
    assert jwk["kid"] == "vps.job-hunt"
    assert jwk["alg"] == "EdDSA"
    assert jwk["use"] == "sig"


def test_unsupported_algorithm_is_rejected() -> None:
    with pytest.raises(ValueError, match="RS256"):
        AgentKey.generate(kid="a", alg="RS256")


def test_repr_does_not_leak_key_material() -> None:
    key = AgentKey.generate(kid="a")

    assert "PRIVATE" not in repr(key)
    assert repr(key) == "AgentKey(kid='a', alg='EdDSA')"
