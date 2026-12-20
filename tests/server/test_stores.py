"""One contract for every storage adapter: in-memory, SQLite, and PostgreSQL when
A2A_TEST_POSTGRES_URL is set."""

import os
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import create_async_engine

from a2a_protocol.auth import InMemoryClientRegistry, InMemoryReplayCache, InMemoryRevocationList
from a2a_protocol.server.sql import SqlClientRegistry, SqlReplayCache, SqlRevocationList, metadata

pytestmark = pytest.mark.anyio

NOW = 1_800_000_000.0
KEY_A = {"kty": "OKP", "crv": "Ed25519", "x": "a" * 43, "kid": "a"}
KEY_B = {"kty": "OKP", "crv": "Ed25519", "x": "b" * 43, "kid": "b"}


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> float:
        return self.now


@dataclass
class Stores:
    clients: Any
    replay: Any
    revocations: Any
    clock: Clock


POSTGRES_URL = os.environ.get("A2A_TEST_POSTGRES_URL")


@pytest.fixture(
    params=[
        "memory",
        "sqlite",
        pytest.param(
            "postgres", marks=pytest.mark.skipif(not POSTGRES_URL, reason="A2A_TEST_POSTGRES_URL not set")
        ),
    ]
)
async def stores(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[Stores]:
    clock = Clock()
    if request.param == "memory":
        yield Stores(
            InMemoryClientRegistry(), InMemoryReplayCache(clock), InMemoryRevocationList(clock), clock
        )
        return
    url = f"sqlite+aiosqlite:///{tmp_path / 'hub.db'}" if request.param == "sqlite" else str(POSTGRES_URL)
    engine = create_async_engine(url)
    async with engine.begin() as conn:
        await conn.run_sync(metadata.drop_all)
        await conn.run_sync(metadata.create_all)
    yield Stores(
        SqlClientRegistry(engine), SqlReplayCache(engine, clock), SqlRevocationList(engine, clock), clock
    )
    async with engine.begin() as conn:  # leave no unversioned tables for the migration tests that follow
        await conn.run_sync(metadata.drop_all)
    await engine.dispose()


async def test_unknown_client_is_none(stores: Stores) -> None:
    assert await stores.clients.get("nobody") is None


async def test_registered_client_keeps_keys_and_scopes(stores: Stores) -> None:
    await stores.clients.register("vps.a", [KEY_A, KEY_B], {"tasks:send", "tasks:read"})

    client = await stores.clients.get("vps.a")

    assert client.agent_id == "vps.a"
    assert sorted(k["kid"] for k in client.jwks) == ["a", "b"]
    assert client.jwks[0]["x"] in (KEY_A["x"], KEY_B["x"])
    assert client.scopes == frozenset({"tasks:send", "tasks:read"})
    assert not client.disabled


async def test_registering_again_replaces_keys_and_scopes(stores: Stores) -> None:
    await stores.clients.register("vps.a", [KEY_A], {"tasks:send"})
    await stores.clients.register("vps.a", [KEY_B], {"tasks:read"})

    client = await stores.clients.get("vps.a")

    assert [k["kid"] for k in client.jwks] == ["b"]
    assert client.scopes == frozenset({"tasks:read"})


async def test_disabled_client_stays_disabled(stores: Stores) -> None:
    await stores.clients.register("vps.a", [KEY_A], {"tasks:send"})
    await stores.clients.disable("vps.a")

    assert (await stores.clients.get("vps.a")).disabled


async def test_revoking_a_key_keeps_the_others(stores: Stores) -> None:
    await stores.clients.register("vps.a", [KEY_A, KEY_B], {"tasks:send"})
    await stores.clients.revoke_key("vps.a", "a")

    assert [k["kid"] for k in (await stores.clients.get("vps.a")).jwks] == ["b"]


async def test_assertion_id_is_accepted_once_until_it_expires(stores: Stores) -> None:
    assert await stores.replay.add("vps.a:1", NOW + 60)
    assert not await stores.replay.add("vps.a:1", NOW + 60)
    assert await stores.replay.add("vps.a:2", NOW + 60)

    stores.clock.now = NOW + 61

    assert await stores.replay.add("vps.a:1", NOW + 120)


async def test_revoked_token_is_revoked_and_others_are_not(stores: Stores) -> None:
    await stores.revocations.revoke_token("t1", NOW + 900)

    assert await stores.revocations.is_revoked("t1", "vps.a", NOW)
    assert not await stores.revocations.is_revoked("t2", "vps.a", NOW)


async def test_revoking_an_agent_rejects_only_its_older_tokens(stores: Stores) -> None:
    await stores.revocations.revoke_agent("vps.a")

    assert await stores.revocations.is_revoked("t1", "vps.a", NOW)
    assert not await stores.revocations.is_revoked("t2", "vps.a", NOW + 1)
    assert not await stores.revocations.is_revoked("t3", "vps.b", NOW)
