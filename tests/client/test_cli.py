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
