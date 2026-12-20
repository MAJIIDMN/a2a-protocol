import a2a_protocol


def test_package_exposes_protocol_version() -> None:
    assert a2a_protocol.A2A_PROTOCOL_VERSION == "1.0"


def test_extension_uris_share_one_base() -> None:
    assert a2a_protocol.EXTENSION_BASE_URI.startswith("https://")
