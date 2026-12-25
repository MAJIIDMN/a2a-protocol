"""The `a2a` entry point, and the owner's notes on approvals for Claude Code.

Claude Code takes no message with an allow, so the permission hook saves the owner's note and the
PostToolUse hook hands it to Claude after the tool ran. PostToolUse runs after every tool call, so
this module answers it with the standard library only; every other command loads the full CLI.
"""

from __future__ import annotations

import hashlib
import json
import sys
import time
from pathlib import Path

# A tool that fails fires no PostToolUse; past this age a note belongs to no tool still running.
NOTE_TTL_SECONDS = 30 * 60


def _note_file(session_id: str) -> Path:
    name = hashlib.sha256(session_id.encode()).hexdigest()[:16]
    return Path("~/.a2a/state/notes").expanduser() / name


def save_note(session_id: str, note: str) -> None:
    path = _note_file(session_id)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_text(note)


def take_note(session_id: str) -> str:
    """The PostToolUse hook's stdout: the saved note as context for Claude, once; empty if none."""
    path = _note_file(session_id)
    try:
        note = path.read_text()
        fresh = time.time() - path.stat().st_mtime < NOTE_TTL_SECONDS
        path.unlink()
    except OSError:
        return ""
    if not fresh:
        return ""
    context = f"The owner approved that on their phone with a note: {note}"
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": context}})


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if "hook" in args and args[args.index("hook") + 1 :] == ["--event", "PostToolUse"]:
        try:
            event = json.loads(sys.stdin.read() or "{}")
            if out := take_note(str(event.get("session_id", ""))):
                print(out)
        except (ValueError, AttributeError):
            pass  # a hook must never fail the session
        return 0
    from a2a_protocol.cli import main as cli_main

    return cli_main(args)
