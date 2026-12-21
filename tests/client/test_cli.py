from pathlib import Path

import pytest

from a2a_protocol.cli import main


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
