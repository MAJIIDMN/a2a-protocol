import a2a_protocol


def test_package_exposes_protocol_version() -> None:
    assert a2a_protocol.A2A_PROTOCOL_VERSION == "1.0"


def test_extension_uris_share_one_base() -> None:
    assert a2a_protocol.EXTENSION_BASE_URI.startswith("https://")


def test_one_version_everywhere_the_release_reads_it() -> None:
    import json
    import tomllib
    from pathlib import Path

    root = Path(__file__).parent.parent
    project = tomllib.loads((root / "pyproject.toml").read_text())["project"]
    server = json.loads((root / "server.json").read_text())

    assert project["version"] == a2a_protocol.__version__ == server["version"]
    assert server["packages"][0]["version"] == a2a_protocol.__version__
    assert server["packages"][0]["identifier"] == project["name"]
    assert f"mcp-name: {server['name']}" in (root / "README.md").read_text()  # PyPI ownership check
