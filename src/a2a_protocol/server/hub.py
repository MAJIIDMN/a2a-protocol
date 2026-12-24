"""A complete hub: auth on SQL, the hub's own card, hosted devices and every extension."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import anyio
from a2a.server.agent_execution import AgentExecutor
from a2a.server.tasks import DatabaseTaskStore
from a2a.types import (
    AgentCapabilities,
    AgentCard,
    AgentInterface,
    AgentSkill,
    HTTPAuthSecurityScheme,
    SecurityRequirement,
    SecurityScheme,
    StringList,
)
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.applications import Starlette

from a2a_protocol.auth import AgentKey, AuthorizationServer, TokenVerifier
from a2a_protocol.ext.approval import Approvals
from a2a_protocol.ext.artifacts import ArtifactStore
from a2a_protocol.ext.budget import Budgets
from a2a_protocol.ext.device import Devices
from a2a_protocol.ext.directory import Directory
from a2a_protocol.ext.handoff import Handoffs
from a2a_protocol.ext.inbox import Inbox
from a2a_protocol.ext.presence import Presence
from a2a_protocol.ext.push import Push
from a2a_protocol.ext.router import Extension
from a2a_protocol.ext.schedule import Schedules
from a2a_protocol.ext.session import Sessions
from a2a_protocol.ext.snapshots import Snapshots
from a2a_protocol.server.app import MAX_BODY_BYTES, MAX_FILE_BYTES, RPC_PATH, TOKEN_PATH, create_hub_app
from a2a_protocol.server.echo import EchoExecutor
from a2a_protocol.server.sql import SqlClientRegistry, SqlReplayCache, SqlRevocationList

logger = logging.getLogger(__name__)


@dataclass
class HubConfig:
    url: str
    signing_key: AgentKey
    file_dir: Path
    file_secret: bytes
    name: str = "a2a hub"
    max_body_bytes: int = MAX_BODY_BYTES
    max_file_bytes: int = MAX_FILE_BYTES
    inbox_heartbeat_seconds: float = 30
    presence_heartbeat_seconds: float = 60
    max_delivery_attempts: int = 20
    retention_days: int = 90
    sweep_seconds: float = 30
    token_ttl: int = 900
    rate_per_minute: int = 0
    """Requests per minute per agent (or per client address before a token); 0 turns it off."""
    rate_burst: int = 60
    vapid_key: AgentKey | None = None
    """ES256 key that signs Web Push requests (VAPID); None turns push notifications off."""
    extra_keys: list[dict[str, object]] = field(default_factory=list)
    """Previous public signing keys still accepted while tokens they signed live out."""


@dataclass
class Hub:
    app: Starlette
    clients: SqlClientRegistry
    revocations: SqlRevocationList
    devices: Devices
    directory: Directory
    presence: Presence
    inbox: Inbox
    artifacts: ArtifactStore
    approvals: Approvals
    snapshots: Snapshots
    handoffs: Handoffs
    sessions: Sessions
    budgets: Budgets
    schedules: Schedules
    push: Push
    extensions: list[Extension]

    async def sweep(self) -> dict[str, int]:
        """Expire approvals and handoff offers, purge items and files past retention, fire schedules."""
        return {
            "approvals": await self.approvals.sweep(),
            "handoffs": await self.handoffs.sweep(),
            "inbox": await self.inbox.purge(),
            "files": await self.artifacts.purge(),
            "schedules": await self.schedules.fire_due(),
        }


def hub_card(config: HubConfig) -> AgentCard:
    base = config.url.rstrip("/")
    return AgentCard(
        name=config.name,
        description="Hub that hosts agents without a public URL and relays A2A tasks between them",
        version="0.1.0",
        supported_interfaces=[
            AgentInterface(url=f"{base}{RPC_PATH}", protocol_binding="JSONRPC", protocol_version="1.0")
        ],
        capabilities=AgentCapabilities(streaming=True, push_notifications=False),
        default_input_modes=["text/plain"],
        default_output_modes=["text/plain"],
        skills=[
            AgentSkill(
                id="relay",
                name="Relay",
                description="Hosts agents without a public URL and relays tasks to them",
                tags=["relay", "directory"],
            )
        ],
        security_schemes={
            "bearer": SecurityScheme(
                http_auth_security_scheme=HTTPAuthSecurityScheme(scheme="Bearer", bearer_format="JWT")
            )
        },
        security_requirements=[SecurityRequirement(schemes={"bearer": StringList(list=[])})],
    )


def create_hub(
    engine: AsyncEngine,
    config: HubConfig,
    *,
    executor: AgentExecutor | None = None,
    more_extensions: list[Extension] | None = None,
) -> Hub:
    """Tables must already exist: run `migrate(engine)` first."""
    base = config.url.rstrip("/")
    clients = SqlClientRegistry(engine)
    revocations = SqlRevocationList(engine)
    task_store = DatabaseTaskStore(engine)
    devices = Devices(engine, base, revocations)
    sessions = Sessions(engine)
    devices.sessions = sessions
    directory = Directory(engine, base, config.signing_key)
    directory.sessions = sessions
    presence = Presence(engine, directory, heartbeat_seconds=config.presence_heartbeat_seconds)
    inbox = Inbox(
        engine,
        directory,
        task_store,
        presence,
        heartbeat_seconds=config.inbox_heartbeat_seconds,
        max_delivery_attempts=config.max_delivery_attempts,
        retention_days=config.retention_days,
    )
    artifacts = ArtifactStore(
        engine,
        base,
        config.file_dir,
        config.file_secret,
        max_file_bytes=config.max_file_bytes,
        retention_days=config.retention_days,
    )
    approvals = Approvals(engine, inbox, directory, sessions)
    devices.approvals = approvals
    snapshots = Snapshots(engine, inbox)
    handoffs = Handoffs(engine, directory, inbox, snapshots, sessions)
    budgets = Budgets(engine, directory, sessions)
    schedules = Schedules(engine, directory, sessions, inbox)
    push = Push(engine, base, config.vapid_key)
    approvals.request_observers.append(push.approval_requested)
    inbox.status_observers.append(push.task_status)

    async def session_event(
        device: str, sender: str, session_id: str, kind: str, data: dict[str, Any]
    ) -> None:
        await inbox.enqueue(device, "event", "", session_id, sender, {"event": {"type": kind, "data": data}})

    sessions.events = session_event
    parts = (
        devices,
        sessions,
        directory,
        presence,
        inbox,
        artifacts,
        approvals,
        snapshots,
        handoffs,
        budgets,
        schedules,
        push,
    )
    extensions = [part.extension() for part in parts] + (more_extensions or [])
    hub: Hub | None = None

    @asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[None]:
        async def sweeper() -> None:
            while True:
                await anyio.sleep(config.sweep_seconds)
                try:
                    assert hub is not None
                    await hub.sweep()
                except Exception:
                    logger.exception("sweep failed")

        async with anyio.create_task_group() as tg:
            tg.start_soon(sweeper)
            yield
            tg.cancel_scope.cancel()
        # Outside the cancelled task group, so this await is not cancelled at once.
        assert hub is not None
        await hub.inbox.aclose()

    app = create_hub_app(
        card=hub_card(config),
        signing_key=config.signing_key,
        auth_server=AuthorizationServer(
            issuer=base,
            token_endpoint=f"{base}{TOKEN_PATH}",
            audience=base,
            signing_key=config.signing_key,
            clients=clients,
            replay_cache=SqlReplayCache(engine),
            token_ttl=config.token_ttl,
        ),
        verifier=TokenVerifier(
            issuer=base,
            audience=base,
            keys=[config.signing_key.public_jwk(), *config.extra_keys],
            revocations=revocations,
        ),
        executor=executor or EchoExecutor(),
        task_store=task_store,
        extensions=extensions,
        max_body_bytes=config.max_body_bytes,
        max_file_bytes=config.max_file_bytes,
        lifespan=lifespan,
        jwks=config.extra_keys,
        rate_per_minute=config.rate_per_minute,
        rate_burst=config.rate_burst,
    )
    hub = Hub(
        app,
        clients,
        revocations,
        devices,
        directory,
        presence,
        inbox,
        artifacts,
        approvals,
        snapshots,
        handoffs,
        sessions,
        budgets,
        schedules,
        push,
        extensions,
    )
    return hub
