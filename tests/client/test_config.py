from pathlib import Path

import pytest

from a2a_protocol.client import ClientConfig


@pytest.fixture
def config(tmp_path: Path) -> Path:
    (tmp_path / "work" / "jobs" / "src").mkdir(parents=True)
    path = tmp_path / "config.yaml"
    path.write_text(
        f"hub: https://hub.test/\nkey_file: {tmp_path}/device.pem\n"
        f"devices:\n  {tmp_path}/device.pem: dev_main\n  {tmp_path}/other.pem: dev_other\n"
        f"sessions:\n  {tmp_path}/work: majiid/work\n  {tmp_path}/work/jobs: majiid/job-hunt\n"
    )
    return path


def test_deepest_folder_picks_the_session(config: Path, tmp_path: Path) -> None:
    got = ClientConfig.load(config, cwd=tmp_path / "work" / "jobs" / "src")

    assert got == ClientConfig("https://hub.test", "dev_main", tmp_path / "device.pem", "majiid/job-hunt")


def test_outside_every_mapped_folder_the_folder_name_is_the_session(config: Path, tmp_path: Path) -> None:
    (tmp_path / "notes").mkdir()

    assert ClientConfig.load(config, cwd=tmp_path / "notes").session == "notes"


def test_env_picks_the_key_and_the_session(
    config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("A2A_KEY", str(tmp_path / "other.pem"))
    monkeypatch.setenv("A2A_SESSION", "budi/plans")

    got = ClientConfig.load(config, cwd=tmp_path / "work")

    assert (got.agent_id, got.session) == ("dev_other", "budi/plans")


def test_an_unknown_key_says_to_enroll(config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("A2A_KEY", str(tmp_path / "nope.pem"))

    with pytest.raises(ValueError, match="a2a enroll"):
        ClientConfig.load(config, cwd=tmp_path)
