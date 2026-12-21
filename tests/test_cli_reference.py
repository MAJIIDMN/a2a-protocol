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
