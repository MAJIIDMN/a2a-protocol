"""artifact-store extension: large files go to the hub; messages carry their stable /files/<id> URL."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import time
import uuid
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import BaseRoute, Route

from a2a_protocol.auth.http import AgentUser
from a2a_protocol.auth.scopes import ADMIN, ARTIFACTS_WRITE, TASKS_READ
from a2a_protocol.ext.directory import page_bounds, rfc3339
from a2a_protocol.ext.router import Caller, Extension, ExtError, Method
from a2a_protocol.server.app import FILES_PREFIX, MAX_FILE_BYTES
from a2a_protocol.server.sql import add_participants, context_participants, files, is_participant

URI = "https://github.com/MAJIIDMN/a2a-protocol/ext/artifact-store/v1"
BLOCKED_MEDIA_TYPES = frozenset(
    {
        "application/x-msdownload",
        "application/x-msdos-program",
        "application/vnd.microsoft.portable-executable",
        "application/x-executable",
        "application/x-elf",
        "application/x-mach-binary",
        "application/x-sh",
        "application/x-msi",
    }
)
BLOCKED_SUFFIXES = frozenset({".exe", ".dll", ".msi", ".bat", ".cmd", ".com", ".scr", ".ps1", ".sh", ".elf"})
CHUNK = 64 * 1024


def _not_found() -> ExtError:
    return ExtError(4222, 404, "file not found")


class ArtifactStore:
    def __init__(
        self,
        engine: AsyncEngine,
        hub_url: str,
        directory: Path,
        secret: bytes,
        max_file_bytes: int = MAX_FILE_BYTES,
        upload_ttl: int = 600,
        download_ttl: int = 900,
        retention_days: int = 90,
        allow_executables: bool = False,
    ) -> None:
        self._engine = engine
        self.hub_url = hub_url.rstrip("/")
        self._dir = directory
        self._dir.mkdir(parents=True, exist_ok=True)
        self._secret = secret
        self.max_file_bytes = max_file_bytes
        self.upload_ttl = upload_ttl
        self.download_ttl = download_ttl
        self.retention_days = retention_days
        self.allow_executables = allow_executables

    def _sign(self, op: str, file_id: str, expires: int) -> str:
        return hmac.new(self._secret, f"{op}:{file_id}:{expires}".encode(), hashlib.sha256).hexdigest()

    def _signed_url(self, op: str, file_id: str, ttl: int) -> tuple[str, int]:
        expires = int(time.time()) + ttl
        query = f"op={op}&exp={expires}&sig={self._sign(op, file_id, expires)}"
        return f"{self.hub_url}{FILES_PREFIX}{file_id}?{query}", expires

    def _check_signature(self, request: Request, op: str) -> bool:
        """True for a valid unexpired signature; raises 410 when it expired."""
        query = request.query_params
        if "sig" not in query:
            return False
        try:
            expires = int(query.get("exp", ""))
        except ValueError:
            return False
        good = hmac.compare_digest(self._sign(op, request.path_params["file_id"], expires), query["sig"])
        if good and query.get("op") == op and expires < time.time():
            raise ExtError(4223, 410, "signed URL expired")
        return good and query.get("op") == op

    def _path(self, file_id: str, part: bool = False) -> Path:
        uuid.UUID(hex=file_id)  # file ids are uuid hex, so they never escape the directory
        return self._dir / (f"{file_id}.part" if part else file_id)

    async def _row(self, file_id: str) -> Any:
        async with self._engine.connect() as conn:
            return (await conn.execute(files.select().where(files.c.file_id == file_id))).first()

    async def _visible_row(self, caller: Caller, file_id: str, complete: bool = True) -> Any:
        row = await self._row(file_id)
        if row is None or (complete and row.completed_at is None):
            raise _not_found()
        if not caller.has(ADMIN) and not await is_participant(self._engine, row.context_id, caller.agent_id):
            raise _not_found()
        return row

    def _info(self, row: Any) -> dict[str, Any]:
        return {
            "fileId": row.file_id,
            "contextId": row.context_id,
            "name": row.name,
            "mediaType": row.media_type,
            "sizeBytes": row.size_bytes,
            "sha256": row.sha256,
            "uri": f"{self.hub_url}{FILES_PREFIX}{row.file_id}",
            "createdBy": row.created_by,
            "createdAt": rfc3339(row.created_at),
        }

    async def _create_upload(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        try:
            context_id, name = str(params["contextId"]), str(params["name"])
            media_type, size, sha = (
                str(params["mediaType"]).lower(),
                int(params["sizeBytes"]),
                str(params["sha256"]).lower(),
            )
        except (KeyError, TypeError, ValueError) as e:
            raise ExtError(
                -32602, 400, "contextId, name, mediaType, sizeBytes and sha256 are required"
            ) from e
        if size < 0 or size > self.max_file_bytes:
            raise ExtError(4220, 413, f"file larger than {self.max_file_bytes} bytes")
        if len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha):
            raise ExtError(-32602, 400, "sha256 must be 64 hex characters")
        executable = (
            media_type.split(";")[0].strip() in BLOCKED_MEDIA_TYPES
            or Path(name).suffix.lower() in BLOCKED_SUFFIXES
        )
        if executable and not self.allow_executables:
            raise ExtError(-32602, 400, "executable files are not accepted")
        async with self._engine.connect() as conn:
            members = set(
                (
                    await conn.execute(
                        sa.select(context_participants.c.agent_id).where(
                            context_participants.c.context_id == context_id
                        )
                    )
                ).scalars()
            )
        if members and caller.agent_id not in members:
            raise _not_found()
        await add_participants(self._engine, context_id, [caller.agent_id])
        file_id = uuid.uuid4().hex
        async with self._engine.begin() as conn:
            await conn.execute(
                files.insert().values(
                    file_id=file_id,
                    context_id=context_id,
                    name=name[:400],
                    media_type=media_type,
                    size_bytes=size,
                    sha256=sha,
                    created_by=caller.agent_id,
                    created_at=time.time(),
                )
            )
        url, expires = self._signed_url("upload", file_id, self.upload_ttl)
        return {"fileId": file_id, "uploadUrl": url, "expiresAt": rfc3339(expires)}

    async def _complete(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        row = await self._row(str(params.get("fileId", "")))
        if row is None or row.created_by != caller.agent_id:
            raise _not_found()
        if row.completed_at is not None:
            return self._info(row)
        part = self._path(row.file_id, part=True)
        if not part.exists():
            if time.time() > row.created_at + self.upload_ttl:
                raise ExtError(4223, 410, "upload URL expired before complete")
            raise ExtError(4221, 422, "nothing was uploaded")
        digest = hashlib.sha256()
        with part.open("rb") as f:
            while chunk := f.read(CHUNK):
                digest.update(chunk)
        if part.stat().st_size != row.size_bytes or digest.hexdigest() != row.sha256:
            part.unlink()
            raise ExtError(4221, 422, "size or SHA-256 does not match")
        os.replace(part, self._path(row.file_id))
        async with self._engine.begin() as conn:
            await conn.execute(
                files.update().where(files.c.file_id == row.file_id).values(completed_at=time.time())
            )
        return self._info(row)

    async def _get_download(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        row = await self._visible_row(caller, str(params.get("fileId", "")))
        url, expires = self._signed_url("download", row.file_id, self.download_ttl)
        return {"downloadUrl": url, "expiresAt": rfc3339(expires)}

    async def _list(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        context_id = str(params.get("contextId", ""))
        size, offset = page_bounds(params)
        if not caller.has(ADMIN) and not await is_participant(self._engine, context_id, caller.agent_id):
            return {"files": []}
        query = (
            files.select()
            .where(files.c.context_id == context_id, files.c.completed_at.is_not(None))
            .order_by(files.c.created_at, files.c.file_id)
            .offset(offset)
            .limit(size + 1)
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(query)).all()
        result: dict[str, Any] = {"files": [self._info(r) for r in rows[:size]]}
        if len(rows) > size:
            result["nextPageToken"] = base64.urlsafe_b64encode(str(offset + size).encode()).decode()
        return result

    async def _delete(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        row = await self._row(str(params.get("fileId", "")))
        if row is None or (row.created_by != caller.agent_id and not caller.has(ADMIN)):
            raise _not_found()
        await self._remove(row.file_id)
        return {}

    async def _remove(self, file_id: str) -> None:
        for path in (self._path(file_id), self._path(file_id, part=True)):
            path.unlink(missing_ok=True)
        async with self._engine.begin() as conn:
            await conn.execute(files.delete().where(files.c.file_id == file_id))

    async def purge(self, now: float | None = None) -> int:
        """Delete files past retention, and uploads never completed within their URL lifetime."""
        now = now or time.time()
        query = sa.select(files.c.file_id).where(
            sa.or_(
                files.c.created_at < now - self.retention_days * 86400,
                sa.and_(files.c.completed_at.is_(None), files.c.created_at < now - self.upload_ttl),
            )
        )
        async with self._engine.connect() as conn:
            ids = list((await conn.execute(query)).scalars())
        for file_id in ids:
            await self._remove(file_id)
        return len(ids)

    async def _upload_endpoint(self, request: Request) -> Response:
        try:
            if not self._check_signature(request, "upload"):
                return JSONResponse({"error": {"code": 4003, "message": "bad signature"}}, 403)
        except ExtError as e:
            return JSONResponse({"error": e.body()}, e.status)
        row = await self._row(request.path_params["file_id"])
        if row is None or row.completed_at is not None:
            return JSONResponse({"error": _not_found().body()}, 404)
        part, written = self._path(row.file_id, part=True), 0
        with part.open("wb") as f:
            async for chunk in request.stream():
                written += len(chunk)
                if written > row.size_bytes:
                    f.close()
                    part.unlink()
                    return JSONResponse({"error": {"code": 4220, "message": "more bytes than declared"}}, 413)
                f.write(chunk)
        return Response(status_code=204)

    async def _download_endpoint(self, request: Request) -> Response:
        file_id = request.path_params["file_id"]
        try:
            signed = self._check_signature(request, "download")
        except ExtError as e:
            return JSONResponse({"error": e.body()}, e.status)
        try:
            if signed:
                row = await self._row(file_id)
                if row is None or row.completed_at is None:
                    raise _not_found()
            else:
                user = request.scope.get("user")
                if not isinstance(user, AgentUser):
                    return JSONResponse({"error": {"code": 4003, "message": "bad signature"}}, 403)
                p = user.principal
                caller = Caller(p.agent_id, p.scopes, p.expires_at)
                if not caller.has(TASKS_READ):
                    raise ExtError(4003, 403, f"requires scope {TASKS_READ}")
                row = await self._visible_row(caller, file_id)
        except ExtError as e:
            return JSONResponse({"error": e.body()}, e.status)
        return FileResponse(
            self._path(row.file_id),
            media_type=row.media_type,
            filename=row.name,
            headers={"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "sandbox"},
        )

    def extension(self) -> Extension:
        return Extension(
            uri=URI,
            description="Upload large files and reference them from messages",
            params={
                "maxFileBytes": self.max_file_bytes,
                "uploadUrlTtlSeconds": self.upload_ttl,
                "downloadUrlTtlSeconds": self.download_ttl,
            },
            methods=[
                Method("artifacts/CreateUpload", self._create_upload, scope=ARTIFACTS_WRITE),
                Method("artifacts/Complete", self._complete, scope=ARTIFACTS_WRITE),
                Method("artifacts/GetDownload", self._get_download, scope=TASKS_READ),
                Method("artifacts/List", self._list, scope=TASKS_READ),
                Method("artifacts/Delete", self._delete, scope=ARTIFACTS_WRITE),
            ],
            routes=self.routes(),
        )

    def routes(self) -> list[BaseRoute]:
        path = FILES_PREFIX + "{file_id:str}"
        return [
            Route(path, self._upload_endpoint, methods=["PUT"]),
            Route(path, self._download_endpoint, methods=["GET"]),
        ]
