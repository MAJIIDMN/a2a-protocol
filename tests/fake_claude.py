#!/usr/bin/env python3
"""Stands in for `claude -p` in tests: answers from the prompt, never calls a model."""

import json
import sys
import time

args = sys.argv[1:]
prompt = args[args.index("-p") + 1]
tools = args[args.index("--allowedTools") + 1] if "--allowedTools" in args else ""
session = args[args.index("--resume") + 1] if "--resume" in args else f"sess-{time.time_ns()}"
first = prompt.splitlines()[0]

if first.startswith("sleep"):
    time.sleep(float(first.split()[1]))
if first == "number":  # output that parses as JSON but is no result object
    print("42")
    sys.exit(0)
if first.startswith("fail"):
    print(json.dumps({"result": "it broke", "session_id": session, "is_error": True}))
    sys.exit(1)
if "push" in first and "Bash(git push" not in tools:
    result = 'Committed.\nAPPROVAL-REQUEST {"action": "git.push", "summary": "Push 1 commit", "details": {}}'
elif first.startswith("A human approved"):
    result = f"pushed with {tools}"
else:
    result = f"done: {first} (resumed={'--resume' in args})"
print(json.dumps({"result": result, "session_id": session, "is_error": False}))
