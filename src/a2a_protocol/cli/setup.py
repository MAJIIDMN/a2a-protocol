"""`a2a setup <harness>`: connects a coding agent to the hub as its own device.

Each harness gets the `a2a` MCP server with its device's key, and either the Claude Code hooks or the
A2A rules block in its global rules file. MCP servers are added with the harness's own command where it
has one, so its config file keeps its comments.
"""

from __future__ import annotations

import argparse
import json
import shlex
import shutil
import subprocess
from collections.abc import Awaitable, Callable
from pathlib import Path

import anyio
import yaml

from a2a_protocol import __version__
from a2a_protocol.client import DEFAULT_KEY

HARNESSES = ("claude", "codex", "qwen", "opencode", "antigravity", "hermes", "generic")
PERMISSION_TIMEOUT = 660  # seconds: past the hook's own 10-minute wait for the phone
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
        "codex": lambda: _codex(a2a, env, rules),
        "qwen": lambda: _qwen(a2a, env, rules),
        "opencode": lambda: _opencode(a2a, env, rules),
        "antigravity": lambda: _antigravity(a2a, env, rules),
        "hermes": lambda: _hermes(a2a, env),
        "generic": lambda: _generic(a2a, env, advisory(rules), a.mcp_config, a.rules_file),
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


def _command(a2a: list[str], env: dict[str, str], *args: str) -> str:
    """A shell command line for a hook: the device's env, then `a2a` with `args`."""
    return " ".join([*(f"{k}={shlex.quote(v)}" for k, v in env.items()), *map(shlex.quote, [*a2a, *args])])


def _ours(entry: object) -> bool:
    text = json.dumps(entry)
    return "a2a" in text and (" hook --event" in text or " hook permission" in text)


def set_hooks(path: Path, events: dict[str, tuple[str, int]]) -> None:
    """Puts one A2A hook per event into a Claude-style hooks file, replacing earlier A2A hooks."""
    data = json.loads(path.read_text()) if path.exists() else {}
    all_hooks = data.setdefault("hooks", {})
    for event, (command, timeout) in events.items():
        keep = [e for e in all_hooks.get(event, []) if not _ours(e)]
        keep.append({"hooks": [{"type": "command", "command": command, "timeout": timeout}]})
        all_hooks[event] = keep
    _write_json(path, data)


def _hooks(
    a2a: list[str], env: dict[str, str], agent: str, inbox_events: tuple[str, ...]
) -> dict[str, tuple[str, int]]:
    """The inbox hooks plus the permission hook, which waits up to 10 minutes for the phone."""
    events = {e: (_command(a2a, env, "hook", "--event", e), 10) for e in inbox_events}
    events["PermissionRequest"] = (
        _command(a2a, env, "hook", "permission", "--agent", agent),
        PERMISSION_TIMEOUT,
    )
    return events


def _claude(a2a: list[str], env: dict[str, str]) -> list[Step]:
    flags = [f for k, v in env.items() for f in ("-e", f"{k}={v}")]
    settings = _home() / ".claude" / "settings.json"

    def mcp() -> None:
        _run("claude", "mcp", "remove", "--scope", "user", "a2a", check=False)
        _run("claude", "mcp", "add", "--scope", "user", *flags, "a2a", "--", *a2a, "mcp")

    events = _hooks(a2a, env, "claude", ("SessionStart", "UserPromptSubmit", "PostToolUse"))
    return [
        ("add the a2a MCP server with `claude mcp add --scope user`", mcp),
        (f"add the A2A hooks (inbox, permission) to {settings}", lambda: set_hooks(settings, events)),
    ]


def _codex(a2a: list[str], env: dict[str, str], rules: str) -> list[Step]:
    flags = [f for k, v in env.items() for f in ("--env", f"{k}={v}")]
    home = _home() / ".codex"

    def mcp() -> None:
        _run("codex", "mcp", "remove", "a2a", check=False)
        _run("codex", "mcp", "add", *flags, "a2a", "--", *a2a, "mcp")

    events = _hooks(a2a, env, "codex", ("SessionStart",))
    return [
        ("add the a2a MCP server with `codex mcp add`", mcp),
        (
            f"write the A2A rules block to {home / 'AGENTS.md'}",
            lambda: write_rules(home / "AGENTS.md", rules),
        ),
        (
            f"add the A2A hooks to {home / 'hooks.json'} (Codex asks you to trust them once)",
            lambda: set_hooks(home / "hooks.json", events),
        ),
    ]


def _qwen(a2a: list[str], env: dict[str, str], rules: str) -> list[Step]:
    settings = _home() / ".qwen" / "settings.json"
    events = _hooks(a2a, env, "qwen", ("SessionStart",))

    def configure() -> None:
        _add_server(settings, _server(a2a, env))
        set_hooks(settings, events)

    return [
        (f"add the a2a MCP server and the A2A hooks to {settings}", configure),
        (
            f"write the A2A rules block to {settings.parent / 'QWEN.md'}",
            lambda: write_rules(settings.parent / "QWEN.md", rules),
        ),
    ]


