"""approval extension: risky work waits in input-required until a human with `approve` decides."""

from __future__ import annotations

import contextlib
import time
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from a2a.types import Message, Part, Role, TaskState, TaskStatus
from google.protobuf.json_format import MessageToDict
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from a2a_protocol.auth.scopes import APPROVE, TASKS_READ
from a2a_protocol.ext.directory import next_token, page_bounds, rfc3339
from a2a_protocol.ext.inbox import Inbox
from a2a_protocol.ext.router import Caller, Extension, ExtError, Method
from a2a_protocol.server.sql import approvals, audit
from a2a_protocol.server.sql import session_members as context_participants

URI = "https://github.com/MAJIIDMN/a2a-protocol/ext/approval/v1"


class Approvals:
    def __init__(self, engine: AsyncEngine, inbox: Inbox, default_expiry_seconds: int = 86400) -> None:
        self._engine = engine
        self._inbox = inbox
        self.default_expiry_seconds = default_expiry_seconds
        inbox.status_observers.append(self._observe)

    async def _observe(
        self, agent_id: str, sender: str, task_id: str, context_id: str, status: TaskStatus
    ) -> None:
        if status.state != TaskState.TASK_STATE_INPUT_REQUIRED or "approval" not in status.message.metadata:
            return
        request = dict(MessageToDict(status.message.metadata)["approval"])
        request_id = str(request.get("requestId") or f"{task_id}:{time.time_ns()}")
        expires_at = time.time() + self.default_expiry_seconds
        if "expiresAt" in request:
            with contextlib.suppress(ValueError):
                expires_at = datetime.fromisoformat(
                    str(request["expiresAt"]).replace("Z", "+00:00")
                ).timestamp()
        # The working agent cannot name itself or other agents as approvers; phase 1 has `owner` only.
        request.update(
            requestId=request_id, requestedBy=agent_id, approvers=["owner"], expiresAt=rfc3339(expires_at)
        )
        try:
            async with self._engine.begin() as conn:
                await conn.execute(
                    approvals.insert().values(
                        request_id=request_id,
                        task_id=task_id,
                        context_id=context_id,
                        agent_id=agent_id,
                        sender=sender,
                        request=request,
                        state="pending",
                        created_at=time.time(),
                        expires_at=expires_at,
                    )
                )
        except IntegrityError:
            pass  # the agent re-sent the same request

    def _view(self, row: Any) -> dict[str, Any]:
        view = {**row.request, "taskId": row.task_id, "contextId": row.context_id, "state": row.state}
        if row.decision:
            view["decision"] = row.decision
        return view

    async def _list(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        size, offset = page_bounds(params)
        await self.sweep()
        query = sa.select(approvals).order_by(approvals.c.created_at, approvals.c.request_id)
        state = params.get("state")
        if state in ("pending", "expired"):
            query = query.where(approvals.c.state == state)
        elif state == "decided":
            query = query.where(approvals.c.state.in_(["approved", "rejected"]))
        if not caller.has(APPROVE):
            mine = sa.select(context_participants.c.context_id).where(
                context_participants.c.agent_id == caller.agent_id
            )
            query = query.where(approvals.c.context_id.in_(mine))
        async with self._engine.connect() as conn:
            rows = (await conn.execute(query.offset(offset).limit(size))).all()
        result: dict[str, Any] = {"requests": [self._view(r) for r in rows]}
        token = next_token(offset, size, len(rows))
        if token:
            result["nextPageToken"] = token
        return result

    async def _decide(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        decision = params.get("decision")
        if decision not in ("approve", "reject"):
            raise ExtError(-32602, 400, "decision must be approve or reject")
        await self.sweep()
        request_id = str(params.get("requestId", ""))
        note = str(params.get("note", ""))[:2000]
        now = time.time()
        record = {
            "requestId": request_id,
            "decision": decision,
            "decidedBy": caller.agent_id,
            "decidedAt": rfc3339(now),
        }
        if note:
            record["note"] = note
        async with self._engine.begin() as conn:
            row = (await conn.execute(approvals.select().where(approvals.c.request_id == request_id))).first()
            if row is None:
                raise ExtError(4140, 404, "approval request not found")
            if row.agent_id == caller.agent_id:
                raise ExtError(4142, 403, "an agent cannot approve its own request")
            updated = await conn.execute(
                approvals.update()
                .where(approvals.c.request_id == request_id, approvals.c.state == "pending")
                .values(state="approved" if decision == "approve" else "rejected", decision=record)
            )
            if updated.rowcount == 0:
                raise ExtError(4141, 409, "already decided or expired")
        await audit(
            self._engine, caller.agent_id, caller.token_id, f"approval.{decision}", request_id, record
        )
        if decision == "approve":
            message = Message(
                message_id=f"approval-{request_id}",
                role=Role.ROLE_USER,
                task_id=row.task_id,
                context_id=row.context_id,
                parts=[Part(text=f"Approved: {row.request.get('summary', request_id)}. {note}".strip())],
            )
            message.metadata.update({"approval": record})
            await self._inbox.enqueue(
                row.agent_id,
                "message",
                row.task_id,
                row.context_id,
                caller.agent_id,
                {"message": MessageToDict(message)},
            )
            task = await self._inbox.task(row.sender, row.task_id)
        else:
            status = TaskStatus(
                state=TaskState.TASK_STATE_REJECTED,
                message=Message(
                    message_id=f"approval-{request_id}",
                    role=Role.ROLE_AGENT,
                    parts=[Part(text=note or "Rejected")],
                ),
            )
            status.message.metadata.update({"approval": record})
            task = await self._inbox.apply_status(row.sender, row.task_id, row.context_id, status)
        return dict(MessageToDict(task)) if task is not None else {}

    async def sweep(self, now: float | None = None) -> int:
        """Ends tasks whose approval expired as canceled."""
        now = now or time.time()
        async with self._engine.begin() as conn:
            rows = (
                await conn.execute(
                    approvals.select().where(approvals.c.state == "pending", approvals.c.expires_at < now)
                )
            ).all()
            for row in rows:
                await conn.execute(
                    approvals.update()
                    .where(approvals.c.request_id == row.request_id)
                    .values(state="expired", decision={"requestId": row.request_id, "decision": "expired"})
                )
        for row in rows:
            status = TaskStatus(state=TaskState.TASK_STATE_CANCELED)
            status.message.metadata.update({"approval": {"requestId": row.request_id, "decision": "expired"}})
            status.message.role = Role.ROLE_AGENT
            status.message.message_id = f"approval-expired-{row.request_id}"
            status.message.parts.append(Part(text="Approval expired"))
            with contextlib.suppress(ExtError):  # the task already ended another way
                await self._inbox.apply_status(row.sender, row.task_id, row.context_id, status)
        return len(rows)

    def extension(self) -> Extension:
        return Extension(
            uri=URI,
            description="Pauses risky tasks until an authorized human approves",
            params={"defaultExpirySeconds": self.default_expiry_seconds},
            methods=[
                Method("approval/List", self._list, scope=TASKS_READ),
                Method("approval/Decide", self._decide, scope=APPROVE),
            ],
        )
