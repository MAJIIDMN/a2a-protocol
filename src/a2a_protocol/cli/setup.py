"""`a2a setup <harness>`: connects a coding agent to the hub as its own device.

Each harness gets the `a2a` MCP server with its device's key, and either the Claude Code hooks or the
A2A rules block in its global rules file. MCP servers are added with the harness's own command where it
has one, so its config file keeps its comments.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
from collections.abc import Awaitable, Callable
from pathlib import Path

import anyio
import yaml

from a2a_protocol import __version__
from a2a_protocol.client import DEFAULT_KEY

HARNESSES = ("claude", "opencode", "antigravity", "generic")
Step = tuple[str, Callable[[], None]]
Enroll = Callable[[argparse.Namespace], Awaitable[object]]


def setup(a: argparse.Namespace, enroll: Enroll, rules: str) -> None:
    config = Path(a.config).expanduser()
    data = (yaml.safe_load(config.read_text()) if config.exists() else None) or {}
    default_key = Path(str(data.get("key_file", DEFAULT_KEY))).expanduser()
    key = (
        Path(a.key).expanduser()
        if a.key
        else (default_key if a.harness == "claude" else _home() / ".a2a" / f"{a.harness}.pem")
    )
    enrolled = str(key) in {str(Path(str(k)).expanduser()) for k in (data.get("devices") or {})}
    if not enrolled and not a.code:
        raise SystemExit(f"a2a: {key} is not an enrolled device; pass --invite and --name to enroll it")
    if not enrolled and not a.name:
        raise SystemExit("a2a: --name is needed to enroll, for example laptop-opencode")
    if (a.mcp_config or a.rules_file) and a.harness != "generic":
        raise SystemExit("a2a: --mcp-config and --rules are for `a2a setup generic`")
    a2a = _a2a_command()
    env = {} if key == default_key else {"A2A_KEY": str(key)}

    steps: list[Step] = []
    if not enrolled:
        steps.append((f"enroll {a.name} with key {key}", lambda: _enroll(a, enroll, key)))
    steps += {
        "claude": lambda: _claude(a2a, env),
        "opencode": lambda: _opencode(a2a, env, rules),
        "antigravity": lambda: _antigravity(a2a, env, rules),
        "generic": lambda: _generic(a2a, env, rules, a.mcp_config, a.rules_file),
    }[a.harness]()
    for description, run in steps:
        print(("would " if a.dry_run else "") + description)
        if not a.dry_run:
            run()


def _a2a_command() -> list[str]:
    """The installed `a2a`, or a pinned uvx run when setup itself runs from uvx's throwaway cache."""
    found = shutil.which("a2a")
    # shortcut: uvx keeps throwaway environments under archive-v0 in its cache; match uv if that changes.
    if found and "archive-v0" not in Path(found).resolve().parts:
        return [found]
    return ["uvx", "--from", f"a2a-hub-protocol=={__version__}", "a2a"]


def _server(a2a: list[str], env: dict[str, str]) -> dict[str, object]:
    return {"command": a2a[0], "args": [*a2a[1:], "mcp"], "env": env}


def _home() -> Path:
    return Path.home()


def _enroll(a: argparse.Namespace, enroll: Enroll, key: Path) -> None:
    anyio.run(enroll, argparse.Namespace(code=a.code, name=a.name, hub=a.hub, key=str(key), config=a.config))


def _run(*cmd: str, check: bool = True) -> None:
    if shutil.which(cmd[0]) is None:
        raise SystemExit(f"a2a: {cmd[0]} is not on PATH")
    subprocess.run(
        cmd, check=check, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL if not check else None
    )


def _backup(path: Path) -> None:
    if path.exists():
        shutil.copy2(path, path.with_name(path.name + ".bak"))


def _write_json(path: Path, value: object) -> None:
    _backup(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2) + "\n")


