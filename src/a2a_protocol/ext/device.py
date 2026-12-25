"""device extension and enrollment: owners, their devices, one-use enrollment codes and `POST /enroll`."""

from __future__ import annotations

import base64
import hashlib
import re
import secrets
import time
from typing import Any

import jwt
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route, request_response

from a2a_protocol.auth.scopes import ARTIFACTS_WRITE, DIRECTORY_READ, TASKS_READ, TASKS_SEND, agent_scope
from a2a_protocol.ext.directory import rfc3339
from a2a_protocol.ext.router import Caller, Extension, ExtError, Method
from a2a_protocol.server.app import ENROLL_PATH
from a2a_protocol.server.limits import RateLimitMiddleware
from a2a_protocol.server.sql import (
    SqlRevocationList,
    approvals,
    client_keys,
    clients,
    devices,
    enrollment_codes,
    owner_of,
    owners,
)

URI = "https://github.com/MAJIIDMN/a2a-protocol/ext/device/v1"
CODE_TTL = 86400
DEVICE_SCOPES = frozenset({TASKS_SEND, TASKS_READ, DIRECTORY_READ, ARTIFACTS_WRITE})
HANDLE = re.compile(r"[a-z][a-z0-9-]{1,31}")
LABEL = re.compile(r"[a-z0-9][a-z0-9.-]{0,62}")
ADMIN = "admin"


def new_id(prefix: str) -> str:
    """`own_`, `dev_`, `ses_` or `grt_` plus 12 lowercase base32 characters (60 random bits)."""
    return prefix + base64.b32encode(secrets.token_bytes(8)).decode()[:12].lower()


def new_code(prefix: str) -> str:
    """128 random bits as 26 base32 characters after the prefix."""
    return prefix + base64.b32encode(secrets.token_bytes(16)).decode().rstrip("=")


def code_hash(code: str) -> str:
    # Codes are looked up by hash, so the code itself is never compared and never stored.
    return hashlib.sha256(code.encode()).hexdigest()


def public_key(jwk: Any) -> dict[str, Any]:
    """A copy of an Ed25519 or P-256 public JWK; raises ValueError for anything else."""
    if not isinstance(jwk, dict) or "d" in jwk:
        raise ValueError("not a public JWK")
    supported = (jwk.get("kty"), jwk.get("crv")) in (("OKP", "Ed25519"), ("EC", "P-256"))
    try:
        jwt.PyJWK(jwk)
    except jwt.PyJWTError as e:
        raise ValueError("not a valid JWK") from e
    if not supported:
        raise ValueError("use an Ed25519 or P-256 key")
    return {k: v for k, v in jwk.items() if k in ("kty", "crv", "x", "y", "alg")} | {"use": "sig"}


def not_found() -> ExtError:
    return ExtError(4260, 404, "device not found")


