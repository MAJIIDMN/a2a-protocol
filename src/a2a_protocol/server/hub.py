"""A complete hub: auth on SQL, the hub's own card, hosted agents and the M4 extensions."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from a2a.server.agent_execution import AgentExecutor
from a2a.server.tasks import DatabaseTaskStore
from a2a.types import (
    AgentCapabilities,
    AgentCard,
    AgentInterface,
    HTTPAuthSecurityScheme,
    SecurityRequirement,
    SecurityScheme,
    StringList,
)
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.applications import Starlette

from a2a_protocol.auth import AgentKey, AuthorizationServer, TokenVerifier
from a2a_protocol.ext.artifacts import ArtifactStore
from a2a_protocol.ext.directory import Directory
from a2a_protocol.ext.inbox import Inbox
from a2a_protocol.ext.presence import Presence
from a2a_protocol.ext.router import Extension
from a2a_protocol.server.app import MAX_BODY_BYTES, MAX_FILE_BYTES, RPC_PATH, TOKEN_PATH, create_hub_app
from a2a_protocol.server.echo import EchoExecutor
from a2a_protocol.server.sql import SqlClientRegistry, SqlReplayCache, SqlRevocationList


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
    extra_keys: list[dict[str, object]] = field(default_factory=list)
    """Previous public signing keys still accepted while tokens they signed live out."""


@dataclass
class Hub:
    app: Starlette
    clients: SqlClientRegistry
    revocations: SqlRevocationList
    directory: Directory
    presence: Presence
    inbox: Inbox
    artifacts: ArtifactStore
    extensions: list[Extension]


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
    directory = Directory(engine, base, config.signing_key)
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
    extensions = [directory.extension(), presence.extension(), inbox.extension(), artifacts.extension()]
    extensions += more_extensions or []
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
    )
    return Hub(app, clients, revocations, directory, presence, inbox, artifacts, extensions)
