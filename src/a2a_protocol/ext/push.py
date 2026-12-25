"""push: Web Push to a device's browser (RFC 8030, 8291, 8292), so a phone hears about approval requests.

A browser device subscribes with what `PushManager.subscribe()` returns. When a device asks for an
approval, the hub encrypts a short note for every subscription of its owner's other devices and
posts it to the browser's push service. A browser that sent a task also hears when the task ends or
needs an answer. Push services answer 404 or 410 for a subscription that is
gone, and the hub drops it.
"""

from __future__ import annotations

import base64
import ipaddress
import json
import logging
import time
from typing import Any
from urllib.parse import urlsplit

import http_ece  # type: ignore[import-untyped]
import httpx
import jwt
import sqlalchemy as sa
from a2a.types import TaskState, TaskStatus
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from sqlalchemy.ext.asyncio import AsyncEngine

from a2a_protocol.auth import AgentKey
from a2a_protocol.auth.scopes import TASKS_READ, TASKS_SEND
from a2a_protocol.ext.router import Caller, Extension, ExtError, Method
from a2a_protocol.server.sql import clients, devices, push_subscriptions

URI = "https://github.com/MAJIIDMN/a2a-protocol/ext/push/v1"
MAX_PER_DEVICE = 10
TTL_SECONDS = 24 * 3600
TASK_NOTES = {
    TaskState.TASK_STATE_COMPLETED: "{agent} finished",
    TaskState.TASK_STATE_FAILED: "{agent} failed",
    TaskState.TASK_STATE_REJECTED: "{agent} refused the task",
    TaskState.TASK_STATE_INPUT_REQUIRED: "{agent} needs an answer",
}
logger = logging.getLogger(__name__)


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def invalid(why: str) -> ExtError:
    return ExtError(4401, 400, f"not a push subscription: {why}")


def check_endpoint(endpoint: Any) -> str:
    """An https URL on a public host name: the hub posts to it, so no IPs and no localhost."""
    if not isinstance(endpoint, str) or len(endpoint) > 1024:
        raise invalid("endpoint must be a URL of at most 1024 characters")
    parts = urlsplit(endpoint)
    host = parts.hostname or ""
    if parts.scheme != "https" or not host or host == "localhost" or host.endswith(".localhost"):
        raise invalid("endpoint must be an https URL on a public host")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return endpoint
    raise invalid("endpoint must name a host, not an IP address")


def check_keys(keys: Any) -> tuple[str, str]:
    if not isinstance(keys, dict):
        raise invalid("keys must hold p256dh and auth")
    try:
        p256dh, auth = unb64(str(keys["p256dh"])), unb64(str(keys["auth"]))
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), p256dh)
    except (KeyError, ValueError) as e:
        raise invalid("p256dh must be a P-256 public key and auth 16 bytes") from e
    if len(auth) != 16:
        raise invalid("auth must be 16 bytes")
    return b64(p256dh), b64(auth)


def public_point(key: AgentKey) -> str:
    public = key.private_key.public_key()
    return b64(public.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint))


