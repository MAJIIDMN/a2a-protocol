"""A full hub on SQLite (and PostgreSQL when A2A_TEST_POSTGRES_URL is set) for extension tests."""

import os
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from a2a_protocol.auth import AgentKey, BearerAuth, TokenSource
from a2a_protocol.auth.scopes import STANDARD_SCOPES
from a2a_protocol.server.hub import Hub, HubConfig, create_hub
from a2a_protocol.server.sql import migrate

BASE = "https://hub.test"
EXT = "https://github.com/MAJIIDMN/a2a-protocol/ext"
ALL_EXTENSIONS = ", ".join(
    f"{EXT}/{name}/v1"
    for name in (
        "directory",
        "presence",
        "inbox",
        "artifact-store",
        "approval",
        "context-snapshot",
        "handoff",
        "groups",
        "device",
    )
)
HEADERS = {"A2A-Version": "1.0", "A2A-Extensions": ALL_EXTENSIONS}


@dataclass
class Agent:
    id: str
    auth: BearerAuth
    key: AgentKey


@dataclass
class Env:
    hub: Hub
    http: httpx.AsyncClient
    owners: dict[str, str] = field(default_factory=dict)

    async def agent(
        self,
        agent_id: str,
        groups: set[str] | None = None,
        scopes: set[str] | None = None,
        owner: str = "tester",
    ) -> Agent:
        """A device with ID and label `agent_id`, owned by `owner` (created on first use)."""
        key = AgentKey.generate(kid=agent_id)
        if owner not in self.owners:
            self.owners[owner] = (await self.hub.devices.create_owner(owner))[0]["ownerId"]
        granted = frozenset(scopes if scopes is not None else STANDARD_SCOPES - {"admin"})
        await self.hub.devices.add_device(
            self.owners[owner], agent_id, [key.public_jwk()], device_id=agent_id, scopes=granted
        )
        await self.hub.directory.set_groups(agent_id, groups if groups is not None else {"all"})
        return Agent(
            agent_id, BearerAuth(TokenSource(key=key, token_url=f"{BASE}/oauth/token", http=self.http)), key
        )

    async def call(self, agent: Agent, method: str, params: dict[str, Any] | None = None) -> Any:
        """JSON-RPC call on the hub endpoint; returns result or raises with the error."""
        body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
        response = await self.http.post("/a2a", json=body, headers=HEADERS, auth=agent.auth)
        data = response.json()
        if "error" in data:
            raise RpcError(data["error"])
        return data["result"]

    async def send(self, sender: Agent, to: str, text: str, **message: Any) -> dict[str, Any]:
        msg = {"messageId": os.urandom(8).hex(), "role": "ROLE_USER", "parts": [{"text": text}], **message}
        body = {"jsonrpc": "2.0", "id": 1, "method": "SendMessage", "params": {"message": msg}}
        response = await self.http.post(f"/agents/{to}/a2a", json=body, headers=HEADERS, auth=sender.auth)
        return dict(response.json())


class RpcError(Exception):
    def __init__(self, error: dict[str, Any]) -> None:
        super().__init__(error)
        self.code = error["code"]
        self.error = error


def _urls() -> list[str]:
    urls = ["sqlite"]
    if os.environ.get("A2A_TEST_POSTGRES_URL"):
        urls.append("postgres")
    return urls


@pytest.fixture(params=_urls())
async def env(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[Env]:
    if request.param == "sqlite":
        url = f"sqlite+aiosqlite:///{tmp_path / 'hub.db'}"
    else:
        url = os.environ["A2A_TEST_POSTGRES_URL"]
    engine = create_async_engine(url)
    if request.param == "postgres":
        await migrate(engine, "base", downgrade=True)
        async with engine.begin() as conn:
            await conn.execute(text("DROP TABLE IF EXISTS tasks"))
    await migrate(engine)
    config = HubConfig(
        url=BASE,
        signing_key=AgentKey.generate(kid="hub-1"),
        file_dir=tmp_path / "files",
        file_secret=b"test-secret",
        inbox_heartbeat_seconds=0.2,
        max_file_bytes=6 * 1024 * 1024,
    )
    hub = create_hub(engine, config)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=hub.app), base_url=BASE) as http:
        yield Env(hub, http)
    await hub.inbox.aclose()  # ASGITransport runs no lifespan, so end the hosted executors here
    if request.param == "postgres":
        # The SDK creates its tasks table outside our migrations; drop it so other tests see a clean schema.
        async with engine.begin() as conn:
            await conn.execute(text("DROP TABLE IF EXISTS tasks"))
    await engine.dispose()


AgentMaker = Callable[..., Awaitable[Agent]]
