"""context-snapshot extension: versioned working state per contextId, with optimistic locking."""

from __future__ import annotations

import re
import time
from typing import Any

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from a2a_protocol.auth.scopes import TASKS_READ, TASKS_SEND
from a2a_protocol.ext.directory import next_token, page_bounds, rfc3339
from a2a_protocol.ext.inbox import Inbox
from a2a_protocol.ext.router import Caller, Extension, ExtError, Method
from a2a_protocol.server.sql import session_members as context_participants
from a2a_protocol.server.sql import snapshots

URI = "https://github.com/MAJIIDMN/a2a-protocol/ext/context-snapshot/v1"
MEDIA_TYPE = "application/vnd.a2a.context-snapshot+markdown"
REASONS = frozenset({"session-end", "handoff", "manual", "import"})
SECRET_PATTERNS = [
    re.compile(p)
    for p in (
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
        r"\bAKIA[0-9A-Z]{16}\b",
        r"\bgh[pousr]_[A-Za-z0-9]{30,}",
        r"\bgithub_pat_[A-Za-z0-9_]{30,}",
        r"\bglpat-[A-Za-z0-9_-]{20,}",
        r"\bsk-ant-[A-Za-z0-9_-]{20,}",
        r"\bsk-[A-Za-z0-9]{32,}",
        r"\bxox[abprs]-[A-Za-z0-9-]{10,}",
        r"\bAIza[0-9A-Za-z_-]{35}\b",
        r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}",
    )
]


def find_secret(text: str) -> str | None:
    """The first secret-looking pattern found, for the rejection message; never the match itself."""
    for pattern in SECRET_PATTERNS:
        if pattern.search(text):
            return pattern.pattern
    return None


