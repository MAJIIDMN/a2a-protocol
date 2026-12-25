"""Runs OpenCode headless (`opencode run`) for one task, resuming the session of its context.

Tools are limited by an OpenCode permission config passed in `OPENCODE_CONFIG_CONTENT`: everything is
denied except what the policy lists. `--standalone` makes OpenCode read that config instead of using the
background service, which has its own.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

from a2a_protocol.worker.process import RunResult, run_process


def merge(base: Mapping[str, Any], extra: Mapping[str, Any]) -> dict[str, Any]:
    """Permission maps merge per tool, so an approved `bash` pattern adds to the allowed ones."""
    out = dict(base)
    for key, value in extra.items():
        old = out.get(key)
        if isinstance(old, Mapping) and isinstance(value, Mapping):
            out[key] = merge(old, value)
        elif isinstance(value, Mapping) and isinstance(old, str):
            out[key] = merge({"*": old}, value)
        else:
            out[key] = value
    return out


@dataclass
class OpenCode:
    binary: str = "opencode"
    workdir: Path = field(default_factory=Path.cwd)
    permission: Mapping[str, Any] = field(
        default_factory=lambda: {"read": "allow", "grep": "allow", "glob": "allow"}
    )
    """OpenCode permission rules (tool to allow/deny, or pattern to allow/deny), as in opencode.json."""
    model: str | None = None
    timeout_seconds: float = 1800
    max_output_bytes: int = 200_000
    resumes: ClassVar[bool] = True
    enforces_tools: ClassVar[bool] = True

    def rules(self, extra_tools: Any = ()) -> dict[str, Any]:
        rules = merge({"*": "deny"}, self.permission)
        return merge(rules, extra_tools) if isinstance(extra_tools, Mapping) else rules

    def command(self, prompt: str, session_id: str | None) -> list[str]:
        cmd = [self.binary, "run", "--standalone", "--format", "json"]
        if session_id:
            cmd += ["--session", session_id]
        if self.model:
            cmd += ["--model", self.model]
        return [*cmd, "--", prompt]

    async def run(self, prompt: str, session_id: str | None = None, extra_tools: Any = ()) -> RunResult:
        config = json.dumps({"permission": self.rules(extra_tools)})
        done = await run_process(
            self.command(prompt, session_id),
            self.workdir,
            self.timeout_seconds,
            env={"OPENCODE_CONFIG_CONTENT": config},
            max_bytes=self.max_output_bytes * 4,
        )
        if done is None:
            return RunResult(f"opencode timed out after {self.timeout_seconds:.0f}s", session_id, True)
        out, code = done
        texts, errors, sid = [], [], session_id
        for line in out.decode(errors="replace").splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue  # a log line that happens to parse as JSON
            sid = event.get("sessionID") or sid
            if event.get("type") == "text":
                texts.append(str(event.get("part", {}).get("text", "")))
            elif event.get("type") == "error":
                errors.append(str(event.get("error", {}).get("message", "error")))
        text = "\n\n".join(texts + errors)[-self.max_output_bytes :]
        return RunResult(text or f"opencode exited with {code}", sid, bool(errors) or code != 0 or not texts)
