"""presence extension: agents report online, busy or away; the hub marks silent ones offline."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from typing import Any

import anyio
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from a2a_protocol.auth.scopes import DIRECTORY_READ
from a2a_protocol.ext.directory import Directory, rfc3339
from a2a_protocol.ext.router import SELF, Caller, Event, Extension, ExtError, Method
from a2a_protocol.server.sql import presence

URI = "https://github.com/MAJIIDMN/a2a-protocol/ext/presence/v1"
STATUSES = frozenset({"online", "busy", "away"})


class Presence:
    def __init__(
        self,
        engine: AsyncEngine,
        directory: Directory,
        heartbeat_seconds: float = 60,
        offline_after_missed: int = 2,
        watch_interval: float = 5,
    ) -> None:
        self._engine = engine
        self._directory = directory
        self.heartbeat_seconds = heartbeat_seconds
        self.offline_after_missed = offline_after_missed
        self._watch_interval = watch_interval
        directory.presence = self.statuses

    async def heartbeat(self, agent_id: str, status: str = "online", **fields: Any) -> dict[str, Any]:
        if status not in STATUSES:
            raise ExtError(4180, 400, "status must be online, busy or away")
        try:
            await self._write(agent_id, status, fields)
        except IntegrityError:  # another first heartbeat inserted the row meanwhile: update it
            await self._write(agent_id, status, fields)
        return (await self.get([agent_id]))[0]

    async def _write(self, agent_id: str, status: str, fields: dict[str, Any]) -> None:
        now = time.time()
        async with self._engine.begin() as conn:
            row = (await conn.execute(presence.select().where(presence.c.agent_id == agent_id))).first()
            since = row.since if row is not None and self._status(row, now) == status else now
            values = {
                "status": status,
                "note": (fields.get("note") or None) and str(fields["note"])[:200],
                "auto_run": bool(fields.get("autoRun", row.auto_run if row else False)),
                "active_tasks": int(fields.get("activeTasks", 0)),
                "last_seen": now,
                "since": since,
            }
            if row is None:
                await conn.execute(presence.insert().values(agent_id=agent_id, **values))
            else:
                await conn.execute(presence.update().where(presence.c.agent_id == agent_id).values(**values))

    async def touch(self, agent_id: str) -> None:
        """An open inbox stream counts as a heartbeat; keep the reported status."""
        async with self._engine.begin() as conn:
            updated = await conn.execute(
                presence.update().where(presence.c.agent_id == agent_id).values(last_seen=time.time())
            )
        if updated.rowcount == 0:
            await self.heartbeat(agent_id)

    def _status(self, row: Any, now: float) -> str:
        silent = now - row.last_seen > self.heartbeat_seconds * self.offline_after_missed
        return "offline" if silent else str(row.status)

    async def get(self, agent_ids: list[str]) -> list[dict[str, Any]]:
        now = time.time()
        async with self._engine.connect() as conn:
            rows = (await conn.execute(presence.select().where(presence.c.agent_id.in_(agent_ids)))).all()
        found = {row.agent_id: row for row in rows}
        result = []
        for agent_id in agent_ids:
            row = found.get(agent_id)
            if row is None:
                result.append({"deviceId": agent_id, "status": "offline", "autoRun": False, "activeTasks": 0})
                continue
            status = self._status(row, now)
            item: dict[str, Any] = {
                "deviceId": agent_id,
                "status": status,
                "autoRun": row.auto_run,
                "activeTasks": row.active_tasks if status != "offline" else 0,
                "lastSeen": rfc3339(row.last_seen),
                "since": rfc3339(row.since if status == row.status else row.last_seen),
            }
            if row.note:
                item["note"] = row.note
            result.append(item)
        return result

    async def statuses(self, agent_ids: list[str]) -> dict[str, str]:
        return {p["deviceId"]: p["status"] for p in await self.get(agent_ids)}

    async def _visible(self, caller: Caller, names: list[str] | None) -> list[str]:
        if names is None:
            return await self._directory.visible_ids(caller)
        ids = []
        for name in names:
            try:
                agent_id = await self._directory.resolve(caller, str(name))
            except ExtError:
                continue
            if agent_id is not None:
                ids.append(agent_id)
        return ids

    async def _named(self, caller: Caller, names: list[str] | None) -> list[dict[str, Any]]:
        found = await self.get(await self._visible(caller, names))
        labels = await self._directory.names([p["deviceId"] for p in found])
        return [{**p, "deviceName": labels[p["deviceId"]]} for p in found]

    async def _heartbeat(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        fields = {k: params[k] for k in ("note", "autoRun", "activeTasks") if k in params}
        return await self.heartbeat(caller.agent_id, str(params.get("status", "online")), **fields)

    async def _get(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        return {"presence": await self._named(caller, list(params.get("devices", [])))}

    async def _watch(self, caller: Caller, params: dict[str, Any]) -> AsyncIterator[Event]:
        names = params.get("devices")
        if isinstance(names, str):
            names = names.split(",")

        async def events() -> AsyncIterator[Event]:
            seen: dict[str, str] = {}
            while True:
                # shortcut: polls the table every watch_interval; a notifier would cut latency on a busy hub.
                for item in await self._named(caller, names):
                    if seen.get(item["deviceId"]) != item["status"]:
                        seen[item["deviceId"]] = item["status"]
                        yield Event("presence", item)
                await anyio.sleep(self._watch_interval)

        return events()

    def extension(self) -> Extension:
        return Extension(
            uri=URI,
            description="Online status of devices reachable through this hub",
            params={
                "heartbeatSeconds": self.heartbeat_seconds,
                "offlineAfterMissed": self.offline_after_missed,
            },
            methods=[
                Method("presence/Heartbeat", self._heartbeat, scope=SELF),
                Method("presence/Get", self._get, scope=DIRECTORY_READ),
                Method("presence/Watch", self._watch, scope=DIRECTORY_READ, stream=True),
            ],
        )
