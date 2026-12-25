"""inbox extension: the hub hosts devices that have no public URL and queues requests for them."""

from __future__ import annotations

import asyncio
import time
import uuid
from collections import defaultdict
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import anyio
import sqlalchemy as sa
from a2a.auth.user import User
from a2a.helpers.proto_helpers import new_task_from_user_message
from a2a.plugins.base import ServerPlugin
from a2a.plugins.manager import sequential
from a2a.plugins.types import ServerRequest
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.context import ServerCallContext
from a2a.server.events import EventQueue
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import create_jsonrpc_routes
from a2a.server.tasks import TaskStore, TaskUpdater
from a2a.types import (
    AgentCapabilities,
    AgentCard,
    AgentInterface,
    AgentSkill,
    Artifact,
    Message,
    Part,
    Role,
    Task,
    TaskArtifactUpdateEvent,
    TaskState,
    TaskStatus,
    TaskStatusUpdateEvent,
)
from a2a.utils.constants import TERMINAL_TASK_STATES
from google.protobuf.json_format import MessageToDict, ParseDict, ParseError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import BaseRoute, Route

from a2a_protocol.ext.directory import Directory, rfc3339
from a2a_protocol.ext.presence import Presence
from a2a_protocol.ext.router import SELF, Caller, Event, Extension, ExtError, Method, str_list
from a2a_protocol.server.scopes import (
    InsufficientScopeError,
    NotInSessionError,
    ScopePlugin,
    SessionRequiredError,
)
from a2a_protocol.server.sql import inbox_items, is_participant, lead_of, not_archived

URI = "https://github.com/MAJIIDMN/a2a-protocol/ext/inbox/v1"
KINDS = frozenset({"message", "cancel", "event"})
HOSTED_PATH = "/agents/{agent_id}"
# The SDK runs one execute per message, so the executor stops when the agent waits for input too.
STOP_STATES = frozenset(
    {*TERMINAL_TASK_STATES, TaskState.TASK_STATE_INPUT_REQUIRED, TaskState.TASK_STATE_AUTH_REQUIRED}
)

# The SDK keeps an in-memory copy of every task until it ends, and an agent that only acks never
# ends it: after this long with no update the copy is freed, and later updates go to the store.
LIVE_IDLE_SECONDS = 600.0

StatusObserver = Callable[[str, str, str, str, TaskStatus], Awaitable[None]]
"""Called with (agent_id, sender, task_id, context_id, status) after a hosted agent reports a status."""


class _Owner(User):
    """Acts as the sender when the hub writes to a task the sender owns."""

    def __init__(self, agent_id: str) -> None:
        self._agent_id = agent_id

    @property
    def is_authenticated(self) -> bool:
        return True

    @property
    def user_name(self) -> str:
        return self._agent_id


