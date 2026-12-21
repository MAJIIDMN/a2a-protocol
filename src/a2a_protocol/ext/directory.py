"""directory extension: which agents a caller may reach, their signed cards, groups and aliases."""

from __future__ import annotations

import base64
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from a2a.types import AgentCapabilities, AgentCard, AgentExtension, AgentInterface, AgentSkill
from google.protobuf import struct_pb2
from google.protobuf.json_format import MessageToDict, ParseDict
from sqlalchemy.ext.asyncio import AsyncEngine

from a2a_protocol.auth.cards import sign_card
from a2a_protocol.auth.keys import AgentKey
from a2a_protocol.auth.scopes import ADMIN, DIRECTORY_READ
from a2a_protocol.ext.router import Caller, Extension, ExtError, Method
from a2a_protocol.server.sql import agents, aliases, clients, group_members

URI = "https://github.com/MAJIIDMN/a2a-protocol/ext/directory/v1"
INBOX_URI = "https://github.com/MAJIIDMN/a2a-protocol/ext/inbox/v1"
MAX_PAGE = 100


def not_found() -> ExtError:
    # One error for missing and invisible agents, so ids cannot be probed.
    return ExtError(4120, 404, "agent not found")


PresenceLookup = Callable[[list[str]], Awaitable[dict[str, str]]]


def rfc3339(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).isoformat().replace("+00:00", "Z")


def page_bounds(params: dict[str, Any]) -> tuple[int, int]:
    """Page size and offset from `pageSize` and an opaque `pageToken`."""
    try:
        size = int(params.get("pageSize", MAX_PAGE))
        token = params.get("pageToken")
        offset = int(base64.urlsafe_b64decode(token.encode()).decode()) if token else 0
    except (ValueError, TypeError, UnicodeDecodeError) as e:
        raise ExtError(4121, 400, "bad page token or page size") from e
    if not 1 <= size <= MAX_PAGE or offset < 0:
        raise ExtError(4121, 400, "bad page token or page size")
    return size, offset


def next_token(offset: int, size: int, returned: int) -> str | None:
    if returned < size:
        return None
    return base64.urlsafe_b64encode(str(offset + size).encode()).decode()


