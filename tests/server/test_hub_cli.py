"""a2a-hub against a SQLite hub database, then real enrollment and calls to prove the devices work."""

import json
from pathlib import Path

import anyio
import httpx
import pytest

from a2a_protocol.auth import AgentKey
from a2a_protocol.client import HubClient
from a2a_protocol.server.cli import create_app, main
from a2a_protocol.server.settings import Settings


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        hub_url="https://hub.test",
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'hub.db'}",
        signing_key_file=tmp_path / "signing.pem",
        signing_key_id="hub-1",
        file_secret_file=tmp_path / "file-secret",
        file_dir=tmp_path / "files",
    )


def admin(settings: Settings, capsys: pytest.CaptureFixture[str], *argv: str) -> object:
    assert main(list(argv), settings) == 0
    return json.loads(capsys.readouterr().out)


async def enroll(http: httpx.AsyncClient, code: str, label: str) -> HubClient:
    key = AgentKey.generate(kid="pending")
    got = await http.post("/enroll", json={"code": code, "label": label, "publicJwk": key.public_jwk()})
    assert got.status_code == 201, got.text
    return HubClient("https://hub.test", AgentKey(got.json()["deviceId"], key.alg, key.private_key), http)


def test_init_creates_secrets_once(settings: Settings, capsys: pytest.CaptureFixture[str]) -> None:
    first = admin(settings, capsys, "init")
    again = admin(settings, capsys, "init")

    assert first == {
        "created": {
            "signingKey": str(settings.signing_key_file),
            "vapidKey": str(settings.vapid_path),
            "fileSecret": str(settings.file_secret_file),
        },
        "migrated": True,
    }
    assert again == {"created": {}, "migrated": True}
    assert settings.signing_key_file.stat().st_mode & 0o777 == 0o600


def test_owner_code_enrolls_devices_that_see_each_other(
    settings: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    admin(settings, capsys, "init")
    owner = admin(settings, capsys, "owner", "create", "majiid")
    second = admin(settings, capsys, "owner", "code", "majiid")

    async def run() -> tuple[list[str], str]:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(settings)), base_url="https://hub.test"
        ) as http:
            await enroll(http, owner["enrollmentCode"], "laptop")  # type: ignore[index]
            vps = await enroll(http, second["enrollmentCode"], "vps")  # type: ignore[index]
            entries = (await vps.call("directory/List"))["entries"]
            return sorted(e["deviceName"] for e in entries), vps.agent_id

    assert owner["invite"] == f"https://hub.test/enroll#{owner['enrollmentCode']}"  # type: ignore[index]
    names, vps_id = anyio.run(run)
    listed = admin(settings, capsys, "device", "list")
    admin(settings, capsys, "device", "disable", vps_id)
    after = admin(settings, capsys, "device", "list")

    assert names == ["majiid.laptop", "majiid.vps"]
    assert [d["deviceName"] for d in listed] == ["majiid.laptop", "majiid.vps"]  # type: ignore[index]
    assert [d.get("disabled", False) for d in after] == [False, True]  # type: ignore[union-attr]


def test_settings_default_to_a_data_folder(tmp_path: Path) -> None:
    s = Settings.from_env({"A2A_HUB_URL": "https://hub.test/", "A2A_DATA_DIR": str(tmp_path)})

    assert s.hub_url == "https://hub.test"
    assert s.database_url == f"sqlite+aiosqlite:///{tmp_path / 'hub.db'}"
    assert s.signing_key_file == tmp_path / "hub-signing.pem"


def test_settings_need_the_hub_url() -> None:
    with pytest.raises(SystemExit, match="A2A_HUB_URL"):
        Settings.from_env({})


def test_a_sqlite_hub_lets_readers_through_while_a_write_runs(
    settings: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    # Without WAL, every token check (a read) fails with "database is locked" under steady writes.
    import sqlite3

    admin(settings, capsys, "init")
    path = settings.database_url.removeprefix("sqlite+aiosqlite:///")
    with sqlite3.connect(path) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