class Inbox:
    def __init__(
        self,
        engine: AsyncEngine,
        directory: Directory,
        task_store: TaskStore,
        presence: Presence | None = None,
        heartbeat_seconds: float = 30,
        max_delivery_attempts: int = 20,
        max_streams: int = 4,
        retention_days: int = 90,
    ) -> None:
        self._engine = self.engine = engine
        self._directory = directory
        self._tasks = task_store
        self._presence = presence
        self.heartbeat_seconds = heartbeat_seconds
        self.max_delivery_attempts = max_delivery_attempts
        self.max_streams = max_streams
        self.retention_days = retention_days
        self.live_idle_seconds = LIVE_IDLE_SECONDS
        # shortcut: wakeups and live task channels live in this process; run one hub worker.
        self._wake: dict[str, anyio.Event] = defaultdict(anyio.Event)
        self._live: dict[str, asyncio.Queue[TaskStatusUpdateEvent | TaskArtifactUpdateEvent]] = {}
        self._handlers: list[DefaultRequestHandler] = []
        self._freeing: set[asyncio.Task[None]] = set()
        self._streams: dict[str, int] = defaultdict(int)
        self.status_observers: list[StatusObserver] = []

    def wake(self, agent_id: str) -> None:
        """Wakes the device's waiting polls and streams."""
        self._wake.pop(agent_id, anyio.Event()).set()

    async def enqueue(
        self,
        agent_id: str,
        kind: str,
        task_id: str,
        context_id: str,
        sender: str,
        payload: dict[str, Any],
        conn: AsyncConnection | None = None,
    ) -> str:
        """Queues an item. With `conn` it joins the caller's transaction, and the caller wakes the
        device after the commit."""
        item_id = uuid.uuid4().hex
        insert = inbox_items.insert().values(
            item_id=item_id,
            agent_id=agent_id,
            kind=kind,
            task_id=task_id,
            context_id=context_id,
            sender=sender,
            payload=payload,
            created_at=time.time(),
            attempts=0,
            state="pending",
        )
        if conn is not None:
            await conn.execute(insert)
            return item_id
        async with self._engine.begin() as own:
            await own.execute(insert)
        self.wake(agent_id)
        return item_id

    async def send_text(
        self, sender: str, target: str, context_id: str, text: str, metadata: dict[str, Any] | None = None
    ) -> str:
        """Queues a text task from `sender` to `target`, as if the sender had sent it, for messages the
        hub sends on a device's behalf (schedules). Returns the task ID, which the sender can query."""
        message = Message(
            role=Role.ROLE_USER, message_id=uuid.uuid4().hex, context_id=context_id, parts=[Part(text=text)]
        )
        if metadata:
            message.metadata.update(metadata)
        task = new_task_from_user_message(message)
        await self._tasks.save(task, ServerCallContext(user=_Owner(sender)))
        payload = {"message": MessageToDict(message)}
        await self.enqueue(target, "message", task.id, context_id, sender, payload)
        return str(task.id)

    async def deliver(
        self,
        agent_id: str,
        kinds: frozenset[str] = KINDS,
        limit: int = 100,
        after_seq: int = 0,
        sessions: list[str] | None = None,
        count: bool = True,
    ) -> list[tuple[int, dict[str, Any]]]:
        """Pending items, oldest first. With `count` (streams), each is one more delivery attempt;
        a poll only looks, so a device that polls often never parks its own items."""
        query = (
            inbox_items.select()
            .where(
                inbox_items.c.agent_id == agent_id,
                inbox_items.c.state == "pending",
                not_archived(inbox_items.c.context_id),
                inbox_items.c.kind.in_(kinds),
                inbox_items.c.seq > after_seq,
            )
            .order_by(inbox_items.c.seq)
            .limit(limit)
        )
        if sessions is not None:
            query = query.where(inbox_items.c.context_id.in_(sessions))
        delivered, parked = [], []
        async with self._engine.begin() as conn:
            for row in (await conn.execute(query)).all():
                if not count:
                    delivered.append((row.seq, _item(row, row.attempts)))
                    continue
                attempt = row.attempts + 1
                if attempt > self.max_delivery_attempts:
                    parked.append(row)
                    await conn.execute(
                        inbox_items.update().where(inbox_items.c.seq == row.seq).values(state="parked")
                    )
                    continue
                await conn.execute(
                    inbox_items.update().where(inbox_items.c.seq == row.seq).values(attempts=attempt)
                )
                delivered.append((row.seq, _item(row, attempt)))
        await self._name_items([item for _, item in delivered])
        for row in parked:
            if row.kind == "message":
                status = TaskStatus(state=TaskState.TASK_STATE_FAILED)
                event = TaskStatusUpdateEvent(task_id=row.task_id, context_id=row.context_id, status=status)
                event.metadata.update({"inbox": {"reason": "undeliverable"}})
                await self._apply(row.sender, event)
        return delivered

    async def ack(self, agent_id: str, item_ids: list[str], client: str = "") -> dict[str, Any]:
        """Claims each item for `client`. The first ack wins; later ones see who took it."""
        acked: list[str] = []
        taken: list[dict[str, Any]] = []
        now = time.time()
        for item_id in item_ids:
            mine = (inbox_items.c.agent_id == agent_id, inbox_items.c.item_id == item_id)
            async with self._engine.begin() as conn:
                # One conditional update, so of two clients acking at once exactly one claims the item.
                claimed = await conn.execute(
                    inbox_items.update()
                    .where(*mine, inbox_items.c.state == "pending")
                    .values(state="acked", claimed_by=client, claimed_at=now)
                )
                row = (
                    None
                    if claimed.rowcount
                    else (await conn.execute(inbox_items.select().where(*mine))).first()
                )
            if claimed.rowcount or (row is not None and row.state == "acked" and row.claimed_by == client):
                acked.append(item_id)
            elif row is not None and row.state == "acked":
                taken.append(
                    {
                        "itemId": item_id,
                        "client": row.claimed_by or "",
                        "claimedAt": rfc3339(row.claimed_at or 0),
                    }
                )
        return {"acked": acked, "taken": taken}

    async def aclose(self) -> None:
        """Ends hosted executors on shutdown; their tasks stay stored and later updates go to the store."""
        for freeing in list(self._freeing):
            freeing.cancel()
        for handler in self._handlers:
            await handler.aclose()

    async def purge(self, now: float | None = None) -> int:
        """Delete acked and parked items older than the retention period."""
        cutoff = (now or time.time()) - self.retention_days * 86400
        async with self._engine.begin() as conn:
            result = await conn.execute(
                inbox_items.delete().where(
                    inbox_items.c.state != "pending", inbox_items.c.created_at < cutoff
                )
            )
        return int(result.rowcount)

    async def _sender_of(self, agent_id: str, task_id: str) -> tuple[str, str]:
        query = sa.select(inbox_items.c.sender, inbox_items.c.context_id).where(
            inbox_items.c.task_id == task_id,
            inbox_items.c.agent_id == agent_id,
            inbox_items.c.kind == "message",
        )
        async with self._engine.connect() as conn:
            row = (await conn.execute(query)).first()
        if row is None:
            raise ExtError(4100, 404, "task not addressed to caller")
        return row.sender, row.context_id

    async def _apply(self, sender: str, event: TaskStatusUpdateEvent | TaskArtifactUpdateEvent) -> Task:
        """Hands the event to the live executor of the task, or writes it to the store directly."""
        context = ServerCallContext(user=_Owner(sender))
        task = await self._tasks.get(event.task_id, context)
        if task is None:
            raise ExtError(4100, 404, "task not addressed to caller")
        if task.status.state in TERMINAL_TASK_STATES:
            raise ExtError(4101, 409, "task is already in a terminal state")
        if isinstance(event, TaskStatusUpdateEvent):
            if event.status.state == TaskState.TASK_STATE_SUBMITTED:
                raise ExtError(4101, 409, "a task cannot go back to submitted")
            if not event.status.HasField("timestamp"):
                event.status.timestamp.GetCurrentTime()
            task.status.CopyFrom(event.status)
            task.metadata.update(MessageToDict(event.metadata))
        else:
            _merge_artifact(task, event.artifact, event.append)
        live = self._live.get(event.task_id)
        if live is None:
            await self._tasks.save(task, context)
            return task
        await live.put(event)
        if isinstance(event, TaskStatusUpdateEvent) and event.status.state in STOP_STATES:
            # Wait until the SDK has stored the state, so a later direct write cannot be overwritten by it.
            with anyio.move_on_after(5):
                while (stored := await self._tasks.get(event.task_id, context)) is None or (
                    stored.status.state != event.status.state
                ):
                    await anyio.sleep(0.02)
        return task

    async def apply_status(self, sender: str, task_id: str, context_id: str, status: TaskStatus) -> Task:
        return await self._apply(
            sender, TaskStatusUpdateEvent(task_id=task_id, context_id=context_id, status=status)
        )

    async def task(self, sender: str, task_id: str) -> Task | None:
        return await self._tasks.get(task_id, ServerCallContext(user=_Owner(sender)))

    async def _update(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        task_id = str(params.get("taskId", ""))
        sender, context_id = await self._sender_of(caller.agent_id, task_id)
        task: Task | None = None
        try:
            if "artifact" in params:
                artifact = ParseDict(params["artifact"], Artifact(), ignore_unknown_fields=True)
                event = TaskArtifactUpdateEvent(
                    task_id=task_id,
                    context_id=context_id,
                    artifact=artifact,
                    append=bool(params.get("append")),
                    last_chunk=bool(params.get("lastChunk")),
                )
                task = await self._apply(sender, event)
            if "status" in params:
                status = ParseDict(params["status"], TaskStatus(), ignore_unknown_fields=True)
                task = await self.apply_status(sender, task_id, context_id, status)
                for observer in self.status_observers:
                    await observer(caller.agent_id, sender, task_id, context_id, status)
        except ParseError as e:
            raise ExtError(-32602, 400, f"invalid status or artifact: {e}") from e
        if task is None:
            raise ExtError(-32602, 400, "send status, artifact or both")
        return dict(MessageToDict(task))

    async def _poll(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        try:
            limit, wait = int(params.get("limit", 20)), float(params.get("waitSeconds", 0))
        except (TypeError, ValueError) as e:
            raise ExtError(4103, 400, "limit or waitSeconds out of range") from e
        if not 1 <= limit <= 100 or not 0 <= wait <= 25:
            raise ExtError(4103, 400, "limit or waitSeconds out of range")
        sessions = await self._sessions(caller, params)
        woken = self._wake[caller.agent_id]  # before the first look, so an item queued meanwhile wakes it
        items = await self.deliver(caller.agent_id, limit=limit, sessions=sessions, count=False)
        if not items and wait > 0:
            with anyio.move_on_after(wait):
                await woken.wait()
            items = await self.deliver(caller.agent_id, limit=limit, sessions=sessions, count=False)
        return {"items": [item for _, item in items]}

    async def _subscribe(self, caller: Caller, params: dict[str, Any]) -> AsyncIterator[Event]:
        wanted = frozenset(str_list(params, "kinds") or KINDS) & KINDS
        sessions = await self._sessions(caller, params)
        if self._streams[caller.agent_id] >= self.max_streams:
            raise ExtError(4102, 429, "too many open streams for this agent")
        self._streams[caller.agent_id] += 1

        async def events() -> AsyncIterator[Event]:
            # Unacked items are replayed on every new stream, so Last-Event-ID needs no lookup.
            last_seq = 0
            try:
                if self._presence is not None:
                    await self._presence.touch(caller.agent_id)
                while True:
                    wake = self._wake[caller.agent_id]
                    for seq, item in await self.deliver(
                        caller.agent_id, wanted, after_seq=last_seq, sessions=sessions
                    ):
                        last_seq = seq
                        yield Event("item", item, id=item["itemId"])
                    with anyio.move_on_after(self.heartbeat_seconds):
                        await wake.wait()
                    if self._presence is not None:
                        await self._presence.touch(caller.agent_id)
            finally:
                self._streams[caller.agent_id] -= 1

        return events()

    async def _ack(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        item_ids = str_list(params, "itemIds")
        return await self.ack(caller.agent_id, item_ids, str(params.get("client", ""))[:200])

    async def _sessions(self, caller: Caller, params: dict[str, Any]) -> list[str] | None:
        """Session IDs from a `sessions` filter of IDs or names, or None for every session."""
        names = str_list(params, "sessions")
        if not names:
            return None
        sessions = self._directory.sessions
        return [await sessions.resolve(caller, n) for n in names] if sessions else []

    async def _name_items(self, items: list[dict[str, Any]]) -> None:
        if not items:
            return
        devices = await self._directory.names(sorted({i["from"] for i in items}))
        sessions = self._directory.sessions
        session_names = await sessions.names(sorted({i["contextId"] for i in items})) if sessions else {}
        for item in items:
            item["fromName"] = devices.get(item["from"], item["from"])
            item["sessionName"] = session_names.get(item["contextId"], item["contextId"])

    async def summary(self, agent_id: str) -> list[dict[str, Any]]:
        query = (
            sa.select(inbox_items.c.context_id, sa.func.count(), sa.func.min(inbox_items.c.created_at))
            .where(
                inbox_items.c.agent_id == agent_id,
                inbox_items.c.state == "pending",
                not_archived(inbox_items.c.context_id),
            )
            .group_by(inbox_items.c.context_id)
            .order_by(sa.func.min(inbox_items.c.created_at))
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(query)).all()
        sessions = self._directory.sessions
        names = await sessions.names([r[0] for r in rows]) if sessions else {}
        return [
            {
                "sessionId": r[0],
                "sessionName": names.get(r[0], r[0]),
                "pending": r[1],
                "oldestCreatedAt": rfc3339(r[2]),
            }
            for r in rows
        ]

    async def _summary(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        return {"sessions": await self.summary(caller.agent_id)}

    async def _stats(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        query = sa.select(sa.func.count(), sa.func.min(inbox_items.c.created_at)).where(
            inbox_items.c.agent_id == caller.agent_id,
            inbox_items.c.state == "pending",
            not_archived(inbox_items.c.context_id),
        )
        sessions = await self._sessions(caller, params)
        if sessions is not None:
            query = query.where(inbox_items.c.context_id.in_(sessions))
        async with self._engine.connect() as conn:
            count, oldest = (await conn.execute(query)).one()
        result: dict[str, Any] = {"pending": count}
        if oldest is not None:
            result["oldestCreatedAt"] = rfc3339(oldest)
        return result

    def extension(self) -> Extension:
        return Extension(
            uri=URI,
            description="Hosts devices without a public URL and queues requests for them",
            params={
                "heartbeatSeconds": self.heartbeat_seconds,
                "maxDeliveryAttempts": self.max_delivery_attempts,
                "retentionDays": self.retention_days,
            },
            methods=[
                Method("inbox/Subscribe", self._subscribe, scope=SELF, stream=True),
                Method("inbox/Poll", self._poll, scope=SELF),
                Method("inbox/Ack", self._ack, scope=SELF),
                Method("inbox/Update", self._update, scope=SELF),
                Method("inbox/Stats", self._stats, scope=SELF),
                Method("inbox/Summary", self._summary, scope=SELF),
            ],
            routes=self.hosted_routes(),
        )

    def hosted_routes(self) -> list[BaseRoute]:
        from a2a_protocol.server.app import ContextBuilder

        class HostedContextBuilder(ContextBuilder):
            def build(self, request: Request) -> ServerCallContext:
                context = super().build(request)
                context.state["target"] = request.path_params["agent_id"]
                return context

        handler = DefaultRequestHandler(
            agent_executor=HostedExecutor(self),
            task_store=self._tasks,
            agent_card=directory_placeholder_card(self._directory.hub_url),
            plugins=sequential(ScopePlugin(), _HostedPlugin(self._directory)),
            interrupted_task_timeout=self.live_idle_seconds,  # frees tasks waiting for input
        )
        self._handlers.append(handler)
        rpc = create_jsonrpc_routes(
            handler, rpc_url=f"{HOSTED_PATH}/a2a", context_builder=HostedContextBuilder()
        )
        endpoint = rpc[0].endpoint
        return [
            Route(f"{HOSTED_PATH}/.well-known/agent-card.json", self._card, methods=["GET"]),
            Route(f"{HOSTED_PATH}/a2a", endpoint, methods=["POST"]),
            Route(f"{HOSTED_PATH}/a2a/", endpoint, methods=["POST"]),
        ]

    async def _free(self, task_id: str) -> None:
        """Frees the SDK's copy of a task whose executor went idle, unless a new message revived it."""
        await anyio.sleep(1)  # lets the SDK store what the executor handed it last
        # shortcut: a reply landing in that second can be dropped (the sender sees an error and retries).
        if task_id in self._live:
            return
        for handler in self._handlers:
            active = await handler._active_task_registry.get(task_id)
            if active is not None:
                await active.aclose()

    async def _card(self, request: Request) -> Response:
        card = await self._directory.card(request.path_params["agent_id"])
        if card is None:
            return JSONResponse({"error": "not found"}, 404)
        return JSONResponse(MessageToDict(card))


class _HostedPlugin(ServerPlugin):
    name = "hosted"

    def __init__(self, directory: Directory) -> None:
        self._directory = directory

    async def before_handler_run(self, request: ServerRequest) -> None:
        state = request.context.state
        auth = state.get("auth")
        caller = Caller(
            agent_id=request.context.user.user_name,
            scopes=frozenset(auth.scopes if auth else ()),
            expires_at=0,
        )
        try:
            target = await self._directory.resolve(caller, str(state.get("target", "")))
        except ExtError:
            target = None  # an ambiguous label; hosted paths take a device ID
        message: Any = getattr(request.payload, "message", None)
        if message is not None and not message.context_id:
            raise SessionRequiredError("create or join a session and send with its ID as contextId")
        if message is not None and not await is_participant(
            self._directory.engine, message.context_id, caller.agent_id
        ):
            raise NotInSessionError("session not found")
        handoff = message.metadata.fields.get("handoff") if message is not None else None
        if handoff is not None and handoff.struct_value.fields["toLead"].bool_value:
            target = await lead_of(self._directory.engine, message.context_id)
        # Missing and unreachable agents fail the same way, so ids cannot be probed.
        if target is None or target == caller.agent_id or not await self._directory.can_see(caller, target):
            raise InsufficientScopeError("agent not reachable")
        if await self._directory.card(target) is None:
            raise InsufficientScopeError("agent not reachable")
        if message is not None and not await is_participant(
            self._directory.engine, message.context_id, target
        ):
            raise NotInSessionError("target device is not a member of the session")
        state["target"] = target
        if request.method == "send_message":
            # The hub cannot wait for an agent that may be offline.
            request.payload.configuration.return_immediately = True


def directory_placeholder_card(hub_url: str) -> AgentCard:
    """The SDK handler needs a card; callers get each agent's own card from the directory instead."""
    return AgentCard(
        name="hosted agent",
        description="An agent hosted by this hub",
        version="1.0.0",
        supported_interfaces=[
            AgentInterface(url=f"{hub_url}/agents", protocol_binding="JSONRPC", protocol_version="1.0")
        ],
        capabilities=AgentCapabilities(streaming=True),
        default_input_modes=["text/plain"],
        default_output_modes=["text/plain"],
        skills=[AgentSkill(id="chat", name="Chat", description="Takes tasks as text", tags=["chat"])],
    )


class HostedExecutor(AgentExecutor):
    """Queues each message for the hosted agent and relays its inbox/Update events until it stops."""

    def __init__(self, inbox: Inbox) -> None:
        self._inbox = inbox

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        assert context.message is not None and context.call_context is not None
        target = context.call_context.state["target"]
        sender = context.call_context.user.user_name
        task = context.current_task
        is_new = task is None
        if task is None:
            task = new_task_from_user_message(context.message)
            # Stored before the item is queued, so a fast agent can update it at once.
            await self._inbox._tasks.save(task, ServerCallContext(user=_Owner(sender)))
        channel: asyncio.Queue[TaskStatusUpdateEvent | TaskArtifactUpdateEvent] = asyncio.Queue()
        self._inbox._live[task.id] = channel
        try:
            payload = {"message": MessageToDict(context.message)}
            await self._inbox.enqueue(target, "message", task.id, task.context_id, sender, payload)
            if is_new:
                await event_queue.enqueue_event(task)
            else:
                # A reply to a waiting task: the SDK answers the sender once an event arrives.
                await TaskUpdater(event_queue, task.id, task.context_id).update_status(
                    TaskState.TASK_STATE_WORKING
                )
            while True:
                try:
                    event = await asyncio.wait_for(channel.get(), self._inbox.live_idle_seconds)
                except TimeoutError:
                    self._inbox._live.pop(task.id, None)
                    while not channel.empty():  # put just as the wait ran out
                        await event_queue.enqueue_event(channel.get_nowait())
                    freeing = asyncio.create_task(self._inbox._free(task.id))
                    self._inbox._freeing.add(freeing)  # held so it is not garbage-collected mid-run
                    freeing.add_done_callback(self._inbox._freeing.discard)
                    return
                await event_queue.enqueue_event(event)
                if isinstance(event, TaskStatusUpdateEvent) and event.status.state in STOP_STATES:
                    return
        finally:
            self._inbox._live.pop(task.id, None)

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        assert context.task_id is not None and context.context_id is not None and context.call_context
        target = context.call_context.state["target"]
        await self._inbox.enqueue(
            target, "cancel", context.task_id, context.context_id, context.call_context.user.user_name, {}
        )
        await TaskUpdater(event_queue, context.task_id, context.context_id).cancel()


def _merge_artifact(task: Task, artifact: Artifact, append: bool) -> None:
    for existing in task.artifacts:
        if existing.artifact_id == artifact.artifact_id:
            if append:
                existing.parts.extend(artifact.parts)
            else:
                existing.CopyFrom(artifact)
            return
    task.artifacts.append(artifact)


def _item(row: Any, attempt: int) -> dict[str, Any]:
    item: dict[str, Any] = {
        "itemId": row.item_id,
        "kind": row.kind,
        "taskId": row.task_id,
        "contextId": row.context_id,
        "from": row.sender,
        "createdAt": rfc3339(row.created_at),
        "deliveryAttempt": attempt,
    }
    item.update(row.payload)
    return item
