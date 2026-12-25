"""docs/cli.md lists every command and MCP tool, and every command explains itself in --help."""

import argparse
import re
from collections.abc import Iterator
from pathlib import Path

import anyio

from a2a_protocol.cli import parser
from a2a_protocol.mcp import create_server
from a2a_protocol.server.cli import parser as hub_parser

REFERENCE = (Path(__file__).parent.parent / "docs" / "cli.md").read_text()


def commands(p: argparse.ArgumentParser, prefix: str) -> Iterator[tuple[str, argparse.ArgumentParser, str]]:
    """(command path, its parser, its help) for every command that runs something."""
    for action in p._actions:
        if isinstance(action, argparse._SubParsersAction):
            helps = {choice.dest: choice.help or "" for choice in action._choices_actions}
            for name, child in action.choices.items():
                path = f"{prefix} {name}"
                if any(isinstance(a, argparse._SubParsersAction) for a in child._actions):
                    yield from commands(child, path)
                else:
                    yield path, child, helps[name]


ALL = [*commands(parser(), "a2a"), *commands(hub_parser(), "a2a-hub")]


def test_every_command_is_in_the_reference() -> None:
    missing = [path for path, _, _ in ALL if not re.search(rf"`{re.escape(path)}( |`)", REFERENCE)]

    assert missing == []


def test_every_command_and_argument_has_help() -> None:
    no_help = [path for path, _, text in ALL if not text]
    bare_args = [
        f"{path} {a.dest}"
        for path, child, _ in ALL
        for a in child._actions
        if not isinstance(a, argparse._HelpAction) and not a.help
    ]

    assert no_help == [] and bare_args == []


def test_every_mcp_tool_is_in_the_reference() -> None:
    async def names() -> list[str]:
        return [tool.name for tool in await create_server(lambda: None).list_tools()]  # type: ignore[arg-type,return-value]

    missing = [name for name in anyio.run(names) if f"`{name}`" not in REFERENCE]

    assert missing == []


# Every `a2a` command a user can run has an MCP tool, so the user can ask an agent to do it.
# Commands left out only set up or run this machine, where the agent uses the shell.
MCP_FOR = {
    "a2a whoami": "a2a_whoami",
    "a2a devices": "a2a_devices",
    "a2a device add": "a2a_device_invite",
    "a2a device revoke": "a2a_device_invite_revoke",
    "a2a device list": "a2a_device_list",
    "a2a device rename": "a2a_device_rename",
    "a2a device disable": "a2a_device_disable",
    "a2a session list": "a2a_session_list",
    "a2a session create": "a2a_session_create",
    "a2a session join": "a2a_session_join",
    "a2a session use": "a2a_session_use",
    "a2a session show": "a2a_session_show",
    "a2a session leave": "a2a_session_leave",
    "a2a session members": "a2a_session_members",
    "a2a session code": "a2a_session_code",
    "a2a session revoke": "a2a_session_revoke",
    "a2a session transfer": "a2a_session_transfer",
    "a2a session rename": "a2a_session_rename",
    "a2a session archive": "a2a_session_archive",
    "a2a budget show": "a2a_budget",
    "a2a budget set": "a2a_budget_set",
    "a2a schedule add": "a2a_schedule_create",
    "a2a schedule list": "a2a_schedules",
    "a2a schedule delete": "a2a_schedule_delete",
    "a2a send": "a2a_send",
    "a2a task": "a2a_task",
    "a2a inbox": "a2a_inbox",
    "a2a ack": "a2a_ack",
    "a2a reply": "a2a_reply",
    "a2a approvals": "a2a_approvals",
    "a2a approve": "a2a_decide",
    "a2a reject": "a2a_decide",
    "a2a grants": "a2a_grants",
    "a2a grant add": "a2a_grant",
    "a2a grant revoke": "a2a_grant_revoke",
    "a2a snapshot save": "a2a_snapshot_save",
    "a2a snapshot latest": "a2a_snapshot_latest",
    "a2a upload": "a2a_upload",
    "a2a away": "a2a_away",
}
MACHINE_ONLY = {
    "a2a enroll",  # a new device has no MCP server before it enrolls
    "a2a setup",  # writes the harness config the MCP server is started from
    "a2a rules",  # writes a rules file in the folder
    "a2a doctor",  # checks this machine's install
    "a2a worker",  # a long-running process
    "a2a mcp",  # the MCP server itself
    "a2a hook",  # called by the harness
    "a2a completion",  # shell completion script
}


def test_every_user_command_has_an_mcp_tool() -> None:
    async def names() -> set[str]:
        return {tool.name for tool in await create_server(lambda: None).list_tools()}  # type: ignore[arg-type,return-value]

    tools = anyio.run(names)
    user = {path for path, _, _ in commands(parser(), "a2a")} - MACHINE_ONLY

    assert user - MCP_FOR.keys() == set()
    assert {path: MCP_FOR[path] for path in user if MCP_FOR[path] not in tools} == {}


def test_every_mcp_tool_says_whether_it_reads_or_destroys() -> None:
    async def tools() -> dict[str, object]:
        return {t.name: t.annotations for t in await create_server(lambda: None).list_tools()}  # type: ignore[arg-type]

    hints = anyio.run(tools)
    destructive = {name for name, a in hints.items() if a and a.destructive_hint}  # type: ignore[attr-defined]

    assert [name for name, a in hints.items() if a is None] == []
    assert hints["a2a_inbox"].read_only_hint  # type: ignore[attr-defined]
    assert {"a2a_device_disable", "a2a_session_revoke", "a2a_grant_revoke"} <= destructive
    assert not destructive & {"a2a_whoami", "a2a_send", "a2a_session_create"}
