"""artifact-store: signed upload, verify on complete, participant-only reads."""

import hashlib

import pytest

from tests.ext.conftest import Env, RpcError

pytestmark = pytest.mark.anyio

DATA = b"x" * (2 * 1024 * 1024 + 7)
SHA = hashlib.sha256(DATA).hexdigest()


async def upload(env: Env, agent, context: str, data: bytes = DATA, sha: str = SHA) -> dict:  # type: ignore[no-untyped-def]
    created = await env.call(
        agent,
        "artifacts/CreateUpload",
        {
            "contextId": context,
            "name": "log.txt",
            "mediaType": "text/plain",
            "sizeBytes": len(DATA),
            "sha256": sha,
        },
    )
    put = await env.http.put(created["uploadUrl"].removeprefix("https://hub.test"), content=data)
    assert put.status_code == 204
    return dict(created)


async def test_upload_complete_download_over_two_megabytes(env: Env) -> None:
    a = await env.agent("vps.a")
    ctx = await env.session(a)
    created = await upload(env, a, ctx)

    info = await env.call(a, "artifacts/Complete", {"fileId": created["fileId"]})
    by_token = await env.http.get(f"/files/{created['fileId']}", auth=a.auth)
    link = await env.call(a, "artifacts/GetDownload", {"fileId": created["fileId"]})
    by_link = await env.http.get(link["downloadUrl"].removeprefix("https://hub.test"))
    listed = await env.call(a, "artifacts/List", {"contextId": ctx})

    assert info["uri"] == f"https://hub.test/files/{created['fileId']}" and info["sizeBytes"] == len(DATA)
    assert by_token.content == DATA and by_link.content == DATA
    assert by_token.headers["x-content-type-options"] == "nosniff"
    assert [f["fileId"] for f in listed["files"]] == [created["fileId"]]


async def test_wrong_hash_is_rejected_on_complete(env: Env) -> None:
    a = await env.agent("vps.a")
    created = await upload(env, a, await env.session(a), sha="0" * 64)

    with pytest.raises(RpcError) as e:
        await env.call(a, "artifacts/Complete", {"fileId": created["fileId"]})

    assert e.value.code == 4221


async def test_non_participants_cannot_read_files(env: Env) -> None:
    a, b = await env.agent("vps.a"), await env.agent("vps.b")
    ctx = await env.session(a)
    created = await upload(env, a, ctx)
    await env.call(a, "artifacts/Complete", {"fileId": created["fileId"]})

    with pytest.raises(RpcError) as e:
        await env.call(b, "artifacts/GetDownload", {"fileId": created["fileId"]})
    direct = await env.http.get(f"/files/{created['fileId']}", auth=b.auth)
    listed = await env.call(b, "artifacts/List", {"contextId": ctx})

    assert e.value.code == 4222 and direct.status_code == 404 and listed == {"files": []}


async def test_signature_is_required_and_bound_to_the_operation(env: Env) -> None:
    a = await env.agent("vps.a")
    ctx = await env.session(a)
    created = await env.call(
        a,
        "artifacts/CreateUpload",
        {"contextId": ctx, "name": "n.txt", "mediaType": "text/plain", "sizeBytes": 1, "sha256": "0" * 64},
    )
    path = created["uploadUrl"].removeprefix("https://hub.test")

    unsigned = await env.http.put(f"/files/{created['fileId']}", content=b"x")
    tampered = await env.http.put(path.replace("sig=", "sig=0"), content=b"x")
    as_download = await env.http.get(path)

    assert unsigned.status_code == 401
    assert tampered.status_code == 403
    assert as_download.status_code == 403


async def test_size_limits_and_executables(env: Env) -> None:
    a = await env.agent("vps.a")
    base = {"contextId": await env.session(a), "name": "n.txt", "mediaType": "text/plain", "sha256": "0" * 64}

    with pytest.raises(RpcError) as big:
        await env.call(a, "artifacts/CreateUpload", {**base, "sizeBytes": 7 * 1024 * 1024})
    with pytest.raises(RpcError) as exe:
        await env.call(a, "artifacts/CreateUpload", {**base, "sizeBytes": 1, "name": "setup.exe"})
    small = await env.call(a, "artifacts/CreateUpload", {**base, "sizeBytes": 1})
    over = await env.http.put(small["uploadUrl"].removeprefix("https://hub.test"), content=b"xx")

    assert big.value.code == 4220
    assert exe.value.code == -32602
    assert over.status_code == 413


async def test_only_creator_deletes(env: Env) -> None:
    a, b = await env.agent("vps.a"), await env.agent("vps.b")
    ctx = await env.session(a)
    created = await upload(env, a, ctx)
    await env.call(a, "artifacts/Complete", {"fileId": created["fileId"]})

    with pytest.raises(RpcError):
        await env.call(b, "artifacts/Delete", {"fileId": created["fileId"]})
    await env.call(a, "artifacts/Delete", {"fileId": created["fileId"]})

    assert (await env.http.get(f"/files/{created['fileId']}", auth=a.auth)).status_code == 404
