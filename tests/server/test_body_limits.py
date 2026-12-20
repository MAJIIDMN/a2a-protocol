from collections.abc import AsyncIterator

import httpx
import pytest

from .conftest import A2A_HEADERS, MAX_FILE_BYTES, AgentFactory, Hub, rpc

pytestmark = pytest.mark.anyio

MB = 1024 * 1024


async def chunks(total: int, size: int = 64 * 1024) -> AsyncIterator[bytes]:
    """A body sent without Content-Length, so only counting the stream can catch it."""
    sent = 0
    while sent < total:
        n = min(size, total - sent)
        sent += n
        yield b"x" * n


def big_message() -> dict[str, object]:
    return rpc(
        "SendMessage", {"message": {"messageId": "m", "role": "ROLE_USER", "parts": [{"text": "x" * MB}]}}
    )


async def test_json_body_over_1_mb_is_413(http: httpx.AsyncClient, agent: AgentFactory) -> None:
    response = await http.post("/a2a", json=big_message(), headers=A2A_HEADERS, auth=await agent("vps.a"))

    assert response.status_code == 413


async def test_streamed_body_over_1_mb_is_413_without_content_length(
    http: httpx.AsyncClient, agent: AgentFactory
) -> None:
    response = await http.post("/a2a", content=chunks(2 * MB), headers=A2A_HEADERS, auth=await agent("vps.a"))

    assert response.status_code == 413


async def test_upload_route_takes_a_5_mb_file_streamed_to_disk(
    hub: Hub, http: httpx.AsyncClient, agent: AgentFactory
) -> None:
    response = await http.put("/files/report", content=chunks(5 * MB), auth=await agent("vps.a"))

    assert response.status_code == 200
    assert (hub.upload_dir / "report").stat().st_size == 5 * MB


async def test_upload_over_the_file_limit_stops_before_reading_it_all(
    hub: Hub, http: httpx.AsyncClient, agent: AgentFactory
) -> None:
    sent = MAX_FILE_BYTES + 4 * MB

    response = await http.put("/files/huge", content=chunks(sent), auth=await agent("vps.a"))

    assert response.status_code == 413
    assert (hub.upload_dir / "huge").stat().st_size <= MAX_FILE_BYTES


async def test_declared_size_over_the_limit_is_refused_up_front(
    http: httpx.AsyncClient, agent: AgentFactory
) -> None:
    response = await http.put("/files/huge", content=b"x" * (MAX_FILE_BYTES + 1), auth=await agent("vps.a"))

    assert response.status_code == 413
