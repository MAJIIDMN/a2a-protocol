"""`a2a completion bash` and `a2a-hub completion bash`, sourced in a real bash, complete what --help lists."""

import shutil
import subprocess
from collections.abc import Callable

import pytest

from a2a_protocol.cli import main
from a2a_protocol.server.cli import main as hub_main

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


def script(capsys: pytest.CaptureFixture[str], run: Callable[[list[str]], int]) -> str:
    assert run(["completion", "bash"]) == 0
    return capsys.readouterr().out


def complete(source: str, line: str) -> list[str]:
    """What bash offers for `line`; a trailing space means a new, empty word."""
    words = line.split() + ([""] if line.endswith(" ") else [])
    func = "_" + words[0].replace("-", "_") + "_complete"
    quoted = " ".join(f"'{w}'" for w in words)
    run = f'COMP_WORDS=({quoted}); COMP_CWORD={len(words) - 1}; {func}; printf "%s\\n" "${{COMPREPLY[@]}}"'
    out = subprocess.run(
        ["bash", "-c", f"{source}\n{run}"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return sorted(w for w in out.splitlines() if w)


@pytest.fixture
def a2a(capsys: pytest.CaptureFixture[str]) -> str:
    return script(capsys, main)


def test_commands_and_nested_commands(a2a: str) -> None:
    assert complete(a2a, "a2a se") == ["send", "session", "setup"]
    assert complete(a2a, "a2a session ar") == ["archive"]


def test_flags_only_after_a_dash(a2a: str) -> None:
    assert complete(a2a, "a2a send --") == ["--help", "--session", "--task", "--wait"]


def test_choices_of_arguments_and_options(a2a: str) -> None:
    assert complete(a2a, "a2a setup o") == ["opencode"]
    assert complete(a2a, "a2a approvals --state ") == ["decided", "expired", "pending"]


def test_a_free_value_leaves_bash_to_complete_files(a2a: str) -> None:
    assert complete(a2a, "a2a send --session ") == []


def test_the_hub_cli_completes_without_hub_settings(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("A2A_DATABASE_URL", "postgresql://nowhere/none")
    hub = script(capsys, hub_main)

    assert complete(hub, "a2a-hub ret") == ["retention"]
    assert complete(hub, "a2a-hub completion ") == ["bash", "fish", "zsh"]
