import httpx
import pytest

from .conftest import A2A_HEADERS, AgentFactory, rpc, send_message


@pytest.mark.anyio
async def test_sending_needs_tasks_send(http: httpx.AsyncClient, agent: AgentFactory) -> None:
    reader = await agent("vps.reader", scopes={"tasks:read"})

    response = await http.post("/a2a", json=send_message("hi"), headers=A2A_HEADERS, auth=reader)

    assert response.json()["error"]["code"] == 4003


@pytest.mark.anyio
async def test_reading_needs_tasks_read(http: httpx.AsyncClient, agent: AgentFactory) -> None:
    sender = await agent("vps.sender", scopes={"tasks:send"})
    task_id = (await http.post("/a2a", json=send_message("hi"), headers=A2A_HEADERS, auth=sender)).json()[
        "result"
    ]["task"]["id"]

    response = await http.post("/a2a", json=rpc("GetTask", {"id": task_id}), headers=A2A_HEADERS, auth=sender)

    assert response.json()["error"]["code"] == 4003


@pytest.mark.anyio
async def test_rest_binding_answers_403(http: httpx.AsyncClient, agent: AgentFactory) -> None:
    reader = await agent("vps.reader", scopes={"tasks:read"})

    response = await http.post(
        "/a2a/rest/message:send", json=send_message("hi")["params"], headers=A2A_HEADERS, auth=reader
    )

    assert response.status_code == 403


@pytest.mark.anyio
async def test_agent_with_both_scopes_can_send_and_read(http: httpx.AsyncClient, agent: AgentFactory) -> None:
    auth = await agent("vps.both")
    task_id = (await http.post("/a2a", json=send_message("hi"), headers=A2A_HEADERS, auth=auth)).json()[
        "result"
    ]["task"]["id"]

    response = await http.post("/a2a", json=rpc("GetTask", {"id": task_id}), headers=A2A_HEADERS, auth=auth)

    assert response.json()["result"]["id"] == task_id
