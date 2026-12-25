"""`a2a setup <harness>` with fake harness CLIs on PATH and a temporary home."""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from a2a_protocol import __version__
from a2a_protocol.cli import main
from a2a_protocol.client import parse_invite


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("claude", "codex", "opencode", "a2a"):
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
        f"  {a2a}/codex.pem: dev_cx\n  {a2a}/qwen.pem: dev_qw\n  {a2a}/hermes.pem: dev_hm\n"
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
    assert [h["hooks"][0]["command"] for h in data["hooks"]["PostToolUse"]] == [
        f"{home}/bin/a2a hook --event PostToolUse"
    ]
    assert data["hooks"]["PermissionRequest"] == [
        {
            "hooks": [
                {
                    "type": "command",
                    "command": f"{home}/bin/a2a hook permission --agent claude",
                    "timeout": 660,
                }
            ]
        }
    ]


def test_codex_gets_mcp_rules_and_hooks_with_its_own_key(home: Path) -> None:
    setup(home, "codex")
    setup(home, "codex")

    hooks = json.loads((home / ".codex" / "hooks.json").read_text())["hooks"]
    calls = (home / "calls.log").read_text()
    key = f"A2A_KEY={home}/.a2a/codex.pem"
    assert f"codex mcp add --env {key} a2a -- {home}/bin/a2a mcp" in calls
    assert [h["hooks"][0]["command"] for h in hooks["PermissionRequest"]] == [
        f"{key} {home}/bin/a2a hook permission --agent codex"
    ]
    assert hooks["SessionStart"][0]["hooks"][0]["command"].endswith("hook --event SessionStart")
    assert "a2a_whoami" in (home / ".codex" / "AGENTS.md").read_text()


def test_qwen_gets_everything_in_its_settings_file(home: Path) -> None:
    settings = home / ".qwen" / "settings.json"
    settings.parent.mkdir()
    settings.write_text(json.dumps({"theme": "dark"}))

    setup(home, "qwen")

    data = json.loads(settings.read_text())
    assert data["theme"] == "dark" and data["mcpServers"]["a2a"]["args"] == ["mcp"]
    assert data["hooks"]["PermissionRequest"][0]["hooks"][0]["command"].endswith("permission --agent qwen")
    assert (home / ".qwen" / "QWEN.md").exists()


def test_opencode_gets_a_permission_plugin(home: Path) -> None:
    setup(home, "opencode")

    plugin = (home / ".config" / "opencode" / "plugins" / "a2a-approval.js").read_text()
    assert f'const A2A = ["{home}/bin/a2a"]' in plugin
    assert f'const ENV = {{"A2A_KEY": "{home}/.a2a/opencode.pem"}}' in plugin
    assert 'ctx.permission.hook("evaluate"' in plugin


def test_antigravity_plugin_carries_the_permission_and_inbox_hooks(home: Path) -> None:
    setup(home, "antigravity")

    hooks = json.loads((home / ".gemini" / "config" / "plugins" / "a2a" / "hooks.json").read_text())
    pre = hooks["a2a-permission"]["PreToolUse"][0]
    assert pre["matcher"] == "" and pre["hooks"][0]["timeout"] == 660
    assert pre["hooks"][0]["command"].endswith("hook permission --agent antigravity")
    assert hooks["a2a-inbox"]["SessionStart"][0]["command"].endswith(
        "--event SessionStart --agent antigravity"
    )


def test_hermes_gets_mcp_and_the_approval_transport(home: Path) -> None:
    config = home / ".hermes" / "config.yaml"
    config.parent.mkdir()
    config.write_text("model: hermes-4\nplugins:\n  enabled: [other]\n")

    setup(home, "hermes")
    setup(home, "hermes")

    data = yaml.safe_load(config.read_text())
    plugin = home / ".hermes" / "plugins" / "a2a-approval"
    assert data["model"] == "hermes-4" and data["plugins"]["enabled"] == ["other", "a2a-approval"]
    assert data["security"]["approval"] == {"transport": "a2a", "transport_fallback": "builtin"}
    assert data["mcp_servers"]["a2a"]["env"] == {"A2A_KEY": f"{home}/.a2a/hermes.pem"}
    assert "register_approval_transport" in (plugin / "__init__.py").read_text()
    assert yaml.safe_load((plugin / "plugin.yaml").read_text())["name"] == "a2a-approval"


def test_the_hermes_plugin_steps_aside_when_the_hook_gives_no_choice(home: Path) -> None:
    setup(home, "hermes")
    module: dict[str, Any] = {}
    exec((home / ".hermes" / "plugins" / "a2a-approval" / "__init__.py").read_text(), module)
    request = SimpleNamespace(command="rm -rf build", timeout_seconds=300, respond=lambda c: c)

    with pytest.raises(RuntimeError, match="not away"):  # Hermes then shows its own prompt
        module["present"](request)

    assert "a2a hook permission --agent hermes --timeout 290" in (home / "calls.log").read_text()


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
    assert "<!-- A2A_START -->" in rules.read_text() and "a2a_ask_approval" in rules.read_text()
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
