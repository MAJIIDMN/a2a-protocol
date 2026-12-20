import os
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from a2a_protocol.server.sql import metadata, migrate

pytestmark = pytest.mark.anyio

POSTGRES_URL = os.environ.get("A2A_TEST_POSTGRES_URL")


@pytest.fixture(
    params=[
        "sqlite",
        pytest.param(
            "postgres", marks=pytest.mark.skipif(not POSTGRES_URL, reason="A2A_TEST_POSTGRES_URL not set")
        ),
    ]
)
async def empty_engine(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    url = f"sqlite+aiosqlite:///{tmp_path / 'hub.db'}" if request.param == "sqlite" else str(POSTGRES_URL)
    engine = create_async_engine(url)
    async with engine.begin() as conn:
        await conn.run_sync(metadata.drop_all)
        await conn.execute(sa.text("DROP TABLE IF EXISTS alembic_version"))
    yield engine
    await engine.dispose()


def _table_names(conn: sa.Connection) -> set[str]:
    return set(sa.inspect(conn).get_table_names())


async def test_upgrade_builds_exactly_the_schema_the_adapters_use(empty_engine: AsyncEngine) -> None:
    await migrate(empty_engine, "head")

    async with empty_engine.connect() as conn:
        diff = await conn.run_sync(lambda c: compare_metadata(MigrationContext.configure(c), metadata))
    assert diff == []


async def test_downgrade_to_base_removes_every_table(empty_engine: AsyncEngine) -> None:
    await migrate(empty_engine, "head")
    await migrate(empty_engine, "base", downgrade=True)

    async with empty_engine.connect() as conn:
        assert await conn.run_sync(_table_names) <= {"alembic_version"}
