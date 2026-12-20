"""Long-lived streams must not outlive the access token that opened them."""

from __future__ import annotations

import time
from collections.abc import AsyncIterable, AsyncIterator
from dataclasses import dataclass

import anyio

from a2a_protocol.auth.stores import Clock


@dataclass(frozen=True)
class ReauthRequired:
    """Last event of a stream whose token expired. SSE writers send it as `event: reauth`."""

    expires_at: float


async def stream_until_expiry[T](
    events: AsyncIterable[T], expires_at: float, clock: Clock = time.time
) -> AsyncIterator[T | ReauthRequired]:
    iterator = aiter(events)
    try:
        while True:
            remaining = expires_at - clock()
            if remaining <= 0:
                yield ReauthRequired(expires_at)
                return
            with anyio.move_on_after(remaining) as scope:
                try:
                    event = await anext(iterator)
                except StopAsyncIteration:
                    return
            if scope.cancelled_caught or clock() >= expires_at:
                yield ReauthRequired(expires_at)
                return
            yield event
    finally:
        aclose = getattr(iterator, "aclose", None)
        if aclose is not None:
            await aclose()
