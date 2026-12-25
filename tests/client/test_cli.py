import io
import json
import os
from pathlib import Path
from typing import Any

import pytest

import a2a_protocol
from a2a_protocol.cli import main
from a2a_protocol.notes import main as entry
from a2a_protocol.notes import save_note
from a2a_protocol.server import cli as hub_cli


def test_hook_is_silent_inside_a_worker_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("A2A_WORKER", "1")

    code = main(["--config", str(tmp_path / "missing.yaml"), "hook"])

    assert code == 0 and capsys.readouterr() == ("", "")


def test_hook_never_fails_the_session(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["--config", str(tmp_path / "missing.yaml"), "hook"])

    assert code == 0 and capsys.readouterr().out == ""


def test_rules_block_is_written_once_and_updated_in_place(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rules = tmp_path / "AGENTS.md"
    rules.write_text("# My rules\n\nKeep this.\n")

    main(["rules", "--write", str(rules)])
    main(["rules", "--write", str(rules)])
    main(["rules"])
    text = rules.read_text()

    assert text.startswith("# My rules\n\nKeep this.\n")
    assert text.count("<!-- A2A_START -->") == 1 and text.count("<!-- A2A_END -->") == 1
    assert "a2a_whoami" in text and "a2a_whoami" in capsys.readouterr().out


def test_worker_reports_a_policy_mistake_in_one_line(tmp_path: Path) -> None:
    policy = tmp_path / "worker.yaml"
    policy.write_text(
        "hub: https://hub.test\ndevice_id: dev_x\nmode: auto_run\nsessions: [a/b]\n"
        "runner:\n  type: command\n  preset: codex\n"
    )

    with pytest.raises(SystemExit, match="unrestricted"):
        main(["worker", str(policy)])


def test_doctor_names_the_missing_config(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as done:
        main(["--config", str(tmp_path / "none.yaml"), "doctor"])

    assert done.value.code == 1 and "FAIL  config" in capsys.readouterr().out


@pytest.mark.parametrize(("value", "seconds"), [("3600", 3600), ("30m", 1800), ("6h", 21600), ("1d", 86400)])
def test_intervals_read_as_seconds(value: str, seconds: int) -> None:
    from a2a_protocol.cli import seconds as parse

    assert parse(value) == seconds


def test_a_network_error_without_a_message_is_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx

    from a2a_protocol import cli

    def timeout(*_: object) -> None:
        raise httpx.ReadTimeout("")

    monkeypatch.setattr(cli.anyio, "run", timeout)
    code = main(["--config", str(tmp_path / "c.yaml"), "devices"])

    assert code == 1 and "ReadTimeout" in capsys.readouterr().err


def test_a_note_on_an_approval_reaches_claude_after_the_tool_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Claude Code's PermissionRequest hook cannot add context on allow, so PostToolUse does."""
    monkeypatch.setenv("HOME", str(tmp_path))
    save_note("s1", "push to staging")
    event = json.dumps({"session_id": "s1", "hook_event_name": "PostToolUse"})

    outputs = []
    for _ in range(2):
        monkeypatch.setattr("sys.stdin", io.StringIO(event))
        entry(["hook", "--event", "PostToolUse"])
        outputs.append(capsys.readouterr().out)

    context = json.loads(outputs[0])["hookSpecificOutput"]
    assert context["hookEventName"] == "PostToolUse"
    assert "push to staging" in context["additionalContext"]
    assert outputs[1] == ""  # given once


def test_a_stale_note_is_dropped_instead_of_landing_on_a_later_tool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A tool that fails fires no PostToolUse, so its note must not wait for the next tool forever."""
    monkeypatch.setenv("HOME", str(tmp_path))
    save_note("s1", "push to staging")
    note = next((tmp_path / ".a2a/state/notes").iterdir())
    hour_ago = note.stat().st_mtime - 3600
    os.utime(note, (hour_ago, hour_ago))
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"session_id": "s1"})))

    entry(["hook", "--event", "PostToolUse"])

    assert capsys.readouterr().out == ""
    assert not note.exists()


@pytest.mark.parametrize("stdin", ["[]", "42", "not json", ""])
def test_the_post_tool_use_hook_never_fails_on_odd_input(
    stdin: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr("sys.stdin", io.StringIO(stdin))

    assert entry(["hook", "--event", "PostToolUse"]) == 0
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("entry", [main, hub_cli.main])
def test_both_clis_print_the_installed_version(entry: Any, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as done:
        entry(["--version"])
    assert done.value.code == 0
    assert capsys.readouterr().out.split()[-1] == a2a_protocol.__version__