class Directory:
    def __init__(self, engine: AsyncEngine, hub_url: str, signing_key: AgentKey) -> None:
        self._engine = self.engine = engine
        self.hub_url = hub_url.rstrip("/")
        self._key = signing_key
        self.presence: PresenceLookup | None = None

    async def resolve(self, name: str) -> str | None:
        """Agent id for an id or alias, or None when no such registered agent exists."""
        async with self._engine.connect() as conn:
            target = (
                await conn.execute(sa.select(aliases.c.agent_id).where(aliases.c.alias == name))
            ).scalar()
            agent_id = target or name
            exists = (
                await conn.execute(sa.select(clients.c.agent_id).where(clients.c.agent_id == agent_id))
            ).scalar()
        return agent_id if exists else None

    async def groups_of(self, agent_id: str) -> set[str]:
        async with self._engine.connect() as conn:
            rows = await conn.execute(
                sa.select(group_members.c.group_name).where(group_members.c.agent_id == agent_id)
            )
            return set(rows.scalars())

    async def visible_ids(self, caller: Caller) -> list[str]:
        """Agents the caller may see: enabled agents sharing a group with it; admins see all."""
        query = sa.select(clients.c.agent_id).order_by(clients.c.agent_id)
        if not caller.has(ADMIN):
            mine = sa.select(group_members.c.group_name).where(group_members.c.agent_id == caller.agent_id)
            peers = sa.select(group_members.c.agent_id).where(group_members.c.group_name.in_(mine))
            query = query.where(clients.c.disabled.is_(False), clients.c.agent_id.in_(peers))
        async with self._engine.connect() as conn:
            return list((await conn.execute(query)).scalars())

    async def can_see(self, caller: Caller, agent_id: str) -> bool:
        return agent_id == caller.agent_id or agent_id in await self.visible_ids(caller)

    async def resolve_visible(self, caller: Caller, name: str) -> str:
        agent_id = await self.resolve(name)
        if agent_id is None or not await self.can_see(caller, agent_id):
            raise not_found()
        return agent_id

    async def card(self, agent_id: str) -> AgentCard | None:
        """The hub-signed card of a registered agent, hosted on this hub."""
        async with self._engine.connect() as conn:
            row = (await conn.execute(agents.select().where(agents.c.agent_id == agent_id))).first()
            registered = (
                await conn.execute(sa.select(clients.c.disabled).where(clients.c.agent_id == agent_id))
            ).first()
        if registered is None or registered.disabled:
            return None
        card = AgentCard()
        if row is not None and row.card:
            ParseDict(row.card, card, ignore_unknown_fields=True)
        if not card.name:
            card.name = agent_id
            card.description = f"Agent {agent_id}, hosted by {self.hub_url}"
            card.version = "0.0.0"
            card.default_input_modes.append("text/plain")
            card.default_output_modes.append("text/plain")
        if not card.skills:
            card.skills.append(
                AgentSkill(id="chat", name="Chat", description="Takes tasks as text", tags=["chat"])
            )
        card.capabilities.CopyFrom(
            AgentCapabilities(streaming=True, extensions=list(card.capabilities.extensions))
        )
        del card.supported_interfaces[:]
        card.supported_interfaces.append(
            AgentInterface(
                url=f"{self.hub_url}/agents/{agent_id}/a2a",
                protocol_binding="JSONRPC",
                protocol_version="1.0",
            )
        )
        if not any(ext.uri == INBOX_URI for ext in card.capabilities.extensions):
            params = struct_pb2.Struct()
            params.update({"hostedBy": f"{self.hub_url}/.well-known/agent-card.json"})
            card.capabilities.extensions.append(AgentExtension(uri=INBOX_URI, params=params))
        return sign_card(card, self._key)

    async def entry(self, agent_id: str) -> dict[str, Any]:
        async with self._engine.connect() as conn:
            client = (await conn.execute(clients.select().where(clients.c.agent_id == agent_id))).one()
            row = (await conn.execute(agents.select().where(agents.c.agent_id == agent_id))).first()
            alias_rows = await conn.execute(sa.select(aliases.c.alias).where(aliases.c.agent_id == agent_id))
            alias_list = sorted(alias_rows.scalars())
        card = await self.card(agent_id)
        presence = (await self.presence([agent_id])).get(agent_id, "unknown") if self.presence else "unknown"
        entry: dict[str, Any] = {
            "agentId": agent_id,
            "card": MessageToDict(card) if card is not None else None,
            "cardUrl": f"{self.hub_url}/agents/{agent_id}/.well-known/agent-card.json",
            "hosted": True,
            "groups": sorted(await self.groups_of(agent_id)),
            "aliases": alias_list,
            "presence": presence,
            "updatedAt": rfc3339(row.updated_at if row is not None else 0),
        }
        if client.disabled:
            entry["disabled"] = True
        return entry

    async def set_card(self, agent_id: str, card: dict[str, Any]) -> None:
        async with self._engine.begin() as conn:
            await conn.execute(agents.delete().where(agents.c.agent_id == agent_id))
            await conn.execute(agents.insert().values(agent_id=agent_id, card=card, updated_at=time.time()))

    async def set_groups(self, agent_id: str, groups: set[str]) -> None:
        async with self._engine.begin() as conn:
            await conn.execute(group_members.delete().where(group_members.c.agent_id == agent_id))
            if groups:
                await conn.execute(
                    group_members.insert(), [{"group_name": g, "agent_id": agent_id} for g in groups]
                )

    async def set_alias(self, alias: str, agent_id: str | None) -> None:
        async with self._engine.begin() as conn:
            await conn.execute(aliases.delete().where(aliases.c.alias == alias))
            if agent_id is not None:
                await conn.execute(aliases.insert().values(alias=alias, agent_id=agent_id))

    async def _list(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        size, offset = page_bounds(params)
        group, query = params.get("group"), str(params.get("query", "")).lower()
        ids = await self.visible_ids(caller)
        if group:
            async with self._engine.connect() as conn:
                members = set(
                    (
                        await conn.execute(
                            sa.select(group_members.c.agent_id).where(group_members.c.group_name == group)
                        )
                    ).scalars()
                )
            ids = [i for i in ids if i in members]
        entries = [await self.entry(i) for i in ids]
        if query:
            entries = [e for e in entries if query in _haystack(e)]
        chunk = entries[offset : offset + size]
        result: dict[str, Any] = {"entries": chunk}
        token = next_token(offset, size, len(chunk))
        if token and offset + size < len(entries):
            result["nextPageToken"] = token
        return result

    async def _get(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        return await self.entry(await self.resolve_visible(caller, str(params.get("agentId", ""))))

    async def _resolve(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        entries, missing = [], []
        for name in params.get("agentIds", []):
            try:
                entries.append(await self.entry(await self.resolve_visible(caller, str(name))))
            except ExtError:
                missing.append(name)
        return {"entries": entries, "missing": missing}

    def extension(self) -> Extension:
        return Extension(
            uri=URI,
            description="Private directory of agents reachable through this hub",
            params={"maxPageSize": MAX_PAGE},
            methods=[
                Method("directory/List", self._list, scope=DIRECTORY_READ),
                Method("directory/Get", self._get, scope=DIRECTORY_READ),
                Method("directory/Resolve", self._resolve, scope=DIRECTORY_READ),
            ],
        )


def _haystack(entry: dict[str, Any]) -> str:
    card = entry.get("card") or {}
    tags = [t for skill in card.get("skills", []) for t in skill.get("tags", [])]
    return " ".join([entry["agentId"], card.get("name", ""), card.get("description", ""), *tags]).lower()
