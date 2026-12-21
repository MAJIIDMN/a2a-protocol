"""`a2a setup <harness>` with fake harness CLIs on PATH and a temporary home."""

import json
from pathlib import Path

import pytest

from a2a_protocol import __version__
from a2a_protocol.cli import main
from a2a_protocol.client import parse_invite


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("claude", "opencode", "a2a"):
        fake = bin_dir / name
        fake.write_text(f'#!/bin/sh\necho "{name} $*" >> "{tmp_path}/calls.log"\n')
        fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    monkeypatch.setenv("HOME", str(tmp_path))
    a2a = tmp_path / ".a2a"
    a2a.mkdir()
    (a2a / "config.yaml").write_text(
        f"hub: https://hub.test\nkey_file: {a2a}/device.pem\n"
        f"devices:\n  {a2a}/device.pem: dev_laptop\n"
        f"  {a2a}/opencode.pem: dev_oc\n  {a2a}/antigravity.pem: dev_ag\n"
    )
    return tmp_path


def setup(home: Path, *args: str) -> int:
    return main(["--config", str(home / ".a2a" / "config.yaml"), "setup", *args])


def test_claude_gets_the_mcp_server_and_hooks_once(home: Path) -> None:
    settings = home / ".claude" / "settings.json"
    settings.parent.mkdir()
    settings.write_text(
        json.dumps({"model": "opus", "hooks": {"SessionStart": [{"hooks": [{"command": "other"}]}]}})
    )

    setup(home, "claude")
    setup(home, "claude")
    data = json.loads(settings.read_text())
    calls = (home / "calls.log").read_text()

    assert data["model"] == "opus"
    assert [h["hooks"][0]["command"] for h in data["hooks"]["SessionStart"]] == [
        "other",
        f"{home}/bin/a2a hook --event SessionStart",
    ]
    assert f"claude mcp add --scope user a2a -- {home}/bin/a2a mcp" in calls
    assert (home / ".claude" / "settings.json.bak").exists()


def test_opencode_gets_its_own_key_and_the_rules_block(home: Path) -> None:
    setup(home, "opencode")

    calls = (home / "calls.log").read_text()
    rules = (home / ".config" / "opencode" / "AGENTS.md").read_text()
    assert (
        f"opencode mcp add --global --env A2A_KEY={home}/.a2a/opencode.pem a2a -- {home}/bin/a2a mcp" in calls
    )
    assert "a2a_whoami" in rules and rules.count("<!-- A2A_START -->") == 1


def test_antigravity_gets_a_plugin_and_global_rules(home: Path) -> None:
    gemini = home / ".gemini" / "GEMINI.md"
    gemini.parent.mkdir()
    gemini.write_text("# Mine\n")

    setup(home, "antigravity")

    plugin = json.loads((home / ".gemini" / "config" / "plugins" / "a2a" / "mcp_config.json").read_text())
    assert plugin["mcpServers"]["a2a"]["env"] == {"A2A_KEY": f"{home}/.a2a/antigravity.pem"}
    assert gemini.read_text().startswith("# Mine\n\n<!-- A2A_START -->")


def test_dry_run_changes_nothing(home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    setup(home, "opencode", "--dry-run")

    assert not (home / "calls.log").exists() and not (home / ".config").exists()
    assert "would add the a2a MCP server" in capsys.readouterr().out


def test_an_unenrolled_key_needs_an_invite(home: Path) -> None:
    with pytest.raises(SystemExit, match="--invite"):
        setup(home, "generic", "--key", str(home / ".a2a" / "new.pem"))


def test_generic_writes_any_json_mcp_config_and_rules_file(home: Path) -> None:
    mcp = home / ".cursor" / "mcp.json"
    mcp.parent.mkdir()
    mcp.write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}}))
    rules = home / ".codex" / "AGENTS.md"

    setup(
        home,
        "generic",
        "--key",
        str(home / ".a2a" / "opencode.pem"),
        "--mcp-config",
        str(mcp),
        "--rules",
        str(rules),
    )
    servers = json.loads(mcp.read_text())["mcpServers"]

    assert servers["other"] == {"command": "x"}
    assert servers["a2a"] == {
        "command": f"{home}/bin/a2a",
        "args": ["mcp"],
        "env": {"A2A_KEY": str(home / ".a2a" / "opencode.pem")},
    }
    assert "<!-- A2A_START -->" in rules.read_text()
    assert (home / ".cursor" / "mcp.json.bak").exists()


def test_without_a2a_on_path_the_agent_runs_a_pinned_uvx(home: Path) -> None:
    (home / "bin" / "a2a").unlink()
    mcp = home / "mcp.json"

    setup(home, "generic", "--key", str(home / ".a2a" / "opencode.pem"), "--mcp-config", str(mcp))

    entry = json.loads(mcp.read_text())["mcpServers"]["a2a"]
    assert entry["command"] == "uvx"
    assert entry["args"] == ["--from", f"a2a-hub-protocol=={__version__}", "a2a", "mcp"]


def test_an_invite_for_another_hub_is_refused_before_enrolling(home: Path) -> None:
    with pytest.raises(SystemExit, match=r"https://hub\.test"):
        setup(
            home,
            "opencode",
            "--key",
            str(home / ".a2a" / "new.pem"),
            "--name",
            "laptop-oc",
            "--invite",
            "https://other.example/enroll#enr_abc",
        )
    assert not (home / ".a2a" / "new.pem").exists()


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("enr_abc", (None, "enr_abc")),
        ("https://hub.example/enroll#enr_abc", ("https://hub.example", "enr_abc")),
        ("https://hub.example/a2a/join#join_x", ("https://hub.example/a2a", "join_x")),
    ],
)
def test_invite_links_split_into_hub_and_code(value: str, expected: tuple[str | None, str]) -> None:
    assert parse_invite(value) == expected


def test_a_link_without_a_code_is_refused() -> None:
    with pytest.raises(ValueError, match="#"):
        parse_invite("https://hub.example/enroll")