class Snapshots:
    def __init__(
        self, engine: AsyncEngine, inbox: Inbox, max_bytes: int = 262144, history_limit: int = 50
    ) -> None:
        self._engine = engine
        self._inbox = inbox
        self.max_bytes = max_bytes
        self.history_limit = history_limit

    async def _participants(self, context_id: str) -> dict[str, str]:
        query = sa.select(context_participants.c.agent_id, context_participants.c.role).where(
            context_participants.c.context_id == context_id
        )
        async with self._engine.connect() as conn:
            return {row.agent_id: row.role for row in (await conn.execute(query)).all()}

    async def latest_version(self, context_id: str) -> int | None:
        query = sa.select(sa.func.max(snapshots.c.version)).where(snapshots.c.context_id == context_id)
        async with self._engine.connect() as conn:
            return (await conn.execute(query)).scalar()

    async def save(
        self, author: str, context_id: str, parent: int | None, markdown: str, reason: str, title: str | None
    ) -> dict[str, Any]:
        if reason not in REASONS:
            raise ExtError(-32602, 400, f"reason must be one of {sorted(REASONS)}")
        if len(markdown.encode()) > self.max_bytes:
            raise ExtError(4162, 413, f"snapshot larger than {self.max_bytes} bytes")
        if (pattern := find_secret(markdown)) is not None:
            raise ExtError(4163, 422, "possible secret in the snapshot", {"pattern": pattern})
        members = await self._participants(context_id)
        if author not in members:
            raise ExtError(4160, 404, "context not found")
        latest = await self.latest_version(context_id)
        if parent != latest:
            raise ExtError(4161, 409, "parentVersion is stale", {"latestVersion": latest})
        version = (latest or 0) + 1
        now = time.time()
        try:
            async with self._engine.begin() as conn:
                await conn.execute(
                    snapshots.insert().values(
                        context_id=context_id,
                        version=version,
                        author=author,
                        created_at=now,
                        reason=reason,
                        title=(title or None) and title[:200],
                        markdown=markdown,
                    )
                )
        except IntegrityError as e:
            raise ExtError(4161, 409, "parentVersion is stale", {"latestVersion": version}) from e
        data = {"contextId": context_id, "version": version, "author": author}
        for agent_id in members:
            if agent_id != author:
                await self._inbox.enqueue(
                    agent_id,
                    "event",
                    "",
                    context_id,
                    author,
                    {"event": {"type": "context.snapshot.created", "data": data}},
                )
        return await self.get(context_id, version)

    async def get(self, context_id: str, version: int) -> dict[str, Any]:
        query = snapshots.select().where(snapshots.c.context_id == context_id, snapshots.c.version == version)
        async with self._engine.connect() as conn:
            row = (await conn.execute(query)).first()
        if row is None:
            raise ExtError(4160, 404, "no snapshot")
        return _artifact(row)

    async def _check_reader(self, caller: Caller, context_id: str) -> None:
        if caller.agent_id not in await self._participants(context_id):
            raise ExtError(4160, 404, "no snapshot")

    async def _snapshot(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        parent = params.get("parentVersion")
        return await self.save(
            caller.agent_id,
            str(params.get("contextId", "")),
            _version(parent, "parentVersion") if parent is not None else None,
            str(params.get("markdown", "")),
            str(params.get("reason", "manual")),
            params.get("title"),
        )

    async def _latest(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        context_id = params.get("contextId")
        if context_id is None and params.get("title"):
            mine = sa.select(context_participants.c.context_id).where(
                context_participants.c.agent_id == caller.agent_id
            )
            query = (
                sa.select(snapshots.c.context_id)
                .where(snapshots.c.title == str(params["title"]), snapshots.c.context_id.in_(mine))
                .order_by(snapshots.c.created_at.desc())
                .limit(1)
            )
            async with self._engine.connect() as conn:
                context_id = (await conn.execute(query)).scalar()
        if context_id is None:
            raise ExtError(4160, 404, "no snapshot")
        await self._check_reader(caller, str(context_id))
        latest = await self.latest_version(str(context_id))
        if latest is None:
            raise ExtError(4160, 404, "no snapshot")
        return await self.get(str(context_id), latest)

    async def _history(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        context_id = str(params.get("contextId", ""))
        await self._check_reader(caller, context_id)
        size, offset = page_bounds({"pageSize": self.history_limit, **params})
        query = (
            snapshots.select()
            .where(snapshots.c.context_id == context_id)
            .order_by(snapshots.c.version.desc())
            .offset(offset)
            .limit(size)
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(query)).all()
        result: dict[str, Any] = {"snapshots": [_artifact(r)["metadata"]["contextSnapshot"] for r in rows]}
        if token := next_token(offset, size, len(rows)):
            result["nextPageToken"] = token
        return result

    async def _get(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        context_id = str(params.get("contextId", ""))
        await self._check_reader(caller, context_id)
        return await self.get(context_id, _version(params.get("version", 0), "version"))

    def extension(self) -> Extension:
        return Extension(
            uri=URI,
            description="Versioned working-state snapshots per contextId",
            params={"maxSnapshotBytes": self.max_bytes, "historyLimit": self.history_limit},
            methods=[
                Method("context/Snapshot", self._snapshot, scope=TASKS_SEND),
                Method("context/Latest", self._latest, scope=TASKS_READ),
                Method("context/History", self._history, scope=TASKS_READ),
                Method("context/Get", self._get, scope=TASKS_READ),
            ],
        )


def _artifact(row: Any) -> dict[str, Any]:
    meta: dict[str, Any] = {
        "contextId": row.context_id,
        "version": row.version,
        "parentVersion": row.version - 1 if row.version > 1 else None,
        "author": row.author,
        "createdAt": rfc3339(row.created_at),
        "reason": row.reason,
        "mediaType": MEDIA_TYPE,
    }
    if row.title:
        meta["title"] = row.title
    return {
        "artifactId": f"snap-{row.context_id}-v{row.version}",
        "name": f"context snapshot v{row.version}",
        "parts": [{"text": row.markdown, "mediaType": "text/markdown"}],
        "metadata": {"contextSnapshot": meta},
    }


def _version(value: Any, name: str) -> int:
    if isinstance(value, bool):
        raise ExtError(-32602, 400, f"{name} must be a whole number")
    try:
        return int(value)
    except (TypeError, ValueError) as e:
        raise ExtError(-32602, 400, f"{name} must be a whole number") from e
