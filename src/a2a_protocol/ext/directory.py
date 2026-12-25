"""directory extension: which devices a caller may see, their signed cards, and name resolution."""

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
from a2a_protocol.ext.router import Caller, Extension, ExtError, Method, str_list
from a2a_protocol.server.sql import agents, clients, devices, live_sessions, owners, session_members

URI = "https://github.com/MAJIIDMN/a2a-protocol/ext/directory/v1"
INBOX_URI = "https://github.com/MAJIIDMN/a2a-protocol/ext/inbox/v1"
MAX_PAGE = 100


def not_found() -> ExtError:
    # One error for missing and invisible devices, so IDs and names cannot be probed.
    return ExtError(4120, 404, "device not found")


def ambiguous(candidates: list[dict[str, str]]) -> ExtError:
    return ExtError(4010, 409, "name matches more than one device", {"candidates": candidates})


PresenceLookup = Callable[[list[str]], Awaitable[dict[str, str]]]


def rfc3339(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).isoformat().replace("+00:00", "Z")


def page_bounds(params: dict[str, Any]) -> tuple[int, int]:
    """Page size and offset from `pageSize` and an opaque `pageToken`."""
    try:
        size = int(params.get("pageSize", MAX_PAGE))
        token = params.get("pageToken")
        offset = int(base64.urlsafe_b64decode(str(token).encode()).decode()) if token else 0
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
        self.sessions: Any = None  # the session extension, set by the hub; resolves session names

    async def visible_ids(self, caller: Caller) -> list[str]:
        """Enabled devices of the caller's owner or sharing a session with it; admins see every
        client, disabled ones too."""
        query = sa.select(clients.c.agent_id).order_by(clients.c.agent_id)
        if not caller.has(ADMIN):
            mine = sa.select(devices.c.owner_id).where(devices.c.device_id == caller.agent_id)
            peers = sa.select(devices.c.device_id).where(devices.c.owner_id.in_(mine))
            joined = sa.select(session_members.c.context_id).where(
                session_members.c.agent_id == caller.agent_id,
                session_members.c.context_id.in_(live_sessions()),
            )
            shared = sa.select(session_members.c.agent_id).where(session_members.c.context_id.in_(joined))
            query = query.where(
                clients.c.disabled.is_(False),
                sa.or_(clients.c.agent_id.in_(peers), clients.c.agent_id.in_(shared)),
            )
        async with self._engine.connect() as conn:
            return list((await conn.execute(query)).scalars())

    async def can_see(self, caller: Caller, agent_id: str) -> bool:
        return agent_id == caller.agent_id or agent_id in await self.visible_ids(caller)

    async def names(self, ids: list[str]) -> dict[str, str]:
        """Device name per ID; clients that are not devices keep their ID as name."""
        query = (
            sa.select(devices.c.device_id, owners.c.handle, devices.c.label)
            .join(owners, owners.c.owner_id == devices.c.owner_id)
            .where(devices.c.device_id.in_(ids))
        )
        async with self._engine.connect() as conn:
            found = {r.device_id: f"{r.handle}.{r.label}" for r in await conn.execute(query)}
        return {i: found.get(i, i) for i in ids}

    async def resolve(self, caller: Caller, name: str) -> str | None:
        """A visible device by ID, full name (`handle.label`) or label; None when nothing matches.
        A label that several visible devices share raises error 4010 with the candidates."""
        ids = sorted({caller.agent_id, *await self.visible_ids(caller)})
        if name in ids:
            return name
        handle, _, label = name.partition(".")
        query = (
            sa.select(devices.c.device_id, owners.c.handle, devices.c.label)
            .join(owners, owners.c.owner_id == devices.c.owner_id)
            .where(devices.c.device_id.in_(ids))
            .where(
                sa.or_(devices.c.label == name, sa.and_(owners.c.handle == handle, devices.c.label == label))
            )
            .order_by(devices.c.device_id)
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(query)).all()
        full = [r for r in rows if f"{r.handle}.{r.label}" == name]
        matches = full or rows
        if len(matches) > 1:
            raise ambiguous([{"id": r.device_id, "name": f"{r.handle}.{r.label}"} for r in matches])
        return str(matches[0].device_id) if matches else None

    async def resolve_visible(self, caller: Caller, name: str) -> str:
        agent_id = await self.resolve(caller, name)
        if agent_id is None:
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
            card.name = (await self.names([agent_id]))[agent_id]
            card.description = f"Device {card.name}, hosted by {self.hub_url}"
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

    async def shared_sessions(self, a: str, b: str) -> list[str]:
        mine = sa.select(session_members.c.context_id).where(
            session_members.c.agent_id == a, session_members.c.context_id.in_(live_sessions())
        )
        query = (
            sa.select(session_members.c.context_id)
            .where(session_members.c.agent_id == b, session_members.c.context_id.in_(mine))
            .order_by(session_members.c.context_id)
        )
        async with self._engine.connect() as conn:
            return list((await conn.execute(query)).scalars())

    async def entry(self, agent_id: str, caller: Caller | None = None) -> dict[str, Any]:
        query = (
            sa.select(owners.c.owner_id, owners.c.handle)
            .join(devices, devices.c.owner_id == owners.c.owner_id)
            .where(devices.c.device_id == agent_id)
        )
        async with self._engine.connect() as conn:
            client = (await conn.execute(clients.select().where(clients.c.agent_id == agent_id))).one()
            row = (await conn.execute(agents.select().where(agents.c.agent_id == agent_id))).first()
            owner = (await conn.execute(query)).first()
        card = await self.card(agent_id)
        presence = (await self.presence([agent_id])).get(agent_id, "unknown") if self.presence else "unknown"
        entry: dict[str, Any] = {
            "deviceId": agent_id,
            "deviceName": (await self.names([agent_id]))[agent_id],
            "ownerId": owner.owner_id if owner else None,
            "ownerHandle": owner.handle if owner else None,
            "card": MessageToDict(card) if card is not None else None,
            "cardUrl": f"{self.hub_url}/agents/{agent_id}/.well-known/agent-card.json",
            "hosted": True,
            "sharedSessions": await self.shared_sessions(caller.agent_id, agent_id) if caller else [],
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

    async def _list(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        size, offset = page_bounds(params)
        query = str(params.get("query", "")).lower()
        ids = await self.visible_ids(caller)
        if params.get("session"):
            if self.sessions is None:
                raise not_found()
            session_id = await self.sessions.resolve(caller, params["session"])
            async with self._engine.connect() as conn:
                members = set(
                    (
                        await conn.execute(
                            sa.select(session_members.c.agent_id).where(
                                session_members.c.context_id == session_id
                            )
                        )
                    ).scalars()
                )
            ids = [i for i in ids if i in members]
        entries = [await self.entry(i, caller) for i in ids]
        entries.sort(key=lambda e: e["deviceName"])
        if query:
            entries = [e for e in entries if query in _haystack(e)]
        chunk = entries[offset : offset + size]
        result: dict[str, Any] = {"entries": chunk}
        token = next_token(offset, size, len(chunk))
        if token and offset + size < len(entries):
            result["nextPageToken"] = token
        return result

    async def _get(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        return await self.entry(await self.resolve_visible(caller, str(params.get("device", ""))), caller)

    async def _resolve(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        entries: list[dict[str, Any]] = []
        missing: list[str] = []
        unclear: list[dict[str, Any]] = []
        for name in str_list(params, "devices"):
            try:
                entries.append(await self.entry(await self.resolve_visible(caller, str(name)), caller))
            except ExtError as e:
                if e.code == 4010:
                    unclear.append({"value": name, "candidates": e.data["candidates"]})
                else:
                    missing.append(name)
        return {"entries": entries, "missing": missing, "ambiguous": unclear}

    def extension(self) -> Extension:
        return Extension(
            uri=URI,
            description="Private directory of devices reachable through this hub",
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
    return " ".join([entry["deviceName"], card.get("name", ""), card.get("description", ""), *tags]).lower()
