from pathlib import Path

import pytest

from a2a_protocol.client import ClientConfig


@pytest.fixture
def config(tmp_path: Path) -> Path:
    (tmp_path / "work" / "jobs" / "src").mkdir(parents=True)
    path = tmp_path / "config.yaml"
    path.write_text(
        f"hub: https://hub.test/\nagent_id: laptop.main\nkey_file: {tmp_path}/main.pem\n"
        f"key_dir: {tmp_path}/keys\n"
        f"agents:\n  {tmp_path}/work: laptop.work\n  {tmp_path}/work/jobs: laptop.jobs\n"
    )
    return path


def test_deepest_directory_picks_the_agent(config: Path, tmp_path: Path) -> None:
    got = ClientConfig.load(config, cwd=tmp_path / "work" / "jobs" / "src")

    assert got == ClientConfig("https://hub.test", "laptop.jobs", tmp_path / "keys" / "laptop.jobs.pem")


def test_outside_every_directory_falls_back_to_agent_id(config: Path, tmp_path: Path) -> None:
    got = ClientConfig.load(config, cwd=tmp_path)

    assert got == ClientConfig("https://hub.test", "laptop.main", tmp_path / "main.pem")


def test_env_overrides_the_directory(config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("A2A_AGENT", "laptop.other")

    assert ClientConfig.load(config, cwd=tmp_path / "work").agent_id == "laptop.other"
