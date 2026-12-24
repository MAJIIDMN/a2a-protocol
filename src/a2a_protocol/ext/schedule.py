"""schedule extension: tasks the hub sends on a device's behalf, once at a time or every interval.

The hub fires due schedules from its sweep loop, so a schedule runs within `sweep_seconds` of its
time. Each run is an ordinary task from the creator to the target in the session.
"""

from __future__ import annotations

import time
import uuid
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from a2a_protocol.auth.scopes import TASKS_READ, TASKS_SEND
from a2a_protocol.ext.directory import Directory, rfc3339
from a2a_protocol.ext.inbox import Inbox
from a2a_protocol.ext.router import Caller, Extension, ExtError, Method
from a2a_protocol.ext.session import Sessions
from a2a_protocol.server.sql import is_participant, schedules

URI = "https://github.com/MAJIIDMN/a2a-protocol/ext/schedule/v1"
MIN_INTERVAL = 300
MAX_PER_DEVICE = 50
MAX_TEXT = 20000


def not_found() -> ExtError:
    return ExtError(4321, 404, "schedule not found")


class Schedules:
    def __init__(
        self,
        engine: AsyncEngine,
        directory: Directory,
        sessions: Sessions,
        inbox: Inbox,
        min_interval: int = MIN_INTERVAL,
    ) -> None:
        self._engine = engine
        self._directory = directory
        self._sessions = sessions
        self._inbox = inbox
        self.min_interval = min_interval

    async def _name(self, device_id: str) -> str:
        return (await self._directory.names([device_id]))[device_id]

    async def _view(self, row: Any) -> dict[str, Any]:
        names = await self._sessions.names([row.session_id])
        return {
            "scheduleId": row.schedule_id,
            "session": row.session_id,
            "sessionName": names[row.session_id],
            "from": row.created_by,
            "fromName": await self._name(row.created_by),
            "to": row.to_agent,
            "toName": await self._name(row.to_agent),
            "text": row.text,
            "intervalSeconds": row.interval_seconds,
            "nextRunAt": rfc3339(row.next_run_at) if row.next_run_at else None,
            "lastRunAt": rfc3339(row.last_run_at) if row.last_run_at else None,
            "lastTaskId": row.last_task_id,
            "runs": row.runs,
            "state": row.state,
            **({"stoppedReason": row.stopped_reason} if row.stopped_reason else {}),
            "createdAt": rfc3339(row.created_at),
        }

    async def _create(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        session_id = await self._sessions.resolve(caller, params.get("session"))
        target = await self._directory.resolve_visible(caller, str(params.get("to", "")))
        if not await is_participant(self._engine, session_id, target):
            raise ExtError(4283, 404, "target device is not a member of the session")
        text = str(params.get("text", ""))
        if not text.strip() or len(text) > MAX_TEXT:
            raise ExtError(4322, 400, f"text must be 1 to {MAX_TEXT} characters")
        interval = params.get("intervalSeconds")
        if interval is not None and (
            not isinstance(interval, int) or isinstance(interval, bool) or interval < self.min_interval
        ):
            raise ExtError(
                4322, 400, f"intervalSeconds must be a whole number of at least {self.min_interval}"
            )
        now = time.time()
        if params.get("at"):
            try:
                at = datetime.fromisoformat(str(params["at"]).replace("Z", "+00:00"))
            except ValueError as e:
                raise ExtError(4322, 400, "at must be an RFC 3339 time") from e
            if at.tzinfo is None:  # the hub's clock zone would decide the hour otherwise
                raise ExtError(4322, 400, "at needs a zone offset, for example Z or +07:00")
            first = at.timestamp()
        elif interval is not None:
            first = now + interval
        else:
            raise ExtError(4322, 400, "give at, intervalSeconds, or both")
        async with self._engine.connect() as conn:
            count = (
                await conn.execute(
                    sa.select(sa.func.count()).where(
                        schedules.c.created_by == caller.agent_id, schedules.c.state == "active"
                    )
                )
            ).scalar_one()
        if count >= MAX_PER_DEVICE:
            raise ExtError(4323, 409, f"a device can have at most {MAX_PER_DEVICE} active schedules")
        schedule_id = uuid.uuid4().hex
        async with self._engine.begin() as conn:
            await conn.execute(
                schedules.insert().values(
                    schedule_id=schedule_id,
                    session_id=session_id,
                    created_by=caller.agent_id,
                    to_agent=target,
                    text=text,
                    interval_seconds=interval,
                    next_run_at=max(first, now),
                    runs=0,
                    state="active",
                    created_at=now,
                )
            )
        return await self._view(await self._row(schedule_id))

    async def _row(self, schedule_id: str) -> Any:
        async with self._engine.connect() as conn:
            return (
                await conn.execute(schedules.select().where(schedules.c.schedule_id == schedule_id))
            ).first()

    async def _list(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        query = schedules.select().where(
            sa.or_(schedules.c.created_by == caller.agent_id, schedules.c.to_agent == caller.agent_id)
        )
        if params.get("session"):
            query = query.where(
                schedules.c.session_id == await self._sessions.resolve(caller, params["session"])
            )
        if not params.get("includeEnded"):
            query = query.where(schedules.c.state == "active")
        async with self._engine.connect() as conn:
            rows = (await conn.execute(query.order_by(schedules.c.created_at))).all()
        return {"schedules": [await self._view(r) for r in rows]}

    async def _delete(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        row = await self._row(str(params.get("scheduleId", "")))
        if row is None or caller.agent_id not in (row.created_by, row.to_agent):
            raise not_found()
        await self._stop(row.schedule_id, f"deleted by {await self._name(caller.agent_id)}")
        return await self._view(await self._row(row.schedule_id))

    async def _stop(self, schedule_id: str, reason: str) -> None:
        async with self._engine.begin() as conn:
            await conn.execute(
                schedules.update()
                .where(schedules.c.schedule_id == schedule_id)
                .values(state="stopped", stopped_reason=reason[:200], next_run_at=None)
            )

    async def fire_due(self, now: float | None = None) -> int:
        """Sends every due schedule's task and moves it to its next run. Returns how many fired."""
        now = time.time() if now is None else now
        query = (
            schedules.select()
            .where(schedules.c.state == "active", schedules.c.next_run_at <= now)
            .order_by(schedules.c.next_run_at)
            .limit(100)
        )
        async with self._engine.connect() as conn:
            due = (await conn.execute(query)).all()
        fired = 0
        for row in due:
            if not await is_participant(self._engine, row.session_id, row.created_by):
                await self._stop(row.schedule_id, "the creator left the session")
                continue
            if not await is_participant(self._engine, row.session_id, row.to_agent):
                await self._stop(row.schedule_id, "the target left the session")
                continue
            meta = {"schedule": {"scheduleId": row.schedule_id, "run": row.runs + 1}}
            task_id = await self._inbox.send_text(
                row.created_by, row.to_agent, row.session_id, row.text, meta
            )
            values: dict[str, Any] = {"runs": row.runs + 1, "last_run_at": now, "last_task_id": task_id}
            if row.interval_seconds:
                missed = int(
                    (now - row.next_run_at) // row.interval_seconds
                )  # skip runs the hub slept through
                values["next_run_at"] = row.next_run_at + (missed + 1) * row.interval_seconds
            else:
                values.update(state="done", next_run_at=None)
            async with self._engine.begin() as conn:
                await conn.execute(
                    schedules.update().where(schedules.c.schedule_id == row.schedule_id).values(**values)
                )
            fired += 1
        return fired

    def extension(self) -> Extension:
        return Extension(
            uri=URI,
            description="Tasks the hub sends on a device's behalf, once or on an interval",
            params={"minIntervalSeconds": self.min_interval, "maxActivePerDevice": MAX_PER_DEVICE},
            methods=[
                Method("schedule/Create", self._create, scope=TASKS_SEND),
                Method("schedule/List", self._list, scope=TASKS_READ),
                Method("schedule/Delete", self._delete, scope=TASKS_SEND),
            ],
        )
