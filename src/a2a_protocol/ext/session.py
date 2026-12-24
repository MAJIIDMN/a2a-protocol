"""session extension: sessions that devices join with a code. The session ID is the A2A contextId."""

from __future__ import annotations

import re
import time
from collections.abc import Awaitable, Callable
from typing import Any

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from a2a_protocol.auth.scopes import TASKS_READ, TASKS_SEND
from a2a_protocol.ext.device import code_hash, new_code, new_id
from a2a_protocol.ext.directory import ambiguous, rfc3339
from a2a_protocol.ext.router import Caller, Extension, ExtError, Method
from a2a_protocol.server.sql import (
    devices,
    grants,
    handoff_offers,
    inbox_items,
    is_participant,
    owners,
    session_members,
    session_revocations,
    sessions,
)

URI = "https://github.com/MAJIIDMN/a2a-protocol/ext/session/v1"
SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
CODE_TTL = 7 * 86400
MAX_CODE_TTL = 30 * 86400

EventSink = Callable[[str, str, str, str, dict[str, Any]], Awaitable[None]]
"""Called with (device, sender, session ID, event type, data) to queue an inbox event."""


def not_found() -> ExtError:
    # One error for missing sessions and sessions the caller is not in, so IDs cannot be probed.
    return ExtError(4280, 404, "session not found")


def bad_code() -> ExtError:
    return ExtError(4281, 400, "join code unknown, expired or rotated")