class Devices:
    def __init__(self, engine: AsyncEngine, hub_url: str, revocations: SqlRevocationList) -> None:
        self.engine = engine
        self.hub_url = hub_url.rstrip("/")
        self._revocations = revocations
        self.sessions: Any = None  # the session extension, set by the hub
        self.approvals: Any = None  # the approval extension, set by the hub

    # Admin side: called by the hub's admin CLI, never over HTTP.

    async def create_owner(self, handle: str) -> tuple[dict[str, Any], str]:
        """A new owner and its first enrollment code."""
        if not HANDLE.fullmatch(handle):
            raise ValueError(f"handle must match {HANDLE.pattern}")
        owner_id = new_id("own_")
        async with self.engine.begin() as conn:
            await conn.execute(
                owners.insert().values(owner_id=owner_id, handle=handle, created_at=time.time())
            )
        code, _ = await self.issue_code(owner_id, ADMIN)
        return await self.owner(handle), code

    async def owner(self, handle: str) -> dict[str, Any]:
        async with self.engine.connect() as conn:
            row = (await conn.execute(owners.select().where(owners.c.handle == handle))).first()
        if row is None:
            raise KeyError(handle)
        return {"ownerId": row.owner_id, "ownerHandle": row.handle, "disabled": row.disabled}

    async def list_owners(self) -> list[dict[str, Any]]:
        async with self.engine.connect() as conn:
            rows = (await conn.execute(owners.select().order_by(owners.c.handle))).all()
        return [{"ownerId": r.owner_id, "ownerHandle": r.handle, "disabled": r.disabled} for r in rows]

    async def disable_owner(self, handle: str) -> None:
        owner_id = (await self.owner(handle))["ownerId"]
        async with self.engine.begin() as conn:
            await conn.execute(owners.update().where(owners.c.owner_id == owner_id).values(disabled=True))
            ids = list(
                (
                    await conn.execute(sa.select(devices.c.device_id).where(devices.c.owner_id == owner_id))
                ).scalars()
            )
        for device_id in ids:
            await self.disable(device_id)

    async def issue_code(
        self, owner_id: str, issued_by: str, approval_id: str | None = None
    ) -> tuple[str, float]:
        code, expires_at = new_code("enr_"), time.time() + CODE_TTL
        async with self.engine.begin() as conn:
            await conn.execute(
                enrollment_codes.insert().values(
                    code_hash=code_hash(code),
                    owner_id=owner_id,
                    issued_by=issued_by,
                    expires_at=expires_at,
                    approval_id=approval_id,
                )
            )
        return code, expires_at

    async def add_device(
        self,
        owner_id: str,
        label: str,
        jwks: list[dict[str, Any]],
        *,
        enrolled_by: str = ADMIN,
        device_id: str = "",
        scopes: frozenset[str] = DEVICE_SCOPES,
    ) -> str:
        """Registers a device directly, without a code. `device_id` and `scopes` are for tests and
        imports only."""
        if not LABEL.fullmatch(label):
            raise ValueError(f"label must match {LABEL.pattern}")
        device_id = device_id or new_id("dev_")
        async with self.engine.begin() as conn:
            await self._insert_device(conn, device_id, owner_id, label, jwks, enrolled_by, scopes)
        return device_id

    async def _insert_device(
        self,
        conn: Any,
        device_id: str,
        owner_id: str,
        label: str,
        jwks: list[dict[str, Any]],
        enrolled_by: str,
        scopes: frozenset[str] = DEVICE_SCOPES,
    ) -> None:
        granted = " ".join(sorted({*scopes, agent_scope(device_id)}))
        await conn.execute(clients.insert().values(agent_id=device_id, scopes=granted, disabled=False))
        if jwks:
            await conn.execute(
                client_keys.insert(), [{"agent_id": device_id, "kid": jwk["kid"], "jwk": jwk} for jwk in jwks]
            )
        await conn.execute(
            devices.insert().values(
                device_id=device_id,
                owner_id=owner_id,
                label=label,
                enrolled_at=time.time(),
                enrolled_by=enrolled_by,
            )
        )

    async def enroll(self, code: str, label: str, jwk: Any) -> dict[str, Any]:
        """Uses the code and registers the device; raises ValueError with the spec's error code."""
        if not LABEL.fullmatch(label):
            raise ValueError("invalid_label")
        try:
            key = public_key(jwk)
        except ValueError as e:
            raise ValueError("invalid_key") from e
        device_id = new_id("dev_")
        key["kid"] = device_id
        now = time.time()
        live = (
            enrollment_codes.c.code_hash == code_hash(code),
            enrollment_codes.c.used_at.is_(None),
            enrollment_codes.c.expires_at > now,
        )
        try:
            async with self.engine.begin() as conn:
                row = (await conn.execute(enrollment_codes.select().where(*live))).first()
                if row is None:
                    raise ValueError("invalid_code")
                if row.approval_id is not None:
                    state = await conn.execute(
                        sa.select(approvals.c.state).where(approvals.c.request_id == row.approval_id)
                    )
                    if state.scalar() != "approved":
                        raise ValueError("code_not_approved")
                # The conditional update is the claim: of two requests with one code, only one updates a row.
                claimed = await conn.execute(enrollment_codes.update().where(*live).values(used_at=now))
                owner = (await conn.execute(owners.select().where(owners.c.owner_id == row.owner_id))).one()
                if claimed.rowcount != 1 or owner.disabled:
                    raise ValueError("invalid_code")
                await self._insert_device(conn, device_id, row.owner_id, label, [key], row.issued_by)
        except IntegrityError as e:
            raise ValueError("name_taken") from e
        return {
            "deviceId": device_id,
            "deviceName": f"{owner.handle}.{label}",
            "ownerId": owner.owner_id,
            "ownerHandle": owner.handle,
            "hubUrl": self.hub_url,
            "tokenEndpoint": f"{self.hub_url}/oauth/token",
        }

    async def disable(self, device_id: str) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(clients.update().where(clients.c.agent_id == device_id).values(disabled=True))
        await self._revocations.revoke_agent(device_id)
        if self.sessions is not None:
            await self.sessions.device_disabled(device_id)

    # Device side.

    async def _mine(self, caller: Caller) -> str:
        owner = await owner_of(self.engine, caller.agent_id)
        if owner is None:
            raise not_found()
        return owner

    async def device(self, device_id: str) -> dict[str, Any]:
        query = (
            sa.select(devices, owners.c.handle, clients.c.disabled)
            .join(owners, owners.c.owner_id == devices.c.owner_id)
            .join(clients, clients.c.agent_id == devices.c.device_id)
            .where(devices.c.device_id == device_id)
        )
        async with self.engine.connect() as conn:
            row = (await conn.execute(query)).one()
            kids = await conn.execute(
                sa.select(client_keys.c.kid)
                .where(client_keys.c.agent_id == device_id)
                .order_by(client_keys.c.kid)
            )
            key_ids = list(kids.scalars())
        return {
            "deviceId": row.device_id,
            "deviceName": f"{row.handle}.{row.label}",
            "ownerId": row.owner_id,
            "ownerHandle": row.handle,
            "enrolledAt": rfc3339(row.enrolled_at),
            "enrolledBy": row.enrolled_by,
            "disabled": row.disabled,
            "keyIds": key_ids,
        }

    async def _own_devices(self, owner_id: str, include_disabled: bool) -> list[str]:
        query = (
            sa.select(devices.c.device_id)
            .join(clients, clients.c.agent_id == devices.c.device_id)
            .where(devices.c.owner_id == owner_id)
            .order_by(devices.c.label)
        )
        if not include_disabled:
            query = query.where(clients.c.disabled.is_(False))
        async with self.engine.connect() as conn:
            return list((await conn.execute(query)).scalars())

    async def _resolve_own(self, caller: Caller, value: Any) -> str:
        """A device of the caller's owner by ID, full name or label."""
        owner = await self._mine(caller)
        query = (
            sa.select(devices.c.device_id)
            .join(owners, owners.c.owner_id == devices.c.owner_id)
            .where(devices.c.owner_id == owner)
        )
        name = str(value or "")
        handle, _, label = name.partition(".")
        match = devices.c.device_id == name
        match = sa.or_(
            match, devices.c.label == name, sa.and_(owners.c.handle == handle, devices.c.label == label)
        )
        async with self.engine.connect() as conn:
            device_id = (await conn.execute(query.where(match).order_by(devices.c.device_id))).scalar()
        if device_id is None:
            raise not_found()
        return str(device_id)

    async def _issue(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        # An agent holds its device's key, so a code it issues waits for the owner on another device.
        owner_id = await self._mine(caller)
        request_id = new_id("apr_")
        code, expires_at = await self.issue_code(owner_id, caller.agent_id, request_id)
        await self.approvals.ask(
            caller.agent_id,
            {
                "action": "device.add",
                "summary": "Add a new device to your account",
                "details": {},
                "risk": "high",
            },
            request_id,
        )
        return {"code": code, "expiresAt": rfc3339(expires_at), "requestId": request_id, "state": "pending"}

    async def _revoke_code(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        """Ends an unused code a device issued, approved or not, and rejects its request if pending."""
        request_id = str(params.get("requestId", ""))
        mine = (
            enrollment_codes.c.approval_id == request_id,
            enrollment_codes.c.owner_id == await self._mine(caller),
        )
        async with self.engine.begin() as conn:
            if (await conn.execute(enrollment_codes.select().where(*mine))).first() is None:
                raise ExtError(4263, 404, "no invite of yours has this requestId")
            ended = await conn.execute(
                enrollment_codes.update()
                .where(*mine, enrollment_codes.c.used_at.is_(None))
                .values(expires_at=0)
            )
        await self.approvals.cancel(request_id, caller, "invite revoked")
        return {"revoked": ended.rowcount == 1}

    async def _list(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        ids = await self._own_devices(await self._mine(caller), bool(params.get("includeDisabled", False)))
        return {"devices": [await self.device(i) for i in ids]}

    async def _rename(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        device_id = await self._resolve_own(caller, params.get("device"))
        label = str(params.get("label", ""))
        if not LABEL.fullmatch(label):
            raise ExtError(4262, 400, f"label must match {LABEL.pattern}")
        try:
            async with self.engine.begin() as conn:
                await conn.execute(
                    devices.update().where(devices.c.device_id == device_id).values(label=label)
                )
        except IntegrityError as e:
            raise ExtError(4261, 409, "label already used by another device of this owner") from e
        return await self.device(device_id)

    async def _disable(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        device_id = await self._resolve_own(caller, params.get("device"))
        await self.disable(device_id)
        return await self.device(device_id)

    async def _rotate(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        await self._mine(caller)
        try:
            key = public_key(params.get("publicJwk"))
        except ValueError as e:
            raise ExtError(4262, 400, str(e)) from e
        # The key ID stays the device ID (assertions name the device in kid, iss and sub), so the
        # new key replaces the old one outright.
        key["kid"] = caller.agent_id
        async with self.engine.begin() as conn:
            await conn.execute(client_keys.delete().where(client_keys.c.agent_id == caller.agent_id))
            await conn.execute(client_keys.insert().values(agent_id=caller.agent_id, kid=key["kid"], jwk=key))
        if params.get("revokeOld", True):
            await self._revocations.revoke_agent(caller.agent_id)
        return await self.device(caller.agent_id)

    async def _enroll_endpoint(self, request: Request) -> JSONResponse:
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("invalid_request")
            result = await self.enroll(
                str(body.get("code", "")), str(body.get("label", "")), body.get("publicJwk")
            )
        except ValueError as e:
            error = (
                str(e)
                if str(e)
                in ("invalid_code", "code_not_approved", "invalid_key", "invalid_label", "name_taken")
                else "invalid_request"
            )
            return JSONResponse({"error": error}, status_code=400)
        return JSONResponse(result, status_code=201)

    def extension(self, enroll_per_minute: int = 10) -> Extension:
        enroll = RateLimitMiddleware(
            request_response(self._enroll_endpoint), per_minute=enroll_per_minute, burst=10
        )
        return Extension(
            uri=URI,
            description="Enroll and manage the devices of an owner",
            params={"enrollmentCodeTtlSeconds": CODE_TTL},
            methods=[
                Method("device/IssueEnrollmentCode", self._issue, scope=TASKS_SEND),
                Method("device/RevokeEnrollmentCode", self._revoke_code, scope=TASKS_SEND),
                Method("device/List", self._list, scope=TASKS_SEND),
                Method("device/Rename", self._rename, scope=TASKS_SEND),
                Method("device/Disable", self._disable, scope=TASKS_SEND),
                Method("device/RotateKey", self._rotate, scope=TASKS_SEND),
            ],
            routes=[Route(ENROLL_PATH, enroll, methods=["POST"])],
        )
