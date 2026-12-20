import time
from collections.abc import AsyncIterator

import anyio
import pytest

from a2a_protocol.auth import ReauthRequired, stream_until_expiry

from .conftest import FakeClock


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


async def items(*values: str, then_wait: bool = False) -> AsyncIterator[str]:
    for v in values:
        yield v
    if then_wait:
        await anyio.sleep_forever()


async def collect(stream: AsyncIterator[object]) -> list[object]:
    return [event async for event in stream]


@pytest.mark.anyio
async def test_events_pass_through_in_order_while_the_token_is_valid(clock: FakeClock) -> None:
    out = await collect(stream_until_expiry(items("a", "b", "c"), expires_at=clock.now + 60, clock=clock))

    assert out == ["a", "b", "c"]


@pytest.mark.anyio
async def test_stream_ends_with_reauth_once_the_token_expires(clock: FakeClock) -> None:
    async def source() -> AsyncIterator[str]:
        yield "a"
        clock.advance(61)
        yield "b"

    out = await collect(stream_until_expiry(source(), expires_at=clock.now + 60, clock=clock))

    assert out == ["a", ReauthRequired(expires_at=clock.now - 1)]


@pytest.mark.anyio
async def test_idle_stream_is_closed_at_expiry_without_waiting_for_an_event() -> None:
    expires_at = time.time() + 0.05

    with anyio.fail_after(2):
        out = await collect(stream_until_expiry(items("a", then_wait=True), expires_at=expires_at))

    assert out == ["a", ReauthRequired(expires_at=expires_at)]


@pytest.mark.anyio
async def test_already_expired_token_gets_reauth_and_nothing_else(clock: FakeClock) -> None:
    out = await collect(stream_until_expiry(items("a"), expires_at=clock.now, clock=clock))

    assert out == [ReauthRequired(expires_at=clock.now)]


@pytest.mark.anyio
async def test_source_is_closed_when_the_stream_ends_at_expiry(clock: FakeClock) -> None:
    closed = False

    async def source() -> AsyncIterator[str]:
        nonlocal closed
        try:
            yield "a"
            clock.advance(61)
            yield "b"
            yield "c"
        finally:
            closed = True

    await collect(stream_until_expiry(source(), expires_at=clock.now + 60, clock=clock))

    assert closed
