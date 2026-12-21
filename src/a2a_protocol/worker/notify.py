"""Desktop notifications for a device whose agent is not running: tasks waiting in its inbox and
approvals waiting for its owner. Polls the summaries, so it never takes or delays an item."""

from __future__ import annotations

import logging
import platform
import shutil
import subprocess
from collections.abc import Callable
from typing import Any

import anyio

from a2a_protocol.client import HubClient

logger = logging.getLogger(__name__)
Send = Callable[[str, str], None]


def default_command() -> list[str] | None:
    """notify-send on Linux, osascript on macOS; None when neither is there."""
    if platform.system() == "Darwin" and shutil.which("osascript"):
        return ["osascript", "-e", "display notification {body!q} with title {title!q}"]
    if shutil.which("notify-send"):
        return ["notify-send", "--app-name=a2a", "{title}", "{body}"]
    return None


def desktop(command: list[str] | None) -> Send:
    def send(title: str, body: str) -> None:
        if command is None:
            logger.info("%s: %s", title, body)
            return
        args = [
            a.replace("{title!q}", _applescript(title))
            .replace("{body!q}", _applescript(body))
            .replace("{title}", title)
            .replace("{body}", body)
            for a in command
        ]
        try:
            subprocess.run(args, check=False, timeout=10, capture_output=True)
        except (OSError, subprocess.TimeoutExpired) as e:
            logger.warning("notification failed: %s", e)

    return send


def _applescript(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


class Notifier:
    def __init__(
        self, client: HubClient, send: Send, skip_sessions: set[str] | None = None, interval: float = 30
    ) -> None:
        self.client = client
        self.send = send
        self.skip_sessions = skip_sessions or set()
        """Sessions the worker runs by itself; their tasks need no person."""
        self.interval = interval
        self._pending: dict[str, int] = {}
        self._approvals: set[str] = set()

    async def check(self) -> list[tuple[str, str]]:
        """One poll: notifies what is new since the last one and returns it."""
        out: list[tuple[str, str]] = []
        waiting = (await self.client.call("inbox/Summary"))["sessions"]
        now = {}
        for s in waiting:
            now[s["sessionId"]] = s["pending"]
            new = s["pending"] - self._pending.get(s["sessionId"], 0)
            if new > 0 and s["sessionId"] not in self.skip_sessions:
                plural = "s" if new > 1 else ""
                out.append((f"A2A: {s['sessionName']}", f"{new} new item{plural} waiting for this device"))
        self._pending = now
        requests: list[dict[str, Any]] = (await self.client.call("approval/List", {"state": "pending"}))[
            "requests"
        ]
        for r in requests:
            if r["requestId"] not in self._approvals:
                who = r.get("requestedByName", r.get("requestedBy", ""))
                out.append(
                    (f"A2A approval: {r.get('sessionName', '')}", f"{who}: {r.get('summary', r['action'])}")
                )
        self._approvals = {r["requestId"] for r in requests}
        for title, body in out:
            self.send(title, body)
        return out

    async def run(self, stop: anyio.Event) -> None:
        while not stop.is_set():
            try:
                await self.check()
            except Exception as e:  # the hub may be restarting; keep trying
                logger.warning("notification check failed: %s", e)
            with anyio.move_on_after(self.interval):
                await stop.wait()
