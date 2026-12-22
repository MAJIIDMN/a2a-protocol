"""approval extension: risky work waits in input-required until another device of the same owner decides,
or a grant the owner made lets the action through."""

from __future__ import annotations

import contextlib
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa
from a2a.types import Message, Part, Role, TaskState, TaskStatus
from google.protobuf.json_format import MessageToDict
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from a2a_protocol.auth.scopes import TASKS_READ, TASKS_SEND
from a2a_protocol.ext.device import new_id
from a2a_protocol.ext.directory import next_token, page_bounds, rfc3339
from a2a_protocol.ext.inbox import Inbox
from a2a_protocol.ext.router import Caller, Extension, ExtError, Method
from a2a_protocol.server.sql import approvals, audit, audit_log, devices, grants, is_participant

if TYPE_CHECKING:
    from a2a_protocol.ext.directory import Directory
    from a2a_protocol.ext.session import Sessions

URI = "https://github.com/MAJIIDMN/a2a-protocol/ext/approval/v1"
DAY = 86400


def not_found() -> ExtError:
    return ExtError(4140, 404, "approval request or grant not found")


class Approvals:
    def __init__(
        self,
        engine: AsyncEngine,
        inbox: Inbox,
        directory: Directory,
        sessions: Sessions,
        default_expiry_seconds: int = DAY,
        suggest_grant_after: int = 5,
    ) -> None:
        self._engine = engine
        self._inbox = inbox
        self._directory = directory
        self._sessions = sessions
        self.default_expiry_seconds = default_expiry_seconds
        self.suggest_grant_after = suggest_grant_after
        self.request_observers: list[Callable[[str, dict[str, Any]], Awaitable[None]]] = []
        """Called with the device and the request when a request waits for a human (push uses it)."""
        inbox.status_observers.append(self._observe)

    async def _owner(self, device_id: str) -> str | None:
        async with self._engine.connect() as conn:
            owner = await conn.execute(sa.select(devices.c.owner_id).where(devices.c.device_id == device_id))
            return owner.scalar()

    def _owned_devices(self, owner_id: str | None) -> Any:
        return sa.select(devices.c.device_id).where(devices.c.owner_id == owner_id)

    # Requests.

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
        # The working device cannot pick who approves: only its owner's other devices can.
        request.pop("approvers", None)
        request.update(requestId=request_id, requestedBy=agent_id, expiresAt=rfc3339(expires_at))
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
            return  # the device re-sent the same request
        grant = await self._live_grant(context_id, agent_id, str(request.get("action", "")))
        if grant is not None:
            await self._settle(request_id, "approve", grant.grant_id, "", f"auto-approved ({grant.grant_id})")
            async with self._engine.begin() as conn:
                await conn.execute(
                    grants.update()
                    .where(grants.c.grant_id == grant.grant_id)
                    .values(uses=grants.c.uses + 1, last_used_at=time.time())
                )
            await audit(
                self._engine, grant.grant_id, "", "approval.grant.used", grant.grant_id, {"taskId": task_id}
            )
            return
        view = {
            **request,
            "sessionName": (await self._sessions.names([context_id]))[context_id],
            "requestedByName": (await self._directory.names([agent_id]))[agent_id],
        }
        for observer in self.request_observers:
            await observer(agent_id, view)

    async def _view(self, row: Any) -> dict[str, Any]:
        view = {**row.request, "taskId": row.task_id, "contextId": row.context_id, "state": row.state}
        view["sessionName"] = (await self._sessions.names([row.context_id]))[row.context_id]
        view["requestedByName"] = (await self._directory.names([row.agent_id]))[row.agent_id]
        if row.decision:
            view["decision"] = row.decision
        return view

    async def _list(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        size, offset = page_bounds(params)
        await self.sweep()
        mine = self._owned_devices(await self._owner(caller.agent_id))
        query = (
            sa.select(approvals)
            .where(approvals.c.agent_id.in_(mine))
            .order_by(approvals.c.created_at, approvals.c.request_id)
        )
        state = params.get("state")
        if state in ("pending", "expired"):
            query = query.where(approvals.c.state == state)
        elif state == "decided":
            query = query.where(approvals.c.state.in_(["approved", "rejected"]))
        if params.get("session"):
            query = query.where(
                approvals.c.context_id == await self._sessions.resolve(caller, params["session"])
            )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(query.offset(offset).limit(size))).all()
        result: dict[str, Any] = {
            "requests": [await self._view(r) for r in rows],
            "suggestions": await self._suggestions(mine),
        }
        token = next_token(offset, size, len(rows))
        if token:
            result["nextPageToken"] = token
        return result

    async def _suggestions(self, mine: Any) -> list[dict[str, Any]]:
        # shortcut: counts in Python over every approved request of the owner; move to SQL past ~10k rows.
        async with self._engine.connect() as conn:
            rows = (
                await conn.execute(
                    sa.select(
                        approvals.c.context_id,
                        approvals.c.agent_id,
                        approvals.c.request,
                        approvals.c.decision,
                    ).where(approvals.c.agent_id.in_(mine), approvals.c.state == "approved")
                )
            ).all()
        by_human = Counter(
            (r.context_id, r.agent_id, str(r.request.get("action", "")))
            for r in rows
            if not str((r.decision or {}).get("decidedBy", "")).startswith("grt_")
        )
        found = []
        for (session_id, device_id, action), count in sorted(by_human.items()):
            if (
                count >= self.suggest_grant_after
                and await self._live_grant(session_id, device_id, action) is None
            ):
                found.append(
                    {
                        "sessionId": session_id,
                        "deviceId": device_id,
                        "deviceName": (await self._directory.names([device_id]))[device_id],
                        "action": action,
                        "approvedCount": count,
                    }
                )
        return found

    async def _decide(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        decision = params.get("decision")
        if decision not in ("approve", "reject"):
            raise ExtError(-32602, 400, "decision must be approve or reject")
        await self.sweep()
        request_id = str(params.get("requestId", ""))
        async with self._engine.connect() as conn:
            row = (await conn.execute(approvals.select().where(approvals.c.request_id == request_id))).first()
        owner = await self._owner(caller.agent_id)
        if row is None:
            raise not_found()
        if owner is None or owner != await self._owner(row.agent_id) or row.agent_id == caller.agent_id:
            raise ExtError(4142, 403, "only another device of the same owner can decide this request")
        return await self._settle(
            request_id, decision, caller.agent_id, caller.token_id, str(params.get("note", ""))[:2000]
        )

    async def _settle(
        self, request_id: str, decision: str, by: str, token_id: str, note: str
    ) -> dict[str, Any]:
        """Records the decision once, then wakes the working device or ends the task."""
        record = {
            "requestId": request_id,
            "decision": decision,
            "decidedBy": by,
            "decidedAt": rfc3339(time.time()),
        }
        if note:
            record["note"] = note
        async with self._engine.begin() as conn:
            updated = await conn.execute(
                approvals.update()
                .where(approvals.c.request_id == request_id, approvals.c.state == "pending")
                .values(state="approved" if decision == "approve" else "rejected", decision=record)
            )
            if updated.rowcount == 0:
                raise ExtError(4141, 409, "already decided or expired")
            row = (await conn.execute(approvals.select().where(approvals.c.request_id == request_id))).one()
        await audit(self._engine, by, token_id, f"approval.{decision}", request_id, record)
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
                row.agent_id, "message", row.task_id, row.context_id, by, {"message": MessageToDict(message)}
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

    # Grants.

    async def _live_grant(self, session_id: str, device_id: str, action: str) -> Any:
        now = time.time()
        async with self._engine.connect() as conn:
            return (
                await conn.execute(
                    grants.select().where(
                        grants.c.session_id == session_id,
                        grants.c.agent_id == device_id,
                        grants.c.action == action,
                        grants.c.revoked_at.is_(None),
                        sa.or_(grants.c.expires_at.is_(None), grants.c.expires_at > now),
                    )
                )
            ).first()

    async def _grant_view(self, row: Any) -> dict[str, Any]:
        now = time.time()
        names = await self._directory.names(
            [d for d in (row.agent_id, row.granted_by, row.revoked_by) if d is not None]
        )
        state = (
            "revoked"
            if row.revoked_at
            else "expired"
            if row.expires_at and row.expires_at <= now
            else "active"
        )
        return {
            "grantId": row.grant_id,
            "sessionId": row.session_id,
            "sessionName": (await self._sessions.names([row.session_id]))[row.session_id],
            "deviceId": row.agent_id,
            "deviceName": names[row.agent_id],
            "action": row.action,
            "grantedBy": row.granted_by,
            "grantedByName": names[row.granted_by],
            "grantedAt": rfc3339(row.granted_at),
            "expiresAt": rfc3339(row.expires_at) if row.expires_at else None,
            "expiresSoon": state == "active" and row.expires_at is not None and row.expires_at - now < DAY,
            "uses": row.uses,
            "lastUsedAt": rfc3339(row.last_used_at) if row.last_used_at else None,
            "state": state,
            "revokedBy": row.revoked_by,
            "revokedAt": rfc3339(row.revoked_at) if row.revoked_at else None,
        }

    async def _grant(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        session_id = await self._sessions.resolve(caller, params.get("session"))
        device_id = await self._directory.resolve(caller, str(params.get("device", "")))
        action = str(params.get("action", "")).strip()
        if not action or len(action) > 200:
            raise ExtError(-32602, 400, "action is required")
        owner = await self._owner(caller.agent_id)
        if device_id is None or device_id == caller.agent_id or owner != await self._owner(device_id):
            raise ExtError(4143, 403, "you can grant only to another device of your owner")
        if not await is_participant(self._engine, session_id, device_id):
            raise ExtError(4144, 400, "the device is not a member of the session")
        expires_at = None
        if params.get("expiresInSeconds") is not None:
            seconds = int(params["expiresInSeconds"])
            if seconds <= 0:
                raise ExtError(4144, 400, "expiry must be in the future")
            expires_at = time.time() + seconds
        live = await self._live_grant(session_id, device_id, action)
        async with self._engine.begin() as conn:
            if live is not None:
                grant_id = live.grant_id
                if expires_at is not None:
                    await conn.execute(
                        grants.update().where(grants.c.grant_id == grant_id).values(expires_at=expires_at)
                    )
            else:
                grant_id = new_id("grt_")
                await conn.execute(
                    grants.insert().values(
                        grant_id=grant_id,
                        session_id=session_id,
                        agent_id=device_id,
                        action=action,
                        owner_id=owner,
                        granted_by=caller.agent_id,
                        granted_at=time.time(),
                        expires_at=expires_at,
                        uses=0,
                    )
                )
            row = (await conn.execute(grants.select().where(grants.c.grant_id == grant_id))).one()
        if live is None:
            await audit(
                self._engine, caller.agent_id, caller.token_id, "approval.grant.created", grant_id, {}
            )
        return await self._grant_view(row)

    async def _revoke_grant(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        grant_id = str(params.get("grantId", ""))
        owner = await self._owner(caller.agent_id)
        async with self._engine.begin() as conn:
            row = (await conn.execute(grants.select().where(grants.c.grant_id == grant_id))).first()
            if row is None or row.owner_id != owner:
                raise not_found()
            if row.revoked_at is None:
                await conn.execute(
                    grants.update()
                    .where(grants.c.grant_id == grant_id)
                    .values(revoked_by=caller.agent_id, revoked_at=time.time())
                )
            row = (await conn.execute(grants.select().where(grants.c.grant_id == grant_id))).one()
        await audit(self._engine, caller.agent_id, caller.token_id, "approval.grant.revoked", grant_id, {})
        return await self._grant_view(row)

    async def _grants(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        query = sa.select(grants).where(grants.c.owner_id == await self._owner(caller.agent_id))
        if params.get("session"):
            query = query.where(
                grants.c.session_id == await self._sessions.resolve(caller, params["session"])
            )
        if params.get("device"):
            query = query.where(
                grants.c.agent_id == await self._directory.resolve(caller, str(params["device"]))
            )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(query.order_by(grants.c.granted_at))).all()
        views = [await self._grant_view(r) for r in rows]
        if params.get("state"):
            views = [v for v in views if v["state"] == params["state"]]
        result: dict[str, Any] = {"grants": views, "history": []}
        if params.get("history"):
            result["history"] = await self._history(rows)
        return result

    async def _history(self, rows: Sequence[Any]) -> list[dict[str, Any]]:
        ids = [r.grant_id for r in rows]
        async with self._engine.connect() as conn:
            logged = (
                await conn.execute(
                    sa.select(audit_log).where(
                        audit_log.c.target.in_(ids), audit_log.c.action.like("approval.grant.%")
                    )
                )
            ).all()
        history = [
            {"grantId": e.target, "event": e.action.rsplit(".", 1)[1], "by": e.actor, "at": e.ts, **e.details}
            for e in logged
        ]
        now = time.time()
        history += [
            {"grantId": r.grant_id, "event": "expired", "by": r.grant_id, "at": r.expires_at}
            for r in rows
            if r.expires_at and r.expires_at <= now and not r.revoked_at
        ]
        history.sort(key=lambda e: e["at"])
        return [{**e, "at": rfc3339(e["at"])} for e in history]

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
            description="Pauses risky tasks until the device's owner approves",
            params={
                "defaultExpirySeconds": self.default_expiry_seconds,
                "suggestGrantAfter": self.suggest_grant_after,
            },
            methods=[
                Method("approval/List", self._list, scope=TASKS_READ),
                Method("approval/Decide", self._decide, scope=TASKS_SEND),
                Method("approval/Grant", self._grant, scope=TASKS_SEND),
                Method("approval/RevokeGrant", self._revoke_grant, scope=TASKS_SEND),
                Method("approval/Grants", self._grants, scope=TASKS_READ),
            ],
        )
