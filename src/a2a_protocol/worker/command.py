"""Runs any CLI coding agent from a command line template. It cannot limit the agent's tools or resume
its session, so the worker starts it fresh each time and auto-runs it only with `unrestricted: true`."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

from a2a_protocol.worker.process import RunResult, run_process

# Untested against the real CLIs; a policy's `command:` overrides them when a flag changes.
PRESETS: dict[str, dict[str, list[str]]] = {
    "codex": {"command": ["codex", "exec", "--skip-git-repo-check"], "model_args": ["--model", "{model}"]},
    "gemini": {"command": ["gemini", "--prompt", "{prompt}"], "model_args": ["--model", "{model}"]},
    "aider": {
        "command": ["aider", "--message", "{prompt}", "--yes-always", "--no-auto-commits"],
        "model_args": ["--model", "{model}"],
    },
    "goose": {"command": ["goose", "run", "--no-session", "--text", "{prompt}"], "model_args": []},
}


@dataclass
class Command:
    command: Sequence[str]
    """Arguments with `{prompt}`, `{model}` and `{workdir}` placeholders. Without `{prompt}` the prompt
    goes to stdin."""
    model_args: Sequence[str] = ()
    """Appended when a model is set."""
    workdir: Path = field(default_factory=Path.cwd)
    model: str | None = None
    timeout_seconds: float = 1800
    max_output_bytes: int = 200_000
    resumes: ClassVar[bool] = False
    enforces_tools: ClassVar[bool] = False

    def argv(self, prompt: str) -> list[str]:
        args = [*self.command, *(self.model_args if self.model else ())]
        fill = {"{model}": self.model or "", "{workdir}": str(self.workdir)}
        out = []
        for arg in args:
            for key, value in fill.items():
                arg = arg.replace(key, value)
            out.append(arg.replace("{prompt}", prompt))  # last, so the prompt's own braces stay as they are
        return out

    async def run(self, prompt: str, session_id: str | None = None, extra_tools: Any = ()) -> RunResult:
        stdin = None if any("{prompt}" in a for a in self.command) else prompt.encode()
        done = await run_process(
            self.argv(prompt),
            self.workdir,
            self.timeout_seconds,
            stdin=stdin,
            max_bytes=self.max_output_bytes * 4,
        )
        name = self.command[0] if self.command else "command"
        if done is None:
            return RunResult(f"{name} timed out after {self.timeout_seconds:.0f}s", None, True)
        out, code = done
        text = out.decode(errors="replace").strip()[-self.max_output_bytes :]
        return RunResult(text or f"{name} exited with {code}", None, code != 0)