class Sessions:
    def __init__(
        self, engine: AsyncEngine, code_ttl: int = CODE_TTL, max_code_ttl: int = MAX_CODE_TTL
    ) -> None:
        self.engine = engine
        self.code_ttl = code_ttl
        self.max_code_ttl = max_code_ttl
        self.events: EventSink | None = None

    # Lookups other extensions use.

    async def is_member(self, session_id: str, device_id: str) -> bool:
        """A member of a live session: archived sessions let nobody in."""
        return await is_participant(self.engine, session_id, device_id)

    async def add_member(self, session_id: str, device_id: str) -> None:
        if await self.is_member(session_id, device_id):
            return
        try:
            async with self.engine.begin() as conn:
                await conn.execute(
                    session_members.insert().values(
                        context_id=session_id, agent_id=device_id, role="member", joined_at=time.time()
                    )
                )
        except IntegrityError:
            pass  # joined at the same moment by another request

    async def device_disabled(self, device_id: str) -> None:
        """Ends the device's memberships and moves the sessions it owns or leads."""
        async with self.engine.connect() as conn:
            owned = (
                await conn.execute(sa.select(sessions).where(sessions.c.owner_device == device_id))
            ).all()
            led = list(
                (
                    await conn.execute(
                        sa.select(sessions.c.session_id).where(sessions.c.lead_device == device_id)
                    )
                ).scalars()
            )
        async with self.engine.begin() as conn:
            await conn.execute(session_members.delete().where(session_members.c.agent_id == device_id))
        for row in owned:
            heir = await self._heir(row.session_id, row.owner_id)
            await self._set_owner(row.session_id, heir)
        for session_id in led:
            async with self.engine.begin() as conn:
                owner = (
                    await conn.execute(
                        sa.select(sessions.c.owner_device).where(sessions.c.session_id == session_id)
                    )
                ).scalar()
                await conn.execute(
                    sessions.update().where(sessions.c.session_id == session_id).values(lead_device=owner)
                )

    async def _heir(self, session_id: str, owner_id: str) -> str | None:
        """The oldest enrolled member device of the session's owner, or None (hub admin control)."""
        query = (
            sa.select(devices.c.device_id)
            .join(session_members, session_members.c.agent_id == devices.c.device_id)
            .where(session_members.c.context_id == session_id, devices.c.owner_id == owner_id)
            .order_by(devices.c.enrolled_at)
            .limit(1)
        )
        async with self.engine.connect() as conn:
            heir = (await conn.execute(query)).scalar()
        return str(heir) if heir is not None else None

    async def _set_owner(self, session_id: str, device_id: str | None) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(
                session_members.update()
                .where(session_members.c.context_id == session_id)
                .values(role="member")
            )
            await conn.execute(
                sessions.update().where(sessions.c.session_id == session_id).values(owner_device=device_id)
            )
            if device_id is not None:
                await conn.execute(
                    session_members.update()
                    .where(
                        session_members.c.context_id == session_id, session_members.c.agent_id == device_id
                    )
                    .values(role="owner")
                )

    # Views.

    async def _row(self, session_id: str) -> Any:
        query = (
            sa.select(sessions, owners.c.handle)
            .join(owners, owners.c.owner_id == sessions.c.owner_id)
            .where(sessions.c.session_id == session_id)
        )
        async with self.engine.connect() as conn:
            return (await conn.execute(query)).first()

    async def _device_name(self, device_id: str | None) -> str | None:
        if device_id is None:
            return None
        query = (
            sa.select(owners.c.handle, devices.c.label)
            .join(devices, devices.c.owner_id == owners.c.owner_id)
            .where(devices.c.device_id == device_id)
        )
        async with self.engine.connect() as conn:
            row = (await conn.execute(query)).first()
        return f"{row.handle}.{row.label}" if row else device_id

    async def view(self, session_id: str, device_id: str) -> dict[str, Any]:
        row = await self._row(session_id)
        query = sa.select(session_members.c.joined_at).where(
            session_members.c.context_id == session_id, session_members.c.agent_id == device_id
        )
        async with self.engine.connect() as conn:
            joined = (await conn.execute(query)).scalar()
        return {
            "sessionId": row.session_id,
            "sessionName": f"{row.handle}/{row.slug}",
            "ownerDeviceId": row.owner_device,
            "ownerDeviceName": await self._device_name(row.owner_device),
            "role": "owner" if row.owner_device == device_id else "member",
            "createdAt": rfc3339(row.created_at),
            "joinedAt": rfc3339(joined) if joined is not None else None,
            **({"archivedAt": rfc3339(row.archived_at)} if row.archived_at else {}),
        }

    async def names(self, session_ids: list[str]) -> dict[str, str]:
        query = (
            sa.select(sessions.c.session_id, owners.c.handle, sessions.c.slug)
            .join(owners, owners.c.owner_id == sessions.c.owner_id)
            .where(sessions.c.session_id.in_(session_ids))
        )
        async with self.engine.connect() as conn:
            found = {r.session_id: f"{r.handle}/{r.slug}" for r in await conn.execute(query)}
        return {s: found.get(s, s) for s in session_ids}

    # Resolution.

    async def resolve(self, caller: Caller, value: Any, *, archived: bool = False) -> str:
        """A session the caller is a member of, by ID, full name (`handle/slug`) or slug. Archived
        sessions resolve only with `archived=True`, so every other method treats them as gone."""
        name = str(value or "")
        mine = sa.select(session_members.c.context_id).where(session_members.c.agent_id == caller.agent_id)
        handle, _, slug = name.partition("/")
        query = (
            sa.select(sessions.c.session_id, owners.c.handle, sessions.c.slug)
            .join(owners, owners.c.owner_id == sessions.c.owner_id)
            .where(sessions.c.session_id.in_(mine))
            .where(sa.true() if archived else sessions.c.archived_at.is_(None))
            .where(
                sa.or_(
                    sessions.c.session_id == name,
                    sessions.c.slug == name,
                    sa.and_(owners.c.handle == handle, sessions.c.slug == slug),
                )
            )
            .order_by(sessions.c.session_id)
        )
        async with self.engine.connect() as conn:
            rows = (await conn.execute(query)).all()
        exact = [r for r in rows if r.session_id == name or f"{r.handle}/{r.slug}" == name]
        matches = exact or rows
        if len(matches) > 1:
            raise ambiguous([{"id": r.session_id, "name": f"{r.handle}/{r.slug}"} for r in matches])
        if not matches:
            raise not_found()
        return str(matches[0].session_id)

    async def _owned(self, caller: Caller, value: Any, *, archived: bool = False) -> Any:
        session_id = await self.resolve(caller, value, archived=archived)
        row = await self._row(session_id)
        if row.owner_device != caller.agent_id:
            raise ExtError(4282, 403, "only the session's owner device can do this")
        return row

    # Methods.

    def _ttl(self, params: dict[str, Any]) -> int:
        try:
            ttl = int(params.get("expiresInSeconds") or self.code_ttl)
        except (TypeError, ValueError) as e:
            raise ExtError(4286, 400, "expiresInSeconds must be a number") from e
        if not 0 < ttl <= self.max_code_ttl:
            raise ExtError(4286, 400, f"expiry must be between 1 and {self.max_code_ttl} seconds")
        return ttl

    async def _new_code(self, conn: Any, session_id: str, ttl: int) -> tuple[str, float, float]:
        code, now = new_code("join_"), time.time()
        await conn.execute(
            sessions.update()
            .where(sessions.c.session_id == session_id)
            .values(code_hash=code_hash(code), code_created_at=now, code_expires_at=now + ttl)
        )
        return code, now, now + ttl

    async def create(self, device_id: str, slug: str, ttl: int | None = None) -> dict[str, Any]:
        if not SLUG.fullmatch(slug):
            raise ExtError(4286, 400, f"slug must match {SLUG.pattern}")
        async with self.engine.connect() as conn:
            owner_id = (
                await conn.execute(sa.select(devices.c.owner_id).where(devices.c.device_id == device_id))
            ).scalar()
        if owner_id is None:
            raise ExtError(4003, 403, "only enrolled devices can create sessions")
        session_id, now = new_id("ses_"), time.time()
        try:
            async with self.engine.begin() as conn:
                await conn.execute(
                    sessions.insert().values(
                        session_id=session_id,
                        owner_id=owner_id,
                        slug=slug,
                        owner_device=device_id,
                        lead_device=device_id,
                        created_at=now,
                    )
                )
                await conn.execute(
                    session_members.insert().values(
                        context_id=session_id, agent_id=device_id, role="owner", joined_at=now
                    )
                )
                code, _, expires = await self._new_code(conn, session_id, ttl or self.code_ttl)
        except IntegrityError as e:
            raise ExtError(4284, 409, "slug already used by a session of this owner") from e
        return {
            "session": await self.view(session_id, device_id),
            "code": code,
            "codeExpiresAt": rfc3339(expires),
        }

    async def join(self, device_id: str, code: str) -> dict[str, Any]:
        query = sa.select(sessions).where(
            sessions.c.code_hash == code_hash(code), sessions.c.code_expires_at > time.time()
        )
        async with self.engine.connect() as conn:
            row = (await conn.execute(query)).first()
            if row is None:
                raise bad_code()
            revoked = (
                await conn.execute(
                    sa.select(session_revocations.c.revoked_at).where(
                        session_revocations.c.context_id == row.session_id,
                        session_revocations.c.agent_id == device_id,
                    )
                )
            ).scalar()
        if revoked is not None and row.code_created_at <= revoked:
            raise ExtError(4288, 403, "device was revoked; ask the owner for a new code")
        if not await self.is_member(row.session_id, device_id):
            await self.add_member(row.session_id, device_id)
            if self.events is not None and row.owner_device:
                name = await self._device_name(device_id)
                data = {"sessionId": row.session_id, "deviceId": device_id, "deviceName": name}
                await self.events(row.owner_device, device_id, row.session_id, "session.joined", data)
        return await self.view(row.session_id, device_id)

    async def _create(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        return await self.create(caller.agent_id, str(params.get("slug", "")), self._ttl(params))

    async def _get(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        return await self.view(await self.resolve(caller, params.get("session")), caller.agent_id)

    async def _list(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        query = (
            sa.select(session_members.c.context_id)
            .join(sessions, sessions.c.session_id == session_members.c.context_id)
            .where(session_members.c.agent_id == caller.agent_id)
        )
        if not params.get("includeArchived"):
            query = query.where(sessions.c.archived_at.is_(None))
        async with self.engine.connect() as conn:
            ids = list((await conn.execute(query)).scalars())
        views = [await self.view(i, caller.agent_id) for i in ids]
        return {"sessions": sorted(views, key=lambda v: v["sessionName"])}

    async def _join(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        return await self.join(caller.agent_id, str(params.get("code", "")))

    async def _leave(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        session_id = await self.resolve(caller, params.get("session"))
        row = await self._row(session_id)
        if row.owner_device == caller.agent_id:
            raise ExtError(4287, 409, "the owner device must transfer the session before leaving")
        await self._drop(session_id, caller.agent_id, caller.agent_id)
        return {}

    async def _drop(self, session_id: str, device_id: str, by: str) -> None:
        async with self.engine.begin() as conn:
            # What the device was trusted with here ends with its membership.
            await conn.execute(
                grants.update()
                .where(
                    grants.c.session_id == session_id,
                    grants.c.agent_id == device_id,
                    grants.c.revoked_at.is_(None),
                )
                .values(revoked_by=by, revoked_at=time.time())
            )
            await conn.execute(
                handoff_offers.update()
                .where(
                    handoff_offers.c.context_id == session_id,
                    handoff_offers.c.state == "pending",
                    sa.or_(handoff_offers.c.to_agent == device_id, handoff_offers.c.from_agent == device_id),
                )
                .values(state="canceled")
            )
            await conn.execute(
                session_members.delete().where(
                    session_members.c.context_id == session_id, session_members.c.agent_id == device_id
                )
            )
            await conn.execute(
                sessions.update()
                .where(sessions.c.session_id == session_id, sessions.c.lead_device == device_id)
                .values(lead_device=sessions.c.owner_device)
            )
            # Items still waiting for the device in this session are no longer its to read.
            await conn.execute(
                inbox_items.update()
                .where(
                    inbox_items.c.agent_id == device_id,
                    inbox_items.c.context_id == session_id,
                    inbox_items.c.state == "pending",
                )
                .values(state="dropped")
            )

    async def members(self, session_id: str) -> list[dict[str, Any]]:
        query = (
            sa.select(session_members)
            .where(session_members.c.context_id == session_id)
            .order_by(session_members.c.joined_at, session_members.c.agent_id)
        )
        async with self.engine.connect() as conn:
            rows = (await conn.execute(query)).all()
        return [
            {
                "deviceId": r.agent_id,
                "deviceName": await self._device_name(r.agent_id),
                "role": r.role,
                "joinedAt": rfc3339(r.joined_at),
            }
            for r in rows
        ]

    async def _members(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        session_id = await self.resolve(caller, params.get("session"))
        result: dict[str, Any] = {"members": await self.members(session_id)}
        row = await self._row(session_id)
        if row.owner_device == caller.agent_id:
            query = sa.select(session_revocations).where(session_revocations.c.context_id == session_id)
            async with self.engine.connect() as conn:
                revoked = (await conn.execute(query.order_by(session_revocations.c.revoked_at))).all()
            result["codeExpiresAt"] = rfc3339(row.code_expires_at) if row.code_expires_at else None
            result["codeCreatedAt"] = rfc3339(row.code_created_at) if row.code_created_at else None
            result["revoked"] = [
                {
                    "deviceId": r.agent_id,
                    "deviceName": await self._device_name(r.agent_id),
                    "revokedAt": rfc3339(r.revoked_at),
                    "revokedBy": r.revoked_by,
                }
                for r in revoked
            ]
        return result

    async def _code(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        row = await self._owned(caller, params.get("session"))
        if not params.get("rotate"):
            return {
                "codeExpiresAt": rfc3339(row.code_expires_at) if row.code_expires_at else None,
                "codeCreatedAt": rfc3339(row.code_created_at) if row.code_created_at else None,
            }
        async with self.engine.begin() as conn:
            code, created, expires = await self._new_code(conn, row.session_id, self._ttl(params))
        return {"code": code, "codeExpiresAt": rfc3339(expires), "codeCreatedAt": rfc3339(created)}

    async def _revoke(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        row = await self._owned(caller, params.get("session"))
        device_id = await self._member(row.session_id, params.get("device"))
        if device_id == caller.agent_id:
            raise ExtError(4287, 409, "the owner device cannot revoke itself")
        await self._drop(row.session_id, device_id, caller.agent_id)
        async with self.engine.begin() as conn:
            await conn.execute(
                session_revocations.delete().where(
                    session_revocations.c.context_id == row.session_id,
                    session_revocations.c.agent_id == device_id,
                )
            )
            await conn.execute(
                session_revocations.insert().values(
                    context_id=row.session_id,
                    agent_id=device_id,
                    revoked_at=time.time(),
                    revoked_by=caller.agent_id,
                )
            )
        return {"members": await self.members(row.session_id)}

    async def _member(self, session_id: str, value: Any) -> str:
        """A member of the session by device ID, full name or label."""
        name = str(value or "")
        handle, _, label = name.partition(".")
        query = (
            sa.select(session_members.c.agent_id, owners.c.handle, devices.c.label)
            .select_from(session_members)
            .outerjoin(devices, devices.c.device_id == session_members.c.agent_id)
            .outerjoin(owners, owners.c.owner_id == devices.c.owner_id)
            .where(session_members.c.context_id == session_id)
            .where(
                sa.or_(
                    session_members.c.agent_id == name,
                    devices.c.label == name,
                    sa.and_(owners.c.handle == handle, devices.c.label == label),
                )
            )
        )
        async with self.engine.connect() as conn:
            rows = (await conn.execute(query)).all()
        exact = [r for r in rows if r.agent_id == name or f"{r.handle}.{r.label}" == name]
        matches = exact or rows
        if len(matches) > 1:
            raise ambiguous([{"id": r.agent_id, "name": f"{r.handle}.{r.label}"} for r in matches])
        if not matches:
            raise ExtError(4283, 403, "device is not a member of the session")
        return str(matches[0].agent_id)

    async def _rename(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        row = await self._owned(caller, params.get("session"))
        slug = str(params.get("slug", ""))
        if not SLUG.fullmatch(slug):
            raise ExtError(4286, 400, f"slug must match {SLUG.pattern}")
        try:
            async with self.engine.begin() as conn:
                await conn.execute(
                    sessions.update().where(sessions.c.session_id == row.session_id).values(slug=slug)
                )
        except IntegrityError as e:
            raise ExtError(4284, 409, "slug already used by a session of this owner") from e
        return await self.view(row.session_id, caller.agent_id)

    async def _transfer(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        row = await self._owned(caller, params.get("session"))
        device_id = await self._member(row.session_id, params.get("device"))
        async with self.engine.connect() as conn:
            new_owner = (
                await conn.execute(sa.select(devices.c.owner_id).where(devices.c.device_id == device_id))
            ).scalar()
        try:
            async with self.engine.begin() as conn:
                await conn.execute(
                    sessions.update()
                    .where(sessions.c.session_id == row.session_id)
                    .values(owner_id=new_owner)
                )
        except IntegrityError as e:
            raise ExtError(
                4284, 409, "the new owner already has a session with this slug; rename first"
            ) from e
        await self._set_owner(row.session_id, device_id)
        return await self.view(row.session_id, caller.agent_id)

    async def _archive(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        """Archives a session, or restores it with `restore: true`. Archiving drops the join code."""
        restore = bool(params.get("restore"))
        row = await self._owned(caller, params.get("session"), archived=True)
        if bool(row.archived_at) != restore:
            state = "live" if restore else "archived"
            raise ExtError(4289, 409, f"session is already {state}")
        values: dict[str, Any] = (
            {"archived_at": None}
            if restore
            else {
                "archived_at": time.time(),
                "code_hash": None,
                "code_expires_at": None,
            }
        )
        async with self.engine.begin() as conn:
            await conn.execute(
                sessions.update().where(sessions.c.session_id == row.session_id).values(**values)
            )
        return await self.view(row.session_id, caller.agent_id)

    async def transfer_as_admin(self, session_id: str, device_id: str) -> None:
        """For the admin CLI: give a session whose owner devices are gone to one of its members."""
        if not await self.is_member(session_id, device_id):
            raise ValueError("the device is not a member of the session")
        await self._set_owner(session_id, device_id)

    async def list_all(self) -> list[dict[str, Any]]:
        """For the admin CLI."""
        query = sa.select(sessions, owners.c.handle).join(owners, owners.c.owner_id == sessions.c.owner_id)
        async with self.engine.connect() as conn:
            rows = (await conn.execute(query.order_by(owners.c.handle, sessions.c.slug))).all()
        return [
            {
                "sessionId": r.session_id,
                "sessionName": f"{r.handle}/{r.slug}",
                "ownerDeviceId": r.owner_device,
                "members": len(await self.members(r.session_id)),
                **({"archivedAt": rfc3339(r.archived_at)} if r.archived_at else {}),
            }
            for r in rows
        ]

    def extension(self) -> Extension:
        return Extension(
            uri=URI,
            description="Sessions that devices join with a code; the session ID is the contextId",
            params={"joinCodeTtlSeconds": self.code_ttl, "maxJoinCodeTtlSeconds": self.max_code_ttl},
            methods=[
                Method("session/Create", self._create, scope=TASKS_SEND),
                Method("session/Get", self._get, scope=TASKS_READ),
                Method("session/List", self._list, scope=TASKS_READ),
                Method("session/Join", self._join, scope=TASKS_SEND),
                Method("session/Leave", self._leave, scope=TASKS_SEND),
                Method("session/Members", self._members, scope=TASKS_READ),
                Method("session/Code", self._code, scope=TASKS_SEND),
                Method("session/Revoke", self._revoke, scope=TASKS_SEND),
                Method("session/Rename", self._rename, scope=TASKS_SEND),
                Method("session/Transfer", self._transfer, scope=TASKS_SEND),
                Method("session/Archive", self._archive, scope=TASKS_SEND),
            ],
        )
