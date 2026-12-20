"""SQL adapters for the auth storage seams. SQLite and PostgreSQL, through SQLAlchemy async."""

from __future__ import annotations

import time
from collections.abc import Iterable
from typing import Any

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from a2a_protocol.auth.stores import Clock, RegisteredClient

metadata = sa.MetaData()

clients = sa.Table(
    "clients",
    metadata,
    sa.Column("agent_id", sa.String(200), primary_key=True),
    sa.Column("scopes", sa.Text, nullable=False),
    sa.Column("disabled", sa.Boolean, nullable=False, default=False),
)

client_keys = sa.Table(
    "client_keys",
    metadata,
    sa.Column(
        "agent_id", sa.String(200), sa.ForeignKey("clients.agent_id", ondelete="CASCADE"), primary_key=True
    ),
    sa.Column("kid", sa.String(200), primary_key=True),
    sa.Column("jwk", sa.JSON, nullable=False),
)

used_assertions = sa.Table(
    "used_assertions",
    metadata,
    sa.Column("jti", sa.String(400), primary_key=True),
    sa.Column("expires_at", sa.Double, nullable=False, index=True),
)

revoked_tokens = sa.Table(
    "revoked_tokens",
    metadata,
    sa.Column("token_id", sa.String(200), primary_key=True),
    sa.Column("expires_at", sa.Double, nullable=False, index=True),
)

revoked_agents = sa.Table(
    "revoked_agents",
    metadata,
    sa.Column("agent_id", sa.String(200), primary_key=True),
    sa.Column("cutoff", sa.Double, nullable=False),
)


class SqlClientRegistry:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def register(self, agent_id: str, jwks: Iterable[dict[str, Any]], scopes: Iterable[str]) -> None:
        async with self._engine.begin() as conn:
            await conn.execute(client_keys.delete().where(client_keys.c.agent_id == agent_id))
            await conn.execute(clients.delete().where(clients.c.agent_id == agent_id))
            await conn.execute(clients.insert().values(agent_id=agent_id, scopes=" ".join(sorted(scopes))))
            rows = [{"agent_id": agent_id, "kid": jwk["kid"], "jwk": jwk} for jwk in jwks]
            if rows:
                await conn.execute(client_keys.insert(), rows)

    async def disable(self, agent_id: str) -> None:
        async with self._engine.begin() as conn:
            await conn.execute(clients.update().where(clients.c.agent_id == agent_id).values(disabled=True))

    async def revoke_key(self, agent_id: str, kid: str) -> None:
        async with self._engine.begin() as conn:
            await conn.execute(
                client_keys.delete().where(client_keys.c.agent_id == agent_id, client_keys.c.kid == kid)
            )

    async def get(self, agent_id: str) -> RegisteredClient | None:
        async with self._engine.connect() as conn:
            row = (await conn.execute(clients.select().where(clients.c.agent_id == agent_id))).first()
            if row is None:
                return None
            keys = await conn.execute(
                sa.select(client_keys.c.jwk)
                .where(client_keys.c.agent_id == agent_id)
                .order_by(client_keys.c.kid)
            )
            return RegisteredClient(
                agent_id=agent_id,
                jwks=tuple(keys.scalars()),
                scopes=frozenset(row.scopes.split()),
                disabled=row.disabled,
            )


class SqlReplayCache:
    def __init__(self, engine: AsyncEngine, clock: Clock = time.time) -> None:
        self._engine = engine
        self._clock = clock

    async def add(self, jti: str, expires_at: float) -> bool:
        try:
            async with self._engine.begin() as conn:
                await conn.execute(
                    used_assertions.delete().where(used_assertions.c.expires_at <= self._clock())
                )
                await conn.execute(used_assertions.insert().values(jti=jti, expires_at=expires_at))
        except IntegrityError:
            return False
        return True


class SqlRevocationList:
    def __init__(self, engine: AsyncEngine, clock: Clock = time.time) -> None:
        self._engine = engine
        self._clock = clock

    async def revoke_token(self, token_id: str, expires_at: float) -> None:
        async with self._engine.begin() as conn:
            await conn.execute(revoked_tokens.delete().where(revoked_tokens.c.token_id == token_id))
            await conn.execute(revoked_tokens.insert().values(token_id=token_id, expires_at=expires_at))

    async def revoke_agent(self, agent_id: str) -> None:
        """Reject every token the agent got up to now, for example after its key was revoked."""
        async with self._engine.begin() as conn:
            await conn.execute(revoked_agents.delete().where(revoked_agents.c.agent_id == agent_id))
            await conn.execute(revoked_agents.insert().values(agent_id=agent_id, cutoff=self._clock()))

    async def is_revoked(self, token_id: str, agent_id: str, issued_at: float) -> bool:
        token = sa.select(revoked_tokens.c.token_id).where(revoked_tokens.c.token_id == token_id)
        agent = sa.select(revoked_agents.c.agent_id).where(
            revoked_agents.c.agent_id == agent_id, revoked_agents.c.cutoff >= issued_at
        )
        async with self._engine.connect() as conn:
            row = (await conn.execute(sa.select(sa.or_(sa.exists(token), sa.exists(agent))))).scalar()
        return bool(row)


def _alembic_config(connection: sa.Connection) -> Config:
    config = Config()
    config.set_main_option("script_location", "a2a_protocol.server:migrations")
    config.attributes["connection"] = connection
    return config


async def migrate(engine: AsyncEngine, revision: str = "head", *, downgrade: bool = False) -> None:
    """Bring the hub tables to `revision`; with downgrade=True, roll back to it."""
    step = command.downgrade if downgrade else command.upgrade
    async with engine.begin() as conn:
        await conn.run_sync(lambda connection: step(_alembic_config(connection), revision))
