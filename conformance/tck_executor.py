"""Executor for the A2A TCK. Each TCK test picks the agent's behaviour through a messageId prefix,
as defined in the TCK's scenarios/*.feature files."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from a2a.helpers.proto_helpers import new_task_from_user_message
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.server.tasks import TaskUpdater
from a2a.types import Part
from a2a.utils.errors import A2AError
from google.protobuf import struct_pb2

Step = Callable[[TaskUpdater, EventQueue], Awaitable[None]]

# Twice the TCK's default streaming timeout of 2 seconds, so a resubscribe can catch the task live.
RESUBSCRIBE_HOLD_SECONDS = 4


def _text_artifact(text: str, *, working: bool = False) -> Step:
    async def run(updater: TaskUpdater, _: EventQueue) -> None:
        if working:
            await updater.start_work()
        await updater.add_artifact(parts=[Part(text=text)])
        await updater.complete()

    return run


def _file_artifact(*, working: bool = False) -> Step:
    async def run(updater: TaskUpdater, _: EventQueue) -> None:
        if working:
            await updater.start_work()
        await updater.add_artifact(parts=[Part(raw=b"tck", media_type="text/plain", filename="output.txt")])
        await updater.complete()

    return run


async def _file_url_artifact(updater: TaskUpdater, _: EventQueue) -> None:
    part = Part(url="https://example.com/output.txt", media_type="text/plain", filename="output.txt")
    await updater.add_artifact(parts=[part])
    await updater.complete()


async def _data_artifact(updater: TaskUpdater, _: EventQueue) -> None:
    data = struct_pb2.Value()
    data.struct_value.update({"key": "value", "count": 42})
    await updater.add_artifact(parts=[Part(data=data)])
    await updater.complete()


async def _chunked_artifact(updater: TaskUpdater, _: EventQueue) -> None:
    await updater.start_work()
    await updater.add_artifact(parts=[Part(text="chunk-1 ")], append=True)
    await updater.add_artifact(parts=[Part(text="chunk-2")], append=True, last_chunk=True)
    await updater.complete()


async def _long_running(updater: TaskUpdater, _: EventQueue) -> None:
    await updater.start_work()
    await asyncio.sleep(RESUBSCRIBE_HOLD_SECONDS)
    await updater.complete()


async def _message_response(updater: TaskUpdater, queue: EventQueue) -> None:
    await queue.enqueue_event(updater.new_agent_message([Part(text="Direct message response")]))


async def _input_required(updater: TaskUpdater, _: EventQueue) -> None:
    await updater.requires_input()


async def _complete(updater: TaskUpdater, _: EventQueue) -> None:
    await updater.complete(updater.new_agent_message([Part(text="Hello from TCK")]))


async def _complete_silently(updater: TaskUpdater, _: EventQueue) -> None:
    await updater.complete()


async def _reject(updater: TaskUpdater, _: EventQueue) -> None:
    raise A2AError("rejected")


# Checked in order: a prefix must come before any shorter prefix it starts with.
STEPS: tuple[tuple[str, Step], ...] = (
    ("tck-stream-artifact-chunked", _chunked_artifact),
    ("tck-stream-artifact-text", _text_artifact("Streamed text content", working=True)),
    ("tck-stream-artifact-file", _file_artifact(working=True)),
    ("tck-stream-ordering-001", _text_artifact("Ordered output", working=True)),
    ("tck-stream-001", _text_artifact("Stream hello from TCK", working=True)),
    ("tck-stream-002", _complete_silently),
    ("tck-stream-003", _text_artifact("Stream task lifecycle", working=True)),
    ("test-resubscribe-message-id", _long_running),
    ("tck-artifact-file-url", _file_url_artifact),
    ("tck-artifact-file", _file_artifact()),
    ("tck-artifact-text", _text_artifact("Generated text content")),
    ("tck-artifact-data", _data_artifact),
    ("tck-message-response", _message_response),
    ("tck-input-required", _input_required),
    ("tck-complete-task", _complete),
    ("tck-reject-task", _reject),
)


class TckExecutor(AgentExecutor):
    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        if context.task_id is None or context.context_id is None or context.message is None:
            return
        message = context.message
        if context.current_task is None:
            await event_queue.enqueue_event(new_task_from_user_message(message))
        updater = TaskUpdater(event_queue, context.task_id, context.context_id)
        step = next((s for prefix, s in STEPS if message.message_id.startswith(prefix)), None)
        if step is None:
            await updater.complete(
                updater.new_agent_message([Part(text=f"Unhandled prefix: {message.message_id}")])
            )
            return
        await step(updater, event_queue)

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        if context.task_id is not None and context.context_id is not None:
            await TaskUpdater(event_queue, context.task_id, context.context_id).cancel()
