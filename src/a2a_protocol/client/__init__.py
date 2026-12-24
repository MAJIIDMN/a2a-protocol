"""Client for an a2a-protocol hub: extension calls, messages to hosted agents, a reconnecting inbox stream,
and Agent Card resolution that checks the hub's signature."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import random
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import anyio
import httpx
import yaml
from a2a.types import AgentCard
from google.protobuf.json_format import ParseDict

from a2a_protocol import EXTENSION_BASE_URI
from a2a_protocol.auth import AgentKey, BearerAuth, OAuthError, TokenSource, verify_card

logger = logging.getLogger(__name__)

EXTENSIONS = ", ".join(
    f"{EXTENSION_BASE_URI}/{name}/v1"
    for name in (
        "directory",
        "presence",
        "inbox",
        "artifact-store",
        "approval",
        "context-snapshot",
        "handoff",
        "device",
        "session",
        "budget",
        "schedule",
    )
)
DEFAULT_CONFIG = Path(os.environ.get("A2A_CONFIG", "~/.a2a/config.yaml")).expanduser()


class HubError(Exception):
    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.data = data


DEFAULT_KEY = "~/.a2a/device.pem"


def parse_invite(value: str) -> tuple[str | None, str]:
    """Splits an invite link, `https://HUB/enroll#CODE` or `https://HUB/join#CODE`, into the hub URL and
    the code. A bare code has no hub. The code sits in the fragment, which browsers never send."""
    if not value.startswith(("https://", "http://")):
        return None, value
    url = urlsplit(value)
    if not url.fragment:
        raise ValueError(f"{value} is not an invite link: it ends with #CODE")
    path = url.path.rstrip("/")
    for suffix in ("/enroll", "/join"):
        if path.endswith(suffix):
            path = path[: -len(suffix)]
            break
    return f"{url.scheme}://{url.netloc}{path}", url.fragment


@dataclass(frozen=True)
class ClientConfig:
    """Hub, device key and current session for one project folder.

    ```yaml
    hub: https://hub.example
    devices: {~/.a2a/device.pem: dev_…}  # key file to the device ID `a2a enroll` gave it
    sessions: {~/work/jobs: alice/job-hunt}  # folder to session; the deepest match wins
    session: alice/notes  # used outside every mapped folder; the folder name otherwise
    ```

    $A2A_KEY picks another key file (a runtime with its own device) and $A2A_SESSION the session.
    """

    hub: str
    agent_id: str
    key_file: Path
    session: str | None = None

    @classmethod
    def load(cls, path: Path = DEFAULT_CONFIG, cwd: Path | None = None) -> ClientConfig:
        data = yaml.safe_load(path.read_text()) or {}
        here = (cwd or Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path.cwd())).resolve()
        key_file = Path(os.environ.get("A2A_KEY") or str(data.get("key_file", DEFAULT_KEY))).expanduser()
        devices = {Path(str(k)).expanduser(): str(v) for k, v in (data.get("devices") or {}).items()}
        if key_file not in devices:
            raise ValueError(f"no device for key {key_file} in {path}; run `a2a enroll`")
        return cls(
            hub=str(data["hub"]).rstrip("/"),
            agent_id=devices[key_file],
            key_file=key_file,
            session=os.environ.get("A2A_SESSION") or session_for(data, here),
        )


def session_for(data: dict[str, Any], here: Path) -> str:
    """The session mapped to the deepest folder containing `here`, else the default, else the folder name."""
    by_dir = {Path(str(d)).expanduser().resolve(): str(s) for d, s in (data.get("sessions") or {}).items()}
    matches = [d for d in by_dir if here == d or d in here.parents]
    if matches:
        return by_dir[max(matches, key=lambda d: len(d.parts))]
    return str(data.get("session") or here.name)


class HubClient:
    def __init__(
        self, hub: str, key: AgentKey, http: httpx.AsyncClient | None = None, session: str | None = None
    ) -> None:
        self.hub = hub.rstrip("/")
        self.agent_id = key.kid
        self.session = session
        """The current session as a name or ID; messages without a contextId go there."""
        self._session_ids: dict[str, str] = {}
        self._http = http or httpx.AsyncClient(timeout=httpx.Timeout(30, read=None))
        self._owns_http = http is None
        self.tokens = TokenSource(key=key, token_url=f"{self.hub}/oauth/token", http=self._http)
        self._auth = BearerAuth(self.tokens)
        self.retry_seconds = 1.0
        """First wait before `update` tries again after a dropped connection; it doubles each time."""

    @classmethod
    def from_config(cls, config: ClientConfig, http: httpx.AsyncClient | None = None) -> HubClient:
        return cls(config.hub, AgentKey.load(config.key_file, config.agent_id), http, config.session)

    def join_code(self, value: str) -> str:
        """The code in a join code or join link; a link for another hub is refused."""
        hub, code = parse_invite(value)
        if hub is not None and hub != self.hub:
            raise ValueError(f"this link is for {hub}, but this device is on {self.hub}")
        return code

    def with_link(self, result: Any, kind: str) -> Any:
        """Adds `link`, the one-piece invite to send, to a result that carries a new code."""
        if isinstance(result, dict) and result.get("code"):
            return {**result, "link": f"{self.hub}/{kind}#{result['code']}"}
        return result

    async def aclose(self) -> None:
        if self._owns_http:
            await self._http.aclose()

    async def __aenter__(self) -> HubClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    def _headers(self) -> dict[str, str]:
        return {"A2A-Version": "1.0", "A2A-Extensions": EXTENSIONS}

    async def _rpc(self, url: str, method: str, params: dict[str, Any]) -> Any:
        body = {"jsonrpc": "2.0", "id": uuid.uuid4().hex, "method": method, "params": params}
        response = await self._http.post(url, json=body, headers=self._headers(), auth=self._auth)
        if response.status_code >= 400 and "application/json" not in response.headers.get("content-type", ""):
            response.raise_for_status()
        data = response.json()
        if "error" in data:
            error = data["error"]
            if isinstance(error, dict) and "code" in error:
                raise HubError(int(error["code"]), str(error.get("message", "")), error.get("data"))
            raise HubError(response.status_code, str(error))
        return data["result"]

    async def call(self, method: str, params: dict[str, Any] | None = None) -> Any:
        """Calls an extension method such as `directory/List` on the hub."""
        return await self._rpc(f"{self.hub}/a2a", method, params or {})

    async def session_id(self, session: str | None = None) -> str:
        """The ID of `session` (a name or ID), default the current session."""
        name = session or self.session
        if not name:
            raise HubError(4285, "no session: create or join one, or set one for this folder")
        if name.startswith("ses_"):
            return name
        if name not in self._session_ids:
            self._session_ids[name] = str((await self.call("session/Get", {"session": name}))["sessionId"])
        return self._session_ids[name]

    async def send(
        self,
        to: str,
        text: str,
        *,
        context_id: str | None = None,
        task_id: str | None = None,
        metadata: dict[str, Any] | None = None,
        files: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Sends a message to a hosted agent and returns the task the hub created."""
        message: dict[str, Any] = {
            "messageId": uuid.uuid4().hex,
            "role": "ROLE_USER",
            "parts": [{"text": text}],
        }
        for f in files or []:
            message["parts"].append(
                {"url": f["uri"], "mediaType": f.get("mediaType", ""), "filename": f.get("name", "")}
            )
        message["contextId"] = await self.session_id(context_id)
        if task_id:
            message["taskId"] = task_id
        if metadata:
            message["metadata"] = metadata
        result = await self._rpc(f"{self.hub}/agents/{to}/a2a", "SendMessage", {"message": message})
        return dict(result.get("task", result))

    async def get_task(self, to: str, task_id: str) -> dict[str, Any]:
        return dict(await self._rpc(f"{self.hub}/agents/{to}/a2a", "GetTask", {"id": task_id}))

    async def cancel_task(self, to: str, task_id: str) -> dict[str, Any]:
        return dict(await self._rpc(f"{self.hub}/agents/{to}/a2a", "CancelTask", {"id": task_id}))

    async def update(self, task_id: str, **fields: Any) -> dict[str, Any]:
        """Updates a task in this device's inbox. A dropped connection or a 5xx is tried again, up to
        four times: the same status or artifact sent twice changes nothing."""
        wait = self.retry_seconds
        for _ in range(3):
            try:
                return dict(await self.call("inbox/Update", {"taskId": task_id, **fields}))
            except (httpx.TransportError, httpx.HTTPStatusError, OAuthError) as e:
                status = getattr(getattr(e, "response", None), "status_code", getattr(e, "status", 500))
                if status < 500:
                    raise
                logger.warning("task %s update failed, trying again: %s", task_id, e)
            await anyio.sleep(wait)
            wait *= 2
        return dict(await self.call("inbox/Update", {"taskId": task_id, **fields}))

    async def upload(
        self, path: Path, context_id: str, media_type: str = "application/octet-stream"
    ) -> dict[str, Any]:
        digest, size = hashlib.sha256(), 0
        with path.open("rb") as f:
            while chunk := f.read(1 << 16):
                digest.update(chunk)
                size += len(chunk)
        created = await self.call(
            "artifacts/CreateUpload",
            {
                "contextId": context_id,
                "name": path.name,
                "mediaType": media_type,
                "sizeBytes": size,
                "sha256": digest.hexdigest(),
            },
        )
        with path.open("rb") as f:
            response = await self._http.put(
                created["uploadUrl"], content=f.read(), headers={"Content-Type": media_type}
            )
        response.raise_for_status()
        return dict(await self.call("artifacts/Complete", {"fileId": created["fileId"]}))

    async def hub_keys(self) -> list[dict[str, Any]]:
        response = await self._http.get(f"{self.hub}/.well-known/jwks.json")
        response.raise_for_status()
        return list(response.json()["keys"])

    async def card(self, agent_id: str) -> AgentCard:
        """The hosted agent's card, after checking the hub signed it."""
        response = await self._http.get(f"{self.hub}/agents/{agent_id}/.well-known/agent-card.json")
        response.raise_for_status()
        card = AgentCard()
        ParseDict(response.json(), card, ignore_unknown_fields=True)
        verify_card(card, await self.hub_keys())
        return card

    async def inbox(
        self,
        kinds: list[str] | None = None,
        max_backoff: float = 60,
        stop: anyio.Event | None = None,
        sessions: list[str] | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Inbox items, forever: reconnects after reauth or a dropped stream with jittered backoff."""
        last_event_id: str | None = None
        backoff = 1.0
        while stop is None or not stop.is_set():
            headers = {**self._headers(), "Accept": "text/event-stream"}
            if last_event_id:
                headers["Last-Event-ID"] = last_event_id
            params = {"kinds": kinds or [], "sessions": sessions or []}
            body = {"jsonrpc": "2.0", "id": 1, "method": "inbox/Subscribe", "params": params}
            try:
                async with self._http.stream(
                    "POST", f"{self.hub}/a2a", json=body, headers=headers, auth=self._auth
                ) as response:
                    if response.status_code != 200:
                        raise HubError(response.status_code, (await response.aread()).decode()[:200])
                    backoff = 1.0
                    event = None
                    async for line in response.aiter_lines():
                        if line.startswith("event:"):
                            event = line[6:].strip()
                        elif line.startswith("id:"):
                            last_event_id = line[3:].strip()
                        elif line.startswith("data:") and event == "item":
                            yield dict(json.loads(line[5:])["result"])
                        elif line.startswith("data:") and event == "reauth":
                            break
            except (httpx.HTTPError, HubError, OAuthError) as e:
                logger.warning("inbox stream dropped: %s", e)
                await anyio.sleep(backoff * (0.5 + random.random()))
                backoff = min(backoff * 2, max_backoff)
