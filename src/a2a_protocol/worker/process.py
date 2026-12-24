"""What every runner shares: the result shape, the `Runner` interface and a child-process helper."""

from __future__ import annotations

import contextlib
import os
import signal
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar, Protocol

import anyio
from anyio.abc import Process


@dataclass(frozen=True)
class RunResult:
    text: str
    session_id: str | None
    is_error: bool


class Runner(Protocol):
    """Runs one prompt with a coding agent. `extra_tools` is an approved action's extra tools, in the
    runner's own format."""

    resumes: ClassVar[bool]
    """Continues the agent's own session for the context, so a rerun needs no history in the prompt."""
    enforces_tools: ClassVar[bool]
    """The agent itself refuses tools the policy does not list."""

    async def run(self, prompt: str, session_id: str | None = None, extra_tools: Any = ()) -> RunResult: ...


async def run_process(
    cmd: Sequence[str],
    workdir: Path,
    timeout: float,
    *,
    stdin: bytes | None = None,
    env: dict[str, str] | None = None,
    max_bytes: int = 800_000,
) -> tuple[bytes, int] | None:
    """Runs `cmd` in its own process group and returns (stdout, exit code), or None on timeout.
    Cancelling the caller's scope kills the whole group."""
    process: Process | None = None
    try:
        with anyio.fail_after(timeout):
            process = await anyio.open_process(
                list(cmd),
                cwd=workdir,
                start_new_session=True,
                stderr=None,
                # PWD too: some agents (OpenCode) take their project folder from it, not from the cwd
                env={**os.environ, "A2A_WORKER": "1", "PWD": str(workdir), **(env or {})},
            )
            assert process.stdout is not None and process.stdin is not None
            out = b""
            async with anyio.create_task_group() as tg:
                tg.start_soon(_feed, process, stdin or b"")
                async for chunk in process.stdout:
                    if len(out) <= max_bytes:  # past it, read on and drop, or the agent blocks on a full pipe
                        out += chunk
            return out, await process.wait()
    except TimeoutError:
        _kill(process)
        return None
    except BaseException:
        _kill(process)
        raise


async def _feed(process: Process, data: bytes) -> None:
    assert process.stdin is not None
    with contextlib.suppress(anyio.BrokenResourceError, anyio.ClosedResourceError):
        if data:
            await process.stdin.send(data)
        await process.stdin.aclose()


def _kill(process: Process | None) -> None:
    if process is not None and process.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
