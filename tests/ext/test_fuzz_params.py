"""Every extension method answers malformed params with an error code, never an internal error.

Seeded random payloads of wrong types, sizes and real IDs reach each method over JSON-RPC as an
ordinary device. A 500 or -32603 means a handler trusted input it should have checked.
"""

import os
import random
from typing import Any

import anyio
import pytest

from a2a_protocol.auth.server import OAuthError
from tests.ext.conftest import HEADERS, Env

pytestmark = pytest.mark.anyio

KEYS = [
    "action", "append", "artifact", "at", "away", "client", "code", "contextId", "decision", "details",
    "device", "devices", "endpoint", "expiresInSeconds", "fileId", "grant", "grantId", "history",
    "includeArchived", "includeDisabled", "includeEnded", "intervalSeconds", "itemIds", "keys", "kinds",
    "label", "lastChunk", "lastEventId", "limit", "markdown", "mediaType", "name", "note", "offerId",
    "pageSize", "pageToken", "parentVersion", "publicJwk", "query", "reason", "requestId", "restore",
    "revokeOld", "risk", "rotate", "scheduleId", "session", "sessions", "sizeBytes", "slug",
    "snapshotVersion", "state", "status", "summary", "taskId", "text", "title", "to", "units",
    "unitsPerDay", "version", "waitSeconds"
]  # fmt: skip
BAD: list[Any] = [
    None, "", "x", " ", 0, -1, 1.5, 2**63, True, [], {}, ["x"], {"a": 1}, "x" * 5000, "\x00", "../../etc",
]  # fmt: skip
PAYLOADS_PER_METHOD = int(os.environ.get("A2A_FUZZ_PAYLOADS", "40"))  # set higher for a deep run


async def test_no_method_fails_with_an_internal_error_on_bad_params(env: Env) -> None:
    alice = await env.agent("alice")
    await env.agent("alice2")
    session = await env.session(alice, "alice2")
    real = [session, "alice2", "alice", "tester/" + session]
    rng = random.Random(int(os.environ.get("A2A_FUZZ_SEED", "20261225")))
    methods = [m for ext in env.hub.extensions for m in ext.methods if not m.stream]
    assert len(methods) > 30
    failures = []
    for method in methods:
        for _ in range(PAYLOADS_PER_METHOD):
            params = {k: rng.choice(BAD + real) for k in rng.sample(KEYS, rng.randint(1, 4))}
            body = {"jsonrpc": "2.0", "id": 1, "method": method.name, "params": params}
            try:
                with anyio.fail_after(15):
                    response = await env.http.post("/a2a", json=body, headers=HEADERS, auth=alice.auth)
            except OAuthError:  # a payload disabled the caller or revoked its key: go on as a new device
                alice = await env.agent(f"alice{rng.randrange(10**9)}")
                continue
            error = response.json().get("error") or {}
            if response.status_code >= 500 or error.get("code") == -32603:
                failures.append((method.name, params))
                if not os.environ.get("A2A_FUZZ_ALL"):
                    break  # one example per method is enough
    assert not failures, failures


ENVELOPES: list[Any] = [
    [], 1, "x", None, {}, {"method": 5}, {"method": "inbox/Poll", "params": []},
    {"method": "inbox/Poll", "params": "x"}, {"jsonrpc": "2.0", "id": {}, "method": "nope/Nope"},
    {"jsonrpc": "2.0", "id": 1, "method": "directory/List", "params": None},
    [{"jsonrpc": "2.0", "id": 1, "method": "directory/List"}],
]  # fmt: skip


async def test_malformed_json_rpc_envelopes_get_an_error_not_a_crash(env: Env) -> None:
    alice = await env.agent("alice")
    for body in ENVELOPES:
        response = await env.http.post("/a2a", json=body, headers=HEADERS, auth=alice.auth)
        assert response.status_code < 500, (body, response.text)
    deep = b'{"jsonrpc": "2.0", "id": 1, "method": "directory/List", "params": {"a": ' + b"[" * 50000
    for raw in (b"{", b"\xff\xfe", b'{"method": "inbox/Poll", "params": {"limit": NaN}}', deep):
        response = await env.http.post("/a2a", content=raw, headers=HEADERS, auth=alice.auth)
        assert response.status_code < 500, (raw, response.text)
    for path in ("/ext/inbox/poll", "/ext/directory/list"):
        for raw in (b"[]", b"1", b"{", b'"x"', b"[" * 50000):
            response = await env.http.post(path, content=raw, headers=HEADERS, auth=alice.auth)
            assert response.status_code < 500, (path, raw, response.text)


async def test_core_a2a_routes_survive_nul_and_deep_json(env: Env) -> None:
    alice = await env.agent("alice")
    bob = await env.agent("bob")
    deep = b'{"jsonrpc": "2.0", "id": 1, "method": "SendMessage", "params": ' + b"[" * 50000
    nul = await env.send(alice, "bob", "a\x00b")
    assert "result" in nul or nul["error"]["code"] != -32603, nul
    for path in ("/a2a", f"/agents/{bob.id}/a2a"):
        response = await env.http.post(path, content=deep, headers=HEADERS, auth=alice.auth)
        assert response.status_code < 500, (path, response.text)
