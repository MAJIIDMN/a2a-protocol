"""`a2a doctor`: checks each link from this folder to the hub and says what to fix."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import anyio
import httpx

from a2a_protocol import __version__
from a2a_protocol.client import ClientConfig, HubClient

Report = Callable[[str, str, str], None]
AGENT_FILES = {
    "Claude Code hooks": (Path(".claude/settings.json"), " hook --event"),
    "OpenCode rules": (Path(".config/opencode/AGENTS.md"), "<!-- A2A_START -->"),
    "Antigravity rules": (Path(".gemini/GEMINI.md"), "<!-- A2A_START -->"),
}


def run(config_path: Path, home: Path | None = None, http: httpx.AsyncClient | None = None) -> int:
    """Prints one line per check; returns 1 when a check failed."""
    failed = []

    def report(state: str, check: str, detail: str) -> None:
        print(f"{state:4}  {check}: {detail}")
        if state == "FAIL":
            failed.append(check)

    print(f"a2a {__version__}")
    anyio.run(_checks, config_path, home or Path.home(), report, http)
    return 1 if failed else 0


async def _checks(config_path: Path, home: Path, report: Report, http: httpx.AsyncClient | None) -> None:
    if not config_path.exists():
        report("FAIL", "config", f"{config_path} is missing; run `a2a setup AGENT --invite LINK --name NAME`")
        return
    try:
        config = ClientConfig.load(config_path)
    except (ValueError, KeyError, OSError) as e:
        report("FAIL", "config", str(e))
        return
    report("ok", "config", f"{config_path}, hub {config.hub}")
    if not config.key_file.exists():
        report("FAIL", "key", f"{config.key_file} is missing; enroll this device again with a new invite")
        return
    mode = config.key_file.stat().st_mode & 0o777
    report("ok" if mode & 0o077 == 0 else "WARN", "key", f"{config.key_file} (mode {mode:o})")

    owns = http is None
    http = http or httpx.AsyncClient(timeout=10)
    try:
        try:
            health = await http.get(f"{config.hub}/healthz")
            health.raise_for_status()
        except httpx.HTTPError as e:
            report(
                "FAIL",
                "hub",
                f"{config.hub} does not answer ({e.__class__.__name__}); check the URL and network",
            )
            return
        report("ok", "hub", f"{config.hub} answers")
        client = HubClient.from_config(config, http)
        try:
            me: dict[str, Any] = await client.call("directory/Get", {"device": config.agent_id})
        except Exception as e:
            report("FAIL", "device", f"{config.agent_id} cannot sign in ({e}); it may be disabled or revoked")
            return
        report("ok", "device", f"{me['deviceName']} ({config.agent_id})")
        try:
            session = await client.call("session/Get", {"session": config.session})
            report("ok", "session", f"{session['sessionName']} for this folder")
        except Exception:
            report(
                "WARN",
                "session",
                f"{config.session!r} (from this folder) is not a session of this device; "
                "join one or map the folder with `a2a session use NAME`",
            )
    finally:
        if owns:
            await http.aclose()

    found = []
    for name, (relative, marker) in AGENT_FILES.items():
        path = home / relative
        if path.exists() and marker in path.read_text(errors="replace"):
            found.append(name)
    if found:
        report("ok", "agents", ", ".join(found))
    else:
        report("WARN", "agents", "no agent is set up on this machine; run `a2a setup AGENT`")