class Push:
    def __init__(self, engine: AsyncEngine, hub_url: str, vapid_key: AgentKey | None) -> None:
        self.engine = engine
        self.hub_url = hub_url.rstrip("/")
        self.vapid_key = vapid_key
        self.http = httpx.AsyncClient(timeout=10)

    def _vapid(self) -> AgentKey:
        if self.vapid_key is None:
            raise ExtError(4400, 409, "push notifications are turned off on this hub")
        return self.vapid_key

    async def _key(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        return {"publicKey": public_point(self._vapid())}

    async def _subscribe(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        self._vapid()
        endpoint = check_endpoint(params.get("endpoint"))
        p256dh, auth = check_keys(params.get("keys"))
        mine = push_subscriptions.c.agent_id == caller.agent_id
        async with self.engine.begin() as conn:
            await conn.execute(push_subscriptions.delete().where(push_subscriptions.c.endpoint == endpoint))
            await conn.execute(
                push_subscriptions.insert().values(
                    endpoint=endpoint,
                    agent_id=caller.agent_id,
                    p256dh=p256dh,
                    auth=auth,
                    created_at=time.time(),
                )
            )
            # A browser that subscribes again gets a new endpoint; keep only the newest few per device.
            keep = (
                sa.select(push_subscriptions.c.endpoint)
                .where(mine)
                .order_by(push_subscriptions.c.created_at.desc())
                .limit(MAX_PER_DEVICE)
            )
            await conn.execute(
                push_subscriptions.delete().where(mine, push_subscriptions.c.endpoint.not_in(keep))
            )
        return {"endpoint": endpoint}

    async def _unsubscribe(self, caller: Caller, params: dict[str, Any]) -> dict[str, Any]:
        async with self.engine.begin() as conn:
            removed = await conn.execute(
                push_subscriptions.delete().where(
                    push_subscriptions.c.endpoint == str(params.get("endpoint", "")),
                    push_subscriptions.c.agent_id == caller.agent_id,
                )
            )
        return {"removed": removed.rowcount}

    async def notify_owner_of(self, device_id: str, note: dict[str, Any]) -> int:
        """Sends `note` to the subscriptions of the other live devices of `device_id`'s owner."""
        if self.vapid_key is None:
            return 0
        owner = sa.select(devices.c.owner_id).where(devices.c.device_id == device_id).scalar_subquery()
        query = (
            sa.select(push_subscriptions)
            .join(devices, devices.c.device_id == push_subscriptions.c.agent_id)
            .join(clients, clients.c.agent_id == devices.c.device_id)
            .where(
                devices.c.owner_id == owner, devices.c.device_id != device_id, clients.c.disabled.is_(False)
            )
        )
        return await self._deliver(query, note)

    async def notify_device(self, device_id: str, note: dict[str, Any]) -> int:
        """Sends `note` to the subscriptions of `device_id` itself."""
        if self.vapid_key is None:
            return 0
        query = sa.select(push_subscriptions).where(push_subscriptions.c.agent_id == device_id)
        return await self._deliver(query, note)

    async def _deliver(self, query: sa.Select[Any], note: dict[str, Any]) -> int:
        async with self.engine.connect() as conn:
            rows = (await conn.execute(query)).all()
        data = json.dumps(note).encode()
        sent, gone = 0, []
        for row in rows:
            try:
                status = await self._send(row, data)
            except httpx.HTTPError as e:
                logger.warning("push to %s failed: %s", urlsplit(row.endpoint).hostname, e)
                continue
            logger.info("push to %s via %s: %s", row.agent_id, urlsplit(row.endpoint).hostname, status)
            if status in (404, 410):
                gone.append(row.endpoint)
            elif status < 300:
                sent += 1
            else:
                logger.warning("push service %s answered %s", urlsplit(row.endpoint).hostname, status)
        if gone:
            async with self.engine.begin() as conn:
                await conn.execute(push_subscriptions.delete().where(push_subscriptions.c.endpoint.in_(gone)))
        return sent

    async def _send(self, row: Any, data: bytes) -> int:
        vapid = self._vapid()
        body = http_ece.encrypt(
            data,
            private_key=ec.generate_private_key(ec.SECP256R1()),
            dh=unb64(row.p256dh),
            auth_secret=unb64(row.auth),
            version="aes128gcm",
        )
        parts = urlsplit(row.endpoint)
        claims = {
            "aud": f"{parts.scheme}://{parts.netloc}",
            "exp": int(time.time()) + 12 * 3600,
            "sub": self.hub_url,
        }
        token = jwt.encode(claims, vapid.private_key, algorithm="ES256")
        headers = {
            "Authorization": f"vapid t={token}, k={public_point(vapid)}",
            "Content-Encoding": "aes128gcm",
            "Content-Type": "application/octet-stream",
            "TTL": str(TTL_SECONDS),
            "Urgency": "high",
        }
        response = await self.http.post(row.endpoint, content=body, headers=headers)
        return response.status_code

    async def approval_requested(self, device_id: str, request: dict[str, Any]) -> None:
        """Approval observer: tells the owner's browsers a request waits. Never fails the request."""
        action = str(request.get("action", "an action"))
        note = {
            "type": "approval",
            "requestId": request.get("requestId"),
            # A new device is answered on the /app screen, never by a tap on a notification button.
            "buttons": action != "device.add",
            "title": f"Approve {action}?",
            "body": f"{request.get('summary', action)} ({request.get('requestedByName', device_id)}, "
            f"{request.get('sessionName', '')})",
            "url": "/app",
        }
        try:
            await self.notify_owner_of(device_id, note)
        except Exception:
            logger.exception("push for approval %s failed", request.get("requestId"))

    async def task_status(
        self, agent_id: str, sender: str, task_id: str, context_id: str, status: TaskStatus
    ) -> None:
        """Status observer: tells the sender's browsers a task ended or needs an answer."""
        title = TASK_NOTES.get(status.state)
        if title is None or "approval" in status.message.metadata:
            return  # approvals have their own note
        async with self.engine.connect() as conn:
            label = (
                await conn.execute(sa.select(devices.c.label).where(devices.c.device_id == agent_id))
            ).scalar()
        text = " ".join(part.text for part in status.message.parts if part.text).strip()
        note = {
            "type": "task",
            "taskId": task_id,
            "title": title.format(agent=label or agent_id),
            "body": text[:197] + "..." if len(text) > 200 else text,
            "url": f"/app#task={task_id}",
        }
        try:
            await self.notify_device(sender, note)
        except Exception:
            logger.exception("push for task %s failed", task_id)

    def extension(self) -> Extension:
        return Extension(
            uri=URI,
            description="Web Push to a device's browser for approval requests",
            params={"enabled": self.vapid_key is not None},
            methods=[
                Method("push/Key", self._key, scope=TASKS_READ),
                Method("push/Subscribe", self._subscribe, scope=TASKS_SEND),
                Method("push/Unsubscribe", self._unsubscribe, scope=TASKS_SEND),
            ],
        )