def write_rules(path: Path, rules: str) -> None:
    text = path.read_text() if path.exists() else ""
    start, end = text.find("<!-- A2A_START -->"), text.find("<!-- A2A_END -->")
    if start != -1 and end > start:
        text = text[:start] + rules + text[end + len("<!-- A2A_END -->") :].removeprefix("\n")
    else:
        text = (text.rstrip("\n") + "\n\n" if text.strip() else "") + rules
    _backup(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _claude(a2a: list[str], env: dict[str, str]) -> list[Step]:
    flags = [f for k, v in env.items() for f in ("-e", f"{k}={v}")]
    settings = _home() / ".claude" / "settings.json"

    def mcp() -> None:
        _run("claude", "mcp", "remove", "--scope", "user", "a2a", check=False)
        _run("claude", "mcp", "add", "--scope", "user", *flags, "a2a", "--", *a2a, "mcp")

    def hooks() -> None:
        data = json.loads(settings.read_text()) if settings.exists() else {}
        all_hooks = data.setdefault("hooks", {})
        for event in ("SessionStart", "UserPromptSubmit"):
            keep = [
                e
                for e in all_hooks.get(event, [])
                if not any(
                    " hook --event" in h.get("command", "") and "a2a" in h.get("command", "")
                    for h in e.get("hooks", [])
                )
            ]
            command = " ".join([*(f"{k}={v}" for k, v in env.items()), *a2a, "hook", "--event", event])
            keep.append({"hooks": [{"type": "command", "command": command, "timeout": 10}]})
            all_hooks[event] = keep
        _write_json(settings, data)

    return [
        ("add the a2a MCP server with `claude mcp add --scope user`", mcp),
        (f"add the A2A hooks to {settings}", hooks),
    ]


def _opencode(a2a: list[str], env: dict[str, str], rules: str) -> list[Step]:
    flags = [f for k, v in env.items() for f in ("--env", f"{k}={v}")]
    agents = _home() / ".config" / "opencode" / "AGENTS.md"
    return [
        (
            "add the a2a MCP server with `opencode mcp add --global`",
            lambda: _run("opencode", "mcp", "add", "--global", *flags, "a2a", "--", *a2a, "mcp"),
        ),
        (f"write the A2A rules block to {agents}", lambda: write_rules(agents, rules)),
    ]


def _antigravity(a2a: list[str], env: dict[str, str], rules: str) -> list[Step]:
    plugin = _home() / ".gemini" / "config" / "plugins" / "a2a"
    gemini = _home() / ".gemini" / "GEMINI.md"

    def write_plugin() -> None:
        _write_json(plugin / "mcp_config.json", {"mcpServers": {"a2a": _server(a2a, env)}})
        if not (plugin / "plugin.json").exists():
            _write_json(
                plugin / "plugin.json",
                {
                    "name": "a2a",
                    "displayName": "A2A",
                    "description": "The a2a MCP server: devices, sessions, inbox, approvals.",
                },
            )

    return [
        (f"write the a2a MCP plugin to {plugin}", write_plugin),
        (f"write the A2A rules block to {gemini}", lambda: write_rules(gemini, rules)),
    ]


def _generic(
    a2a: list[str], env: dict[str, str], rules: str, mcp_config: str | None, rules_file: str | None
) -> list[Step]:
    """Any other agent: the MCP entry goes into a JSON file with an `mcpServers` map (the format most
    agents read), the rules into its rules file; either is printed instead when no file is given."""
    server = _server(a2a, env)
    steps: list[Step] = []
    if mcp_config:
        path = Path(mcp_config).expanduser()
        steps.append((f"add the a2a MCP server to {path}", lambda: _add_server(path, server)))
    else:
        snippet = json.dumps({"mcpServers": {"a2a": server}}, indent=2)
        steps.append(("print the MCP config for your agent", lambda: print(snippet)))
    if rules_file:
        target = Path(rules_file).expanduser()
        steps.append((f"write the A2A rules block to {target}", lambda: write_rules(target, rules)))
    else:
        steps.append(("print the rules block for your agent's rules file", lambda: print(rules, end="")))
    return steps


def _add_server(path: Path, server: dict[str, object]) -> None:
    text = path.read_text() if path.exists() else ""
    try:
        data = json.loads(text) if text.strip() else {}
    except json.JSONDecodeError as e:
        raise SystemExit(f"a2a: {path} is not plain JSON ({e}); add the a2a server by hand") from None
    if not isinstance(data, dict) or not isinstance(data.setdefault("mcpServers", {}), dict):
        raise SystemExit(f"a2a: {path} has no mcpServers map; add the a2a server by hand")
    data["mcpServers"]["a2a"] = server
    _write_json(path, data)
