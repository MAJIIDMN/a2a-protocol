#!/usr/bin/env python3
"""Stands in for any CLI agent in tests: reads the prompt from stdin and echoes what it saw."""

import sys

prompt = sys.stdin.read()
if prompt.startswith("fail"):
    print("it broke")
    sys.exit(2)
lines = [line for line in prompt.splitlines() if line.strip()]
task = next((line for line in lines if line.startswith("TASK:")), "")
if "push" in task and "approved git.push" not in prompt:
    print('Committed.\nAPPROVAL-REQUEST {"action": "git.push", "summary": "Push 1 commit", "details": {}}')
elif "approved git.push" in prompt:
    print(f"pushed; saw earlier output: {'Committed.' in prompt}; args={sys.argv[1:]}")
else:
    print(f"done: {task}; saw snapshot: {'SNAPSHOT-MARKER' in prompt}; args={sys.argv[1:]}")
