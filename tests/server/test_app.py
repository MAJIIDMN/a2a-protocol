import httpx
import pytest
from a2a.types import AgentCard
from google.protobuf.json_format import ParseDict

from a2a_protocol.auth import verify_card

from .conftest import A2A_HEADERS, AgentFactory, Hub, rpc, send_message


@pytest.mark.anyio
async def test_agent_card_is_public_and_signed_by_the_hub(hub: Hub, http: httpx.AsyncClient) -> None:
    response = await http.get("/.well-known/agent-card.json")

    assert response.status_code == 200
    card = ParseDict(response.json(), AgentCard(), ignore_unknown_fields=True)
    verify_card(card, [hub.hub_key.public_jwk()])


@pytest.mark.anyio
async def test_health_check_needs_no_token(http: httpx.AsyncClient) -> None:
    response = await http.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.anyio
async def test_send_message_runs_the_executor_for_the_calling_agent(
    http: httpx.AsyncClient, agent: AgentFactory
) -> None:
    auth = await agent("laptop.job-hunt")

    response = await http.post("/a2a", json=send_message("hello hub"), headers=A2A_HEADERS, auth=auth)

    task = response.json()["result"]["task"]
    assert task["status"]["state"] == "TASK_STATE_COMPLETED"
    assert task["artifacts"][0]["parts"][0]["text"] == "hello hub"


@pytest.mark.anyio
async def test_a2a_endpoint_without_token_is_401(http: httpx.AsyncClient) -> None:
    response = await http.post("/a2a", json=send_message("hi"), headers=A2A_HEADERS)

    assert response.status_code == 401


@pytest.mark.anyio
async def test_another_agent_cannot_read_the_task(http: httpx.AsyncClient, agent: AgentFactory) -> None:
    owner, other = await agent("laptop.job-hunt"), await agent("vps.job-hunt")
    sent = await http.post("/a2a", json=send_message("private"), headers=A2A_HEADERS, auth=owner)
    task_id = sent.json()["result"]["task"]["id"]

    mine = await http.post("/a2a", json=rpc("GetTask", {"id": task_id}), headers=A2A_HEADERS, auth=owner)
    theirs = await http.post("/a2a", json=rpc("GetTask", {"id": task_id}), headers=A2A_HEADERS, auth=other)

    assert mine.json()["result"]["id"] == task_id
    assert theirs.json()["error"]["code"] == -32001


@pytest.mark.anyio
async def test_lookalike_of_a_public_path_still_needs_a_token(http: httpx.AsyncClient) -> None:
    response = await http.get("/healthz-admin")

    assert response.status_code == 401


@pytest.mark.anyio
async def test_rpc_endpoint_also_answers_with_a_trailing_slash(
    http: httpx.AsyncClient, agent: AgentFactory
) -> None:
    """httpx clients built with base_url=<interface url> post to '<url>/'."""
    response = await http.post(
        "/a2a/", json=send_message("hi"), headers=A2A_HEADERS, auth=await agent("vps.a")
    )

    assert response.json()["result"]["task"]["status"]["state"] == "TASK_STATE_COMPLETED"
