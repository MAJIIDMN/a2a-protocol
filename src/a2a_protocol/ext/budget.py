"""budget extension: a daily limit on the work one device does in one session.

A unit is whatever the device counts, usually one model run. The device spends before it works;
the hub refuses a spend past the limit, so the device knows to stop until the next UTC day.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from typing import Any

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from a2a_protocol.auth.scopes import TASKS_READ, TASKS_SEND
from a2a_protocol.ext.directory import Directory, rfc3339
from a2a_protocol.ext.router import Caller, Extension, ExtError, Method
from a2a_protocol.ext.session import Sessions
from a2a_protocol.server.sql import budget_usage, budgets, devices, is_participant

URI = "https://github.com/MAJIIDMN/a2a-protocol/ext/budget/v1"
MAX_UNITS = 100_000


def _day(now: float) -> str:
    return datetime.fromtimestamp(now, UTC).strftime("%Y-%m-%d")


def _resets_at(now: float) -> str:
    start = datetime.fromtimestamp(now, UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    return rfc3339((start + timedelta(days=1)).timestamp())


class Budgets:
    def __init__(self, engine: AsyncEngine, directory: Directory, sessions: Sessions) -> None:
        self._engine = engine
        self._directory = directory
        self._sessions = sessions

    async def _owner_of(self, device_id: str) -> str | None:
        query = sa.select(devices.c.owner_id).where(devices.c.device_id == device_id)
        async with self._engine.connect() as conn:
            owner = (await conn.execute(query)).scalar()
        return str(owner) if owner is not None else None

    async def _target(self, caller: Caller, params: dict[str, Any]) -> tuple[str, str]:
        session_id = await self._sessions.resolve(caller, params.get("session"))
        device = params.get("device")
        target = await self._directory.resolve_visible(caller, str(device)) if device else caller.agent_id
        if not await is_participant(self._engine, session_id, target):
            raise ExtError(4302, 404, "device is not a member of the session")
        return session_id, target

    async def view(self, session_id: str, device_id: str, now: float | None = None) -> dict[str, Any]:
        now = time.time() if now is None else now
        async with self._engine.connect() as conn:
            row = (
                await conn.execute(
                    budgets.select().where(
                        budgets.c.session_id == session_id, budgets.c.agent_id == device_id
                    )
                )
            ).first()
            used = (
                await conn.execute(
                    sa.select(budget_usage.c.units).where(
                        budget_usage.c.session_id == session_id,
                        budget_usage.c.agent_id == device_id,
                        budget_usage.c.day == _day(now),
                    )
                )
            ).scalar() or 0
        names = await self._sessions.names([session_id])
        view: dict[str, Any] = {
            "session": session_id,
            "sessionName": names[session_id],
            "device": device_id,
            "deviceName": await self._sessions._device_name(device_id),
            "usedToday": int(used),
            "resetsAt": _resets_at(now),
        }
        if row is None:
            return {**view, "unitsPerDay": None, "remaining": None}
        return {
            **view,
            "unitsPerDay": row.units_per_day,
            "remaining": max(0, row.units_per_day - int(used)),
            "setBy": row.set_by,
            "setAt": rfc3339(row.set_at),
        }

    async def _set(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        session_id, target = await self._target(caller, params)
        if await self._owner_of(caller.agent_id) != await self._owner_of(target):
            raise ExtError(4301, 403, "only a device of the same owner sets a device's budget")
        units = params.get("unitsPerDay")
        key = (budgets.c.session_id == session_id, budgets.c.agent_id == target)
        async with self._engine.begin() as conn:
            await conn.execute(budgets.delete().where(*key))
            if units is not None:
                if not isinstance(units, int) or isinstance(units, bool) or not 0 <= units <= MAX_UNITS:
                    raise ExtError(4303, 400, f"unitsPerDay must be a whole number from 0 to {MAX_UNITS}")
                await conn.execute(
                    budgets.insert().values(
                        session_id=session_id,
                        agent_id=target,
                        units_per_day=units,
                        set_by=caller.agent_id,
                        set_at=time.time(),
                    )
                )
        return await self.view(session_id, target)

    async def _get(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        session_id, target = await self._target(caller, params)
        return await self.view(session_id, target)

    async def spend(
        self, session_id: str, device_id: str, units: int, now: float | None = None
    ) -> dict[str, Any]:
        """Counts `units` against today's limit, or raises 4300 and counts nothing."""
        now = time.time() if now is None else now
        day = _day(now)
        async with self._engine.connect() as conn:
            limit = (
                await conn.execute(
                    sa.select(budgets.c.units_per_day).where(
                        budgets.c.session_id == session_id, budgets.c.agent_id == device_id
                    )
                )
            ).scalar()
        row = (
            budget_usage.c.session_id == session_id,
            budget_usage.c.agent_id == device_id,
            budget_usage.c.day == day,
        )
        for _ in range(2):  # a second try covers two first spends of the day racing on the insert
            async with self._engine.begin() as conn:
                update = budget_usage.update().where(*row)
                if limit is not None:
                    update = update.where(budget_usage.c.units + units <= limit)
                done = await conn.execute(update.values(units=budget_usage.c.units + units))
                if done.rowcount == 1:
                    break
                exists = (await conn.execute(sa.select(budget_usage.c.units).where(*row))).first()
                if exists is not None or (limit is not None and units > limit):
                    raise ExtError(
                        4300,
                        429,
                        "budget used up for today",
                        {"unitsPerDay": limit, "resetsAt": _resets_at(now)},
                    )
                try:
                    async with conn.begin_nested():  # a failed insert must not abort the transaction
                        await conn.execute(
                            budget_usage.insert().values(
                                session_id=session_id, agent_id=device_id, day=day, units=units
                            )
                        )
                    break
                except IntegrityError:
                    continue
        return await self.view(session_id, device_id, now)

    async def _spend(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        session_id = await self._sessions.resolve(caller, params.get("session"))
        units = params.get("units", 1)
        if not isinstance(units, int) or isinstance(units, bool) or not 1 <= units <= MAX_UNITS:
            raise ExtError(4303, 400, f"units must be a whole number from 1 to {MAX_UNITS}")
        return await self.spend(session_id, caller.agent_id, units)

    def extension(self) -> Extension:
        return Extension(
            uri=URI,
            description="Daily limits on the work a device does in a session",
            params={"period": "day", "timezone": "UTC"},
            methods=[
                Method("budget/Set", self._set, scope=TASKS_SEND),
                Method("budget/Get", self._get, scope=TASKS_READ),
                Method("budget/Spend", self._spend, scope=TASKS_SEND),
            ],
        )
