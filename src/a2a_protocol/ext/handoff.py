"""handoff extension: move ownership of a contextId to another agent, with a summary and snapshot."""

from __future__ import annotations

import time
import uuid
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from a2a_protocol.auth.scopes import TASKS_READ, TASKS_SEND
from a2a_protocol.ext.directory import Directory, rfc3339
from a2a_protocol.ext.inbox import Inbox
from a2a_protocol.ext.router import Caller, Extension, ExtError, Method
from a2a_protocol.ext.snapshots import Snapshots
from a2a_protocol.server.sql import (
    add_participants,
    context_owners,
    context_participants,
    handoff_offers,
    owner_of,
)

URI = "https://github.com/MAJIIDMN/a2a-protocol/ext/handoff/v1"


class Handoffs:
    def __init__(
        self,
        engine: AsyncEngine,
        directory: Directory,
        inbox: Inbox,
        snapshots: Snapshots,
        offer_expiry_seconds: int = 86400,
    ) -> None:
        self._engine = engine
        self._directory = directory
        self._inbox = inbox
        self._snapshots = snapshots
        self.offer_expiry_seconds = offer_expiry_seconds

    async def _event(
        self, agent_id: str, sender: str, context_id: str, kind: str, data: dict[str, Any]
    ) -> None:
        await self._inbox.enqueue(
            agent_id, "event", "", context_id, sender, {"event": {"type": kind, "data": data}}
        )

    async def _offer(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        await self.sweep()
        context_id = str(params.get("contextId", ""))
        if await owner_of(self._engine, context_id) != caller.agent_id:
            raise ExtError(4200, 403, "caller is not the context owner")
        target = await self._directory.resolve_visible(caller, str(params.get("to", "")))
        if target == caller.agent_id:
            raise ExtError(-32602, 400, "cannot hand a context to its owner")
        latest = await self._snapshots.latest_version(context_id)
        if latest is None or params.get("snapshotVersion") != latest:
            raise ExtError(4201, 409, "snapshotVersion is not the latest", {"latestVersion": latest})
        offer_id, expires = uuid.uuid4().hex, time.time() + self.offer_expiry_seconds
        summary, note = str(params.get("summary", ""))[:20000], params.get("note")
        async with self._engine.begin() as conn:
            pending = await conn.execute(
                sa.select(handoff_offers.c.offer_id).where(
                    handoff_offers.c.context_id == context_id, handoff_offers.c.state == "pending"
                )
            )
            if pending.first() is not None:
                raise ExtError(4202, 409, "an offer is already pending for this context")
            await conn.execute(
                handoff_offers.insert().values(
                    offer_id=offer_id,
                    context_id=context_id,
                    from_agent=caller.agent_id,
                    to_agent=target,
                    summary=summary,
                    snapshot_version=latest,
                    note=str(note) if note else None,
                    state="pending",
                    expires_at=expires,
                )
            )
        await self._event(
            target,
            caller.agent_id,
            context_id,
            "handoff.offered",
            {
                "offerId": offer_id,
                "contextId": context_id,
                "from": caller.agent_id,
                "summary": summary,
                "snapshotVersion": latest,
                "note": note,
                "expiresAt": rfc3339(expires),
            },
        )
        return {"offerId": offer_id, "expiresAt": rfc3339(expires)}

    async def _respond(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        await self.sweep()
        decision = params.get("decision")
        if decision not in ("accept", "decline"):
            raise ExtError(-32602, 400, "decision must be accept or decline")
        offer_id = str(params.get("offerId", ""))
        async with self._engine.begin() as conn:
            row = (
                await conn.execute(
                    handoff_offers.select().where(
                        handoff_offers.c.offer_id == offer_id,
                        handoff_offers.c.to_agent == caller.agent_id,
                        handoff_offers.c.state == "pending",
                    )
                )
            ).first()
            if row is None:
                raise ExtError(4203, 404, "offer not found")
            await conn.execute(
                handoff_offers.update()
                .where(handoff_offers.c.offer_id == offer_id)
                .values(state="accepted" if decision == "accept" else "declined")
            )
            if decision == "accept":
                await conn.execute(
                    context_owners.update()
                    .where(context_owners.c.context_id == row.context_id)
                    .values(owner=caller.agent_id)
                )
        data = {"offerId": offer_id, "contextId": row.context_id, "note": params.get("note")}
        if decision == "decline":
            await self._event(row.from_agent, caller.agent_id, row.context_id, "handoff.declined", data)
            return {"contextId": row.context_id, "owner": row.from_agent}
        await add_participants(self._engine, row.context_id, [caller.agent_id])
        async with self._engine.begin() as conn:
            for agent_id, role in ((caller.agent_id, "owner"), (row.from_agent, "read-only")):
                await conn.execute(
                    context_participants.update()
                    .where(
                        context_participants.c.context_id == row.context_id,
                        context_participants.c.agent_id == agent_id,
                    )
                    .values(role=role)
                )
        data["owner"] = caller.agent_id
        for agent_id in (row.from_agent, caller.agent_id):
            await self._event(agent_id, caller.agent_id, row.context_id, "handoff.completed", data)
        return {"contextId": row.context_id, "owner": caller.agent_id}

    async def _get(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        await self.sweep()
        context_id = str(params.get("contextId", ""))
        query = sa.select(context_participants.c.agent_id, context_participants.c.role).where(
            context_participants.c.context_id == context_id
        )
        async with self._engine.connect() as conn:
            members = (await conn.execute(query)).all()
            offer = (
                await conn.execute(
                    handoff_offers.select().where(
                        handoff_offers.c.context_id == context_id, handoff_offers.c.state == "pending"
                    )
                )
            ).first()
        if caller.agent_id not in {m.agent_id for m in members}:
            raise ExtError(4203, 404, "context not found")
        owner = await owner_of(self._engine, context_id)
        result: dict[str, Any] = {
            "contextId": context_id,
            "owner": owner,
            "participants": [
                {"agentId": m.agent_id, "role": "owner" if m.agent_id == owner else m.role} for m in members
            ],
        }
        if offer is not None:
            result["pendingOffer"] = {
                "offerId": offer.offer_id,
                "to": offer.to_agent,
                "expiresAt": rfc3339(offer.expires_at),
            }
        return result

    async def sweep(self, now: float | None = None) -> int:
        now = now or time.time()
        async with self._engine.begin() as conn:
            rows = (
                await conn.execute(
                    handoff_offers.select().where(
                        handoff_offers.c.state == "pending", handoff_offers.c.expires_at < now
                    )
                )
            ).all()
            if rows:
                await conn.execute(
                    handoff_offers.update()
                    .where(handoff_offers.c.offer_id.in_([r.offer_id for r in rows]))
                    .values(state="expired")
                )
        for row in rows:
            data = {"offerId": row.offer_id, "contextId": row.context_id}
            await self._event(row.from_agent, row.from_agent, row.context_id, "handoff.expired", data)
        return len(rows)

    def extension(self) -> Extension:
        return Extension(
            uri=URI,
            description="Transfer ownership of a contextId with a summary and snapshot",
            params={"offerExpirySeconds": self.offer_expiry_seconds},
            methods=[
                Method("handoff/Offer", self._offer, scope=TASKS_SEND),
                Method("handoff/Respond", self._respond, scope=TASKS_SEND),
                Method("handoff/Get", self._get, scope=TASKS_READ),
            ],
        )
