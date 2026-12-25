"""Runs Claude Code headless (`claude -p`) for one task, resuming the session of its context."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

from a2a_protocol.worker.process import RunResult, run_process

__all__ = ["ClaudeCode", "RunResult"]


@dataclass
class ClaudeCode:
    binary: str = "claude"
    workdir: Path = field(default_factory=Path.cwd)
    allowed_tools: Sequence[str] = ("Read", "Grep", "Glob")
    model: str | None = None
    timeout_seconds: float = 1800
    max_output_bytes: int = 200_000
    resumes: ClassVar[bool] = True
    enforces_tools: ClassVar[bool] = True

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

    async def run(self, prompt: str, session_id: str | None = None, extra_tools: Any = ()) -> RunResult:
        done = await run_process(
            self.command(prompt, session_id, extra_tools),
            self.workdir,
            self.timeout_seconds,
            max_bytes=self.max_output_bytes * 4,
        )
        if done is None:
            return RunResult(f"claude timed out after {self.timeout_seconds:.0f}s", session_id, True)
        out, code = done
        try:
            data = json.loads(out)
            if not isinstance(data, dict):
                raise ValueError("not a result object")
        except ValueError:
            text = out.decode(errors="replace")[-self.max_output_bytes :]
            return RunResult(text or f"claude exited with {code}", session_id, True)
        text = str(data.get("result", ""))[: self.max_output_bytes]
        return RunResult(text, data.get("session_id") or session_id, bool(data.get("is_error")) or code != 0)
