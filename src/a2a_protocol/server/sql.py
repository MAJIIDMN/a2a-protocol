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

agents = sa.Table(
    "agents",
    metadata,
    sa.Column("agent_id", sa.String(200), primary_key=True),
    sa.Column("card", sa.JSON, nullable=True),
    sa.Column("updated_at", sa.Double, nullable=False),
)

owners = sa.Table(
    "owners",
    metadata,
    sa.Column("owner_id", sa.String(16), primary_key=True),
    sa.Column("handle", sa.String(32), nullable=False, unique=True),
    sa.Column("disabled", sa.Boolean, nullable=False, default=False),
    sa.Column("created_at", sa.Double, nullable=False),
    # While away, agents with a permission hook send their prompts to the owner's phone.
    sa.Column("away", sa.Boolean, nullable=False, default=False, server_default=sa.false()),
)

devices = sa.Table(
    "devices",
    metadata,
    sa.Column(
        "device_id", sa.String(200), sa.ForeignKey("clients.agent_id", ondelete="CASCADE"), primary_key=True
    ),
    sa.Column("owner_id", sa.String(16), sa.ForeignKey("owners.owner_id"), nullable=False),
    sa.Column("label", sa.String(63), nullable=False),
    sa.Column("enrolled_at", sa.Double, nullable=False),
    sa.Column("enrolled_by", sa.String(200), nullable=False),
    sa.UniqueConstraint("owner_id", "label", name="uq_devices_owner_label"),
)

enrollment_codes = sa.Table(
    "enrollment_codes",
    metadata,
    sa.Column("code_hash", sa.String(64), primary_key=True),
    sa.Column("owner_id", sa.String(16), sa.ForeignKey("owners.owner_id"), nullable=False),
    sa.Column("issued_by", sa.String(200), nullable=False),
    sa.Column("expires_at", sa.Double, nullable=False),
    sa.Column("used_at", sa.Double, nullable=True),
    # Set for a code a device issued: it enrolls only once this approval is approved.
    sa.Column("approval_id", sa.String(200), nullable=True),
)

