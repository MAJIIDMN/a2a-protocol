#!/usr/bin/env python3
"""Stands in for `opencode run --format json` in tests: answers from the prompt and its permission config."""

import json
import os
import sys
import time

args = sys.argv[1:]
prompt = args[args.index("--") + 1]
session = args[args.index("--session") + 1] if "--session" in args else f"ses_{time.time_ns()}"
rules = json.loads(os.environ.get("OPENCODE_CONFIG_CONTENT", "{}")).get("permission", {})
first = prompt.splitlines()[0]
bash = rules.get("bash", {})
pushes = isinstance(bash, dict) and bash.get("git push*") == "allow"

if first == "noise":  # log lines that parse as JSON but are no events
    print("42")
    print("[1]")
if first.startswith("fail"):
    print(json.dumps({"type": "error", "sessionID": session, "error": {"message": "it broke"}}))
    sys.exit(0)
if "push" in first and not pushes:
    text = 'Committed.\nAPPROVAL-REQUEST {"action": "git.push", "summary": "Push 1 commit", "details": {}}'
elif first.startswith("A human approved"):
    text = f"pushed with {json.dumps(rules, sort_keys=True)}"
else:
    text = f"done: {first} (resumed={'--session' in args}) rules={json.dumps(rules, sort_keys=True)}"
print(json.dumps({"type": "step_start", "sessionID": session}))
print(json.dumps({"type": "text", "sessionID": session, "part": {"type": "text", "text": text}}))