def _opencode(a2a: list[str], env: dict[str, str], rules: str) -> list[Step]:
    flags = [f for k, v in env.items() for f in ("--env", f"{k}={v}")]
    config = _home() / ".config" / "opencode"
    plugin = config / "plugins" / "a2a-approval.js"

    def write_plugin() -> None:
        plugin.parent.mkdir(parents=True, exist_ok=True)
        plugin.write_text(
            OPENCODE_PLUGIN.replace("__A2A__", json.dumps(a2a)).replace("__ENV__", json.dumps(env))
        )

    return [
        (
            "add the a2a MCP server with `opencode mcp add --global`",
            lambda: _run("opencode", "mcp", "add", "--global", *flags, "a2a", "--", *a2a, "mcp"),
        ),
        (
            f"write the A2A rules block to {config / 'AGENTS.md'}",
            lambda: write_rules(config / "AGENTS.md", rules),
        ),
        (f"write the permission plugin to {plugin}", write_plugin),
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
        # Antigravity runs PreToolUse before every tool call; the hook asks the phone only while away.
        _write_json(
            plugin / "hooks.json",
            {
                "a2a-permission": {
                    "PreToolUse": [
                        {
                            "matcher": "",
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": _command(
                                        a2a, env, "hook", "permission", "--agent", "antigravity"
                                    ),
                                    "timeout": PERMISSION_TIMEOUT,
                                }
                            ],
                        }
                    ]
                },
                "a2a-inbox": {
                    "SessionStart": [
                        {
                            "type": "command",
                            "command": _command(
                                a2a, env, "hook", "--event", "SessionStart", "--agent", "antigravity"
                            ),
                            "timeout": 10,
                        }
                    ]
                },
            },
        )

    return [
        (f"write the a2a plugin (MCP server, hooks) to {plugin}", write_plugin),
        (f"write the A2A rules block to {gemini}", lambda: write_rules(gemini, rules)),
    ]


def _hermes(a2a: list[str], env: dict[str, str]) -> list[Step]:
    home = _home() / ".hermes"
    plugin = home / "plugins" / "a2a-approval"

    def configure() -> None:
        path = home / "config.yaml"
        data = (yaml.safe_load(path.read_text()) if path.exists() else None) or {}
        data.setdefault("mcp_servers", {})["a2a"] = _server(a2a, env)
        plugins = data.setdefault("plugins", {})
        enabled = plugins.setdefault("enabled", [])
        if "a2a-approval" not in enabled:
            enabled.append("a2a-approval")
        approval = data.setdefault("security", {}).setdefault("approval", {})
        # builtin: when the owner is not away the plugin steps aside and Hermes asks as usual.
        approval.update(transport="a2a", transport_fallback="builtin")
        _backup(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump(data, sort_keys=False))

    def write_plugin() -> None:
        plugin.mkdir(parents=True, exist_ok=True)
        (plugin / "plugin.yaml").write_text(
            'name: a2a-approval\nversion: "1.0"\n'
            "description: Answer Hermes approval prompts from your phone through the A2A hub while away.\n"
        )
        (plugin / "__init__.py").write_text(
            HERMES_PLUGIN.replace("__A2A__", repr(a2a)).replace("__ENV__", repr(env))
        )

    return [
        (
            f"add the a2a MCP server and the approval transport to {home / 'config.yaml'} (drops comments)",
            configure,
        ),
        (f"write the approval plugin to {plugin}", write_plugin),
        (
            "Hermes reads each project's AGENTS.md: add the block there with `a2a rules --write AGENTS.md`",
            lambda: None,
        ),
    ]


OPENCODE_PLUGIN = """// Written by `a2a setup opencode`. While you are away (`a2a away on`), OpenCode's
// permission prompts go to your phone through the A2A hub; otherwise OpenCode asks as usual.
import { spawn } from "node:child_process"

const A2A = __A2A__
const ENV = __ENV__

function ask(evaluation) {
  return new Promise((resolve) => {
    const child = spawn(A2A[0], [...A2A.slice(1), "hook", "permission", "--agent", "opencode"], {
      env: { ...process.env, ...ENV },
    })
    let out = ""
    child.stdout.on("data", (chunk) => (out += chunk))
    child.on("error", () => resolve(null))
    child.on("close", () => {
      try {
        resolve(JSON.parse(out))
      } catch {
        resolve(null)
      }
    })
    child.stdin.end(JSON.stringify(evaluation))
  })
}

export default {
  id: "a2a-approval",
  async setup(ctx) {
    await ctx.permission.hook("evaluate", async (event) => {
      if (event.effect !== "ask") return
      const answer = await ask({ action: event.action, resources: event.resources, metadata: event.metadata })
      if (answer?.status === "allow" || answer?.status === "deny") {
        event.effect = answer.status
        if (answer.message) event.message = answer.message
      }
    })
  },
}
"""

HERMES_PLUGIN = '''"""Written by `a2a setup hermes`: Hermes approval prompts go to your phone while away."""

import json
import os
import subprocess

A2A = __A2A__
ENV = __ENV__


def present(request):
    event = {"tool_name": "terminal", "tool_input": {"command": request.command}}
    wait = max(5, int(request.timeout_seconds) - 10)  # answer before Hermes gives up on the transport
    done = subprocess.run(
        [*A2A, "hook", "permission", "--agent", "hermes", "--timeout", str(wait)],
        input=json.dumps(event),
        capture_output=True,
        text=True,
        timeout=request.timeout_seconds,
        env={**os.environ, **ENV},
    )
    choice = json.loads(done.stdout or "{}").get("choice")
    if choice is None:
        raise RuntimeError("not away")  # transport_fallback: builtin shows Hermes' own prompt
    return request.respond(choice)


def register(ctx):
    ctx.register_approval_transport("a2a", present)
'''


ASK_BULLET = """\
- Before pushing, deleting, deploying or spending money, call `a2a_ask_approval` and go on only
  when it says `approved`. When it says `not_away`, ask the user in the chat instead. While the user
  is away it is the only way their phone hears about a risky step.
"""


def advisory(rules: str) -> str:
    """The rules block plus the `a2a_ask_approval` bullet, for agents without a permission hook."""
    return rules.replace("<!-- A2A_END -->", ASK_BULLET + "<!-- A2A_END -->")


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