inbox_items = sa.Table(
    "inbox_items",
    metadata,
    sa.Column("seq", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("item_id", sa.String(64), nullable=False, unique=True),
    sa.Column("agent_id", sa.String(200), nullable=False),
    sa.Column("kind", sa.String(16), nullable=False),
    sa.Column("task_id", sa.String(200), nullable=False, index=True),
    sa.Column("context_id", sa.String(200), nullable=False),
    sa.Column("sender", sa.String(200), nullable=False),
    sa.Column("payload", sa.JSON, nullable=False),
    sa.Column("created_at", sa.Double, nullable=False),
    sa.Column("attempts", sa.Integer, nullable=False, default=0),
    sa.Column("state", sa.String(16), nullable=False, default="pending"),
    sa.Column("claimed_by", sa.String(200), nullable=True),
    sa.Column("claimed_at", sa.Double, nullable=True),
    sa.Index("ix_inbox_items_agent_state", "agent_id", "state"),
)

presence = sa.Table(
    "presence",
    metadata,
    sa.Column("agent_id", sa.String(200), primary_key=True),
    sa.Column("status", sa.String(16), nullable=False),
    sa.Column("note", sa.String(200), nullable=True),
    sa.Column("auto_run", sa.Boolean, nullable=False, default=False),
    sa.Column("active_tasks", sa.Integer, nullable=False, default=0),
    sa.Column("last_seen", sa.Double, nullable=False),
    sa.Column("since", sa.Double, nullable=False),
)

files = sa.Table(
    "files",
    metadata,
    sa.Column("file_id", sa.String(64), primary_key=True),
    sa.Column("context_id", sa.String(200), nullable=False, index=True),
    sa.Column("name", sa.String(400), nullable=False),
    sa.Column("media_type", sa.String(200), nullable=False),
    sa.Column("size_bytes", sa.BigInteger, nullable=False),
    sa.Column("sha256", sa.String(64), nullable=False),
    sa.Column("created_by", sa.String(200), nullable=False),
    sa.Column("created_at", sa.Double, nullable=False),
    sa.Column("completed_at", sa.Double, nullable=True),
)

sessions = sa.Table(
    "sessions",
    metadata,
    sa.Column("session_id", sa.String(16), primary_key=True),
    sa.Column("owner_id", sa.String(16), sa.ForeignKey("owners.owner_id"), nullable=False),
    sa.Column("slug", sa.String(63), nullable=False),
    sa.Column("owner_device", sa.String(200), nullable=True),
    sa.Column("lead_device", sa.String(200), nullable=True),
    sa.Column("created_at", sa.Double, nullable=False),
    sa.Column("code_hash", sa.String(64), nullable=True, unique=True),
    sa.Column("code_created_at", sa.Double, nullable=True),
    sa.Column("code_expires_at", sa.Double, nullable=True),
    sa.Column("archived_at", sa.Double, nullable=True),
    sa.UniqueConstraint("owner_id", "slug", name="uq_sessions_owner_slug"),
)

budgets = sa.Table(
    "budgets",
    metadata,
    sa.Column("session_id", sa.String(16), sa.ForeignKey("sessions.session_id"), primary_key=True),
    sa.Column("agent_id", sa.String(200), primary_key=True),
    sa.Column("units_per_day", sa.Integer, nullable=False),
    sa.Column("set_by", sa.String(200), nullable=False),
    sa.Column("set_at", sa.Double, nullable=False),
)

budget_usage = sa.Table(
    "budget_usage",
    metadata,
    sa.Column("session_id", sa.String(16), sa.ForeignKey("sessions.session_id"), primary_key=True),
    sa.Column("agent_id", sa.String(200), primary_key=True),
    sa.Column("day", sa.String(10), primary_key=True),
    sa.Column("units", sa.Integer, nullable=False),
)

schedules = sa.Table(
    "schedules",
    metadata,
    sa.Column("schedule_id", sa.String(36), primary_key=True),
    sa.Column("session_id", sa.String(16), sa.ForeignKey("sessions.session_id"), nullable=False, index=True),
    sa.Column("created_by", sa.String(200), nullable=False),
    sa.Column("to_agent", sa.String(200), nullable=False),
    sa.Column("text", sa.Text, nullable=False),
    sa.Column("interval_seconds", sa.Integer, nullable=True),
    sa.Column("next_run_at", sa.Double, nullable=True, index=True),
    sa.Column("last_run_at", sa.Double, nullable=True),
    sa.Column("last_task_id", sa.String(64), nullable=True),
    sa.Column("runs", sa.Integer, nullable=False),
    sa.Column("state", sa.String(16), nullable=False),
    sa.Column("stopped_reason", sa.String(200), nullable=True),
    sa.Column("created_at", sa.Double, nullable=False),
)

push_subscriptions = sa.Table(
    "push_subscriptions",
    metadata,
    sa.Column("endpoint", sa.String(1024), primary_key=True),
    sa.Column("agent_id", sa.String(200), nullable=False, index=True),
    sa.Column("p256dh", sa.String(128), nullable=False),
    sa.Column("auth", sa.String(64), nullable=False),
    sa.Column("created_at", sa.Double, nullable=False),
)

# A session is the A2A context, so members are keyed by context_id as the extensions call it.
session_members = sa.Table(
    "session_members",
    metadata,
    sa.Column("context_id", sa.String(16), sa.ForeignKey("sessions.session_id"), primary_key=True),
    sa.Column("agent_id", sa.String(200), primary_key=True, index=True),
    sa.Column("role", sa.String(16), nullable=False),
    sa.Column("joined_at", sa.Double, nullable=False),
)

session_revocations = sa.Table(
    "session_revocations",
    metadata,
    sa.Column("context_id", sa.String(16), sa.ForeignKey("sessions.session_id"), primary_key=True),
    sa.Column("agent_id", sa.String(200), primary_key=True),
    sa.Column("revoked_at", sa.Double, nullable=False),
    sa.Column("revoked_by", sa.String(200), nullable=False),
)

approvals = sa.Table(
    "approvals",
    metadata,
    sa.Column("request_id", sa.String(200), primary_key=True),
    sa.Column("task_id", sa.String(200), nullable=False),
    sa.Column("context_id", sa.String(200), nullable=False, index=True),
    sa.Column("agent_id", sa.String(200), nullable=False),
    sa.Column("sender", sa.String(200), nullable=False),
    sa.Column("request", sa.JSON, nullable=False),
    sa.Column("state", sa.String(16), nullable=False, index=True),
    sa.Column("decision", sa.JSON, nullable=True),
    sa.Column("created_at", sa.Double, nullable=False),
    sa.Column("expires_at", sa.Double, nullable=False),
)

grants = sa.Table(
    "grants",
    metadata,
    sa.Column("grant_id", sa.String(16), primary_key=True),
    sa.Column("session_id", sa.String(16), sa.ForeignKey("sessions.session_id"), nullable=False),
    sa.Column("agent_id", sa.String(200), nullable=False, index=True),
    sa.Column("action", sa.String(200), nullable=False),
    sa.Column("owner_id", sa.String(16), nullable=False, index=True),
    sa.Column("granted_by", sa.String(200), nullable=False),
    sa.Column("granted_at", sa.Double, nullable=False),
    sa.Column("expires_at", sa.Double, nullable=True),
    sa.Column("uses", sa.Integer, nullable=False, default=0),
    sa.Column("last_used_at", sa.Double, nullable=True),
    sa.Column("revoked_by", sa.String(200), nullable=True),
    sa.Column("revoked_at", sa.Double, nullable=True),
)

audit_log = sa.Table(
    "audit_log",
    metadata,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("ts", sa.Double, nullable=False, index=True),
    sa.Column("actor", sa.String(200), nullable=False),
    sa.Column("token_id", sa.String(200), nullable=False),
    sa.Column("action", sa.String(100), nullable=False),
    sa.Column("target", sa.String(400), nullable=False),
    sa.Column("details", sa.JSON, nullable=False),
)

snapshots = sa.Table(
    "snapshots",
    metadata,
    sa.Column("context_id", sa.String(200), primary_key=True),
    sa.Column("version", sa.Integer, primary_key=True),
    sa.Column("author", sa.String(200), nullable=False),
    sa.Column("created_at", sa.Double, nullable=False),
    sa.Column("reason", sa.String(32), nullable=False),
    sa.Column("title", sa.String(200), nullable=True, index=True),
    sa.Column("markdown", sa.Text, nullable=False),
)

handoff_offers = sa.Table(
    "handoff_offers",
    metadata,
    sa.Column("offer_id", sa.String(64), primary_key=True),
    sa.Column("context_id", sa.String(200), nullable=False, index=True),
    sa.Column("from_agent", sa.String(200), nullable=False),
    sa.Column("to_agent", sa.String(200), nullable=False),
    sa.Column("summary", sa.Text, nullable=False),
    sa.Column("snapshot_version", sa.Integer, nullable=False),
    sa.Column("note", sa.Text, nullable=True),
    sa.Column("state", sa.String(16), nullable=False),
    sa.Column("expires_at", sa.Double, nullable=False),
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
            owner = (
                await conn.execute(sa.select(devices.c.owner_id).where(devices.c.device_id == agent_id))
            ).scalar()
            return RegisteredClient(
                agent_id=agent_id,
                jwks=tuple(keys.scalars()),
                scopes=frozenset(row.scopes.split()),
                disabled=row.disabled,
                owner=owner,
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
    if engine.dialect.name == "sqlite":
        # Stored in the file: readers no longer wait for a writer (token checks failed under load).
        async with engine.connect() as conn:
            await conn.exec_driver_sql("PRAGMA journal_mode=WAL")
    async with engine.begin() as conn:
        await conn.run_sync(lambda connection: step(_alembic_config(connection), revision))


def live_sessions() -> sa.Select[Any]:
    """IDs of sessions that are not archived."""
    return sa.select(sessions.c.session_id).where(sessions.c.archived_at.is_(None))


def not_archived(context_id: sa.ColumnElement[str]) -> sa.ColumnElement[bool]:
    """True for rows whose session is not archived; rows without a session row count as live."""
    return context_id.not_in(sa.select(sessions.c.session_id).where(sessions.c.archived_at.is_not(None)))


def live_member(context_id: str, agent_id: str) -> sa.Select[Any]:
    """The membership row, if the device is in the session and the session is not archived."""
    return (
        sa.select(session_members.c.agent_id)
        .join(sessions, sessions.c.session_id == session_members.c.context_id)
        .where(
            session_members.c.context_id == context_id,
            session_members.c.agent_id == agent_id,
            sessions.c.archived_at.is_(None),
        )
    )


async def is_participant(engine: AsyncEngine, context_id: str, agent_id: str) -> bool:
    """True when the device is a member of the session and the session is not archived."""
    query = live_member(context_id, agent_id)
    async with engine.connect() as conn:
        return (await conn.execute(query)).first() is not None


async def owner_of(engine: AsyncEngine, device_id: str) -> str | None:
    """The owner of a device; None for clients that are not devices."""
    query = sa.select(devices.c.owner_id).where(devices.c.device_id == device_id)
    async with engine.connect() as conn:
        owner = (await conn.execute(query)).scalar()
    return str(owner) if owner is not None else None


async def lead_of(engine: AsyncEngine, context_id: str) -> str | None:
    query = sa.select(sessions.c.lead_device).where(sessions.c.session_id == context_id)
    async with engine.connect() as conn:
        lead = (await conn.execute(query)).scalar()
    return str(lead) if lead is not None else None


async def audit(
    engine: AsyncEngine, actor: str, token_id: str, action: str, target: str, details: dict[str, Any]
) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            audit_log.insert().values(
                ts=time.time(), actor=actor, token_id=token_id, action=action, target=target, details=details
            )
        )
