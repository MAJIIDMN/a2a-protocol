import json
import logging
from typing import Any

import httpx
import pytest

from .conftest import A2A_HEADERS, AgentFactory, send_message

pytestmark = pytest.mark.anyio


def access_lines(caplog: pytest.LogCaptureFixture) -> list[dict[str, Any]]:
    return [json.loads(r.getMessage()) for r in caplog.records if r.name == "a2a_protocol.access"]


async def test_each_request_logs_one_json_line_with_the_agent(
    http: httpx.AsyncClient, agent: AgentFactory, caplog: pytest.LogCaptureFixture
) -> None:
    auth = await agent("vps.job-hunt")
    await http.post("/a2a", json=send_message("hi"), headers=A2A_HEADERS, auth=auth)
    caplog.clear()
    caplog.set_level(logging.INFO, logger="a2a_protocol.access")

    await http.post("/a2a", json=send_message("hi"), headers=A2A_HEADERS, auth=auth)

    [line] = access_lines(caplog)
    assert line["method"] == "POST"
    assert line["path"] == "/a2a"
    assert line["status"] == 200
    assert line["agent"] == "vps.job-hunt"
    assert line["duration_ms"] >= 0
    assert "ts" in line


async def test_rejected_request_is_logged_without_an_agent(
    http: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="a2a_protocol.access")

    await http.post("/a2a", json=send_message("hi"), headers={"Authorization": "Bearer not-a-token"})

    [line] = access_lines(caplog)
    assert line["status"] == 401
    assert line["agent"] is None


async def test_tokens_and_assertions_never_reach_the_log(
    http: httpx.AsyncClient, agent: AgentFactory, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    auth = await agent("vps.job-hunt")

    await http.post("/a2a", json=send_message("hi"), headers=A2A_HEADERS, auth=auth)
    await http.post("/a2a", json=send_message("hi"), headers={"Authorization": "Bearer secret-looking-token"})

    assert caplog.records
    assert "eyJ" not in caplog.text  # every JWT, token or assertion, starts with this
    assert "secret-looking-token" not in caplog.text
    assert "client_assertion" not in caplog.text
