"""Runs Claude Code headless (`claude -p`) for one task, resuming the session of its context."""

from __future__ import annotations

import contextlib
import json
import os
import signal
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

import anyio
from anyio.abc import Process


@dataclass(frozen=True)
class RunResult:
    text: str
    session_id: str | None
    is_error: bool


@dataclass
class ClaudeCode:
    binary: str = "claude"
    workdir: Path = field(default_factory=Path.cwd)
    allowed_tools: Sequence[str] = ("Read", "Grep", "Glob")
    model: str | None = None
    timeout_seconds: float = 1800
    max_output_bytes: int = 200_000

    def command(self, prompt: str, session_id: str | None, extra_tools: Sequence[str]) -> list[str]:
        cmd = [self.binary, "-p", prompt, "--output-format", "json"]
        if session_id:
            cmd += ["--resume", session_id]
        tools = [*self.allowed_tools, *extra_tools]
        if tools:
            cmd += ["--allowedTools", ",".join(tools)]
        if self.model:
            cmd += ["--model", self.model]
        return cmd

    async def run(
        self, prompt: str, session_id: str | None = None, extra_tools: Sequence[str] = ()
    ) -> RunResult:
        """Cancelling the caller's scope kills the whole process group."""
        process: Process | None = None
        try:
            with anyio.fail_after(self.timeout_seconds):
                process = await anyio.open_process(
                    self.command(prompt, session_id, extra_tools),
                    cwd=self.workdir,
                    start_new_session=True,
                    env={**os.environ, "A2A_WORKER": "1"},
                )
                assert process.stdout is not None
                out = b""
                async for chunk in process.stdout:
                    out += chunk
                    if len(out) > self.max_output_bytes * 4:
                        break
                code = await process.wait()
        except TimeoutError:
            _kill(process)
            return RunResult(f"claude timed out after {self.timeout_seconds:.0f}s", session_id, True)
        except BaseException:
            _kill(process)
            raise
        try:
            data = json.loads(out)
        except ValueError:
            text = out.decode(errors="replace")[-self.max_output_bytes :]
            return RunResult(text or f"claude exited with {code}", session_id, True)
        text = str(data.get("result", ""))[: self.max_output_bytes]
        return RunResult(text, data.get("session_id") or session_id, bool(data.get("is_error")) or code != 0)


def _kill(process: Process | None) -> None:
    if process is not None and process.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
