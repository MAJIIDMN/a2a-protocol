"""groups extension: named sets of agents, used for visibility and fan-out messages."""

from __future__ import annotations

import uuid
from typing import Any

import sqlalchemy as sa
from a2a.types import Message, Role, TaskState
from google.protobuf.json_format import ParseDict, ParseError
from sqlalchemy.ext.asyncio import AsyncEngine

from a2a_protocol.auth.scopes import ADMIN, DIRECTORY_READ, TASKS_SEND
from a2a_protocol.ext.directory import Directory
from a2a_protocol.ext.inbox import Inbox
from a2a_protocol.ext.router import Caller, Extension, ExtError, Method
from a2a_protocol.server.sql import group_members, group_sends, groups

URI = "https://github.com/MAJIIDMN/a2a-protocol/ext/groups/v1"


def _not_found() -> ExtError:
    return ExtError(4240, 404, "group not found")


class Groups:
    def __init__(
        self, engine: AsyncEngine, directory: Directory, inbox: Inbox, max_fan_out: int = 50
    ) -> None:
        self._engine = engine
        self._directory = directory
        self._inbox = inbox
        self.max_fan_out = max_fan_out

    async def describe(self, group_id: str) -> dict[str, Any] | None:
        async with self._engine.connect() as conn:
            row = (await conn.execute(groups.select().where(groups.c.group_id == group_id))).first()
            members = sorted(
                (
                    await conn.execute(
                        sa.select(group_members.c.agent_id).where(group_members.c.group_name == group_id)
                    )
                ).scalars()
            )
        if row is None and not members:
            return None
        return {
            "groupId": group_id,
            "description": row.description if row else "",
            "members": members,
            "sendPolicy": row.send_policy if row else "members",
        }

    async def save(
        self, group_id: str, description: str | None = None, send_policy: str | None = None
    ) -> None:
        if send_policy not in (None, "members", "admins"):
            raise ExtError(-32602, 400, "sendPolicy must be members or admins")
        current = await self.describe(group_id)
        values = {
            "description": description if description is not None else (current or {}).get("description", ""),
            "send_policy": send_policy or (current or {}).get("sendPolicy", "members"),
        }
        async with self._engine.begin() as conn:
            await conn.execute(groups.delete().where(groups.c.group_id == group_id))
            await conn.execute(groups.insert().values(group_id=group_id, **values))

    async def add_members(self, group_id: str, agent_ids: list[str]) -> None:
        async with self._engine.begin() as conn:
            existing = set(
                (
                    await conn.execute(
                        sa.select(group_members.c.agent_id).where(group_members.c.group_name == group_id)
                    )
                ).scalars()
            )
            rows = [{"group_name": group_id, "agent_id": a} for a in set(agent_ids) - existing]
            if rows:
                await conn.execute(group_members.insert(), rows)

    async def remove_members(self, group_id: str, agent_ids: list[str]) -> None:
        async with self._engine.begin() as conn:
            await conn.execute(
                group_members.delete().where(
                    group_members.c.group_name == group_id, group_members.c.agent_id.in_(agent_ids)
                )
            )

    async def _list(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        async with self._engine.connect() as conn:
            names = set((await conn.execute(sa.select(groups.c.group_id))).scalars())
            names |= set((await conn.execute(sa.select(group_members.c.group_name))).scalars())
        mine = await self._directory.groups_of(caller.agent_id)
        visible = sorted(names if caller.has(ADMIN) else names & mine)
        return {"groups": [g for name in visible if (g := await self.describe(name))]}

    async def _visible_group(self, caller: Caller, group_id: str) -> dict[str, Any]:
        group = await self.describe(group_id)
        if group is None or (not caller.has(ADMIN) and caller.agent_id not in group["members"]):
            raise _not_found()
        return group

    async def _send(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        group = await self._visible_group(caller, str(params.get("groupId", "")))
        if group["sendPolicy"] == "admins" and not caller.has(ADMIN):
            raise ExtError(4241, 403, "caller may not send to this group")
        exclude_self = params.get("excludeSelf", True)
        members = [m for m in group["members"] if not (exclude_self and m == caller.agent_id)]
        if len(members) > self.max_fan_out:
            raise ExtError(4242, 413, f"group larger than {self.max_fan_out}")
        try:
            template = ParseDict(params.get("message", {}), Message(), ignore_unknown_fields=True)
        except ParseError as e:
            raise ExtError(-32602, 400, f"invalid message: {e}") from e
        if template.task_id or not template.parts:
            raise ExtError(-32602, 400, "message needs parts and no taskId")
        template.role = Role.ROLE_USER
        group_send_id = uuid.uuid4().hex
        tasks, skipped = [], []
        for agent_id in members:
            if (
                not await self._directory.can_see(caller, agent_id)
                or await self._directory.card(agent_id) is None
            ):
                skipped.append({"agentId": agent_id, "reason": "not reachable"})
                continue
            message = Message()
            message.CopyFrom(template)
            message.message_id = f"{template.message_id or group_send_id}-{agent_id}"
            message.metadata.update({"groups": {"groupSendId": group_send_id, "groupId": group["groupId"]}})
            task = await self._inbox.send_as(caller.agent_id, agent_id, message)
            async with self._engine.begin() as conn:
                await conn.execute(
                    group_sends.insert().values(
                        group_send_id=group_send_id,
                        agent_id=agent_id,
                        task_id=task.id,
                        sender=caller.agent_id,
                        group_id=group["groupId"],
                    )
                )
            tasks.append({"agentId": agent_id, "taskId": task.id})
        return {"groupSendId": group_send_id, "tasks": tasks, "skipped": skipped}

    async def _status(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        query = group_sends.select().where(
            group_sends.c.group_send_id == str(params.get("groupSendId", "")),
            group_sends.c.sender == caller.agent_id,
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(query.order_by(group_sends.c.agent_id))).all()
        if not rows:
            raise _not_found()
        result = []
        for row in rows:
            task = await self._inbox.task(row.sender, row.task_id)
            state = task.status.state if task is not None else 0
            result.append({"agentId": row.agent_id, "taskId": row.task_id, "state": TaskState.Name(state)})
        return {"tasks": result}

    async def _create(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        group_id = str(params.get("groupId", ""))
        if not group_id:
            raise ExtError(-32602, 400, "groupId is required")
        await self.save(group_id, params.get("description"), params.get("sendPolicy"))
        await self.add_members(group_id, [str(m) for m in params.get("members", [])])
        return await self.describe(group_id) or {}

    async def _delete(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        group_id = str(params.get("groupId", ""))
        async with self._engine.begin() as conn:
            await conn.execute(groups.delete().where(groups.c.group_id == group_id))
            await conn.execute(group_members.delete().where(group_members.c.group_name == group_id))
        return {}

    async def _add(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        group_id = str(params.get("groupId", ""))
        await self.add_members(group_id, [str(m) for m in params.get("members", [])])
        return await self.describe(group_id) or {}

    async def _remove(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        group_id = str(params.get("groupId", ""))
        await self.remove_members(group_id, [str(m) for m in params.get("members", [])])
        return await self.describe(group_id) or {"groupId": group_id, "members": []}

    def extension(self) -> Extension:
        return Extension(
            uri=URI,
            description="Named groups of agents and fan-out messaging",
            params={"maxFanOut": self.max_fan_out},
            methods=[
                Method("groups/List", self._list, scope=DIRECTORY_READ),
                Method("groups/Send", self._send, scope=TASKS_SEND),
                Method("groups/Status", self._status, scope=TASKS_SEND),
                Method("groups/Create", self._create, scope=ADMIN),
                Method("groups/Update", self._create, scope=ADMIN),
                Method("groups/Delete", self._delete, scope=ADMIN),
                Method("groups/AddMembers", self._add, scope=ADMIN),
                Method("groups/RemoveMembers", self._remove, scope=ADMIN),
            ],
        )
