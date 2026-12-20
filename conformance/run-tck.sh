#!/usr/bin/env bash
# Runs the A2A TCK MUST suite (JSON-RPC and HTTP+JSON) against the conformance hub.
set -euo pipefail

TCK_REF="${TCK_REF:-1.0.0.alpha3}"
TCK_DIR="${TCK_DIR:-.tck}"
PORT="${PORT:-9999}"
here="$(cd "$(dirname "$0")" && pwd)"
root="$(dirname "$here")"

if [ ! -d "$TCK_DIR/.git" ]; then
  git clone --quiet --depth 1 --branch "$TCK_REF" https://github.com/a2aproject/a2a-tck.git "$TCK_DIR"
fi
(cd "$TCK_DIR" && uv sync --quiet --frozen)

cd "$root"
uv run --no-sync python -m conformance.serve --port "$PORT" &
server=$!
trap 'kill "$server" 2>/dev/null || true' EXIT
for _ in $(seq 30); do
  curl -fsS "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1 && break
  sleep 1
done

deselect=()
while read -r test; do
  deselect+=(--deselect "$test")
done < <(grep -v '^#' "$here/known-failures.txt" | grep .)

cd "$TCK_DIR"
uv run --no-sync python run_tck.py --sut-host "http://localhost:$PORT" \
  --transport jsonrpc,http_json --level must -- "${deselect[@]}"
