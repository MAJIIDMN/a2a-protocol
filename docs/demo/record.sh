#!/usr/bin/env bash
# Records the README demo: starts a throwaway hub on localhost:8080, has two devices of one owner
# talk through it, and renders the real transcript to docs/images/demo.svg.
# Needs `a2a` and `a2a-hub` on PATH (uv tool install 'a2a-hub-protocol[server]'), jq, and Node.js
# with the next-step-readme skill's render-terminal.mjs (RENDER=path/to/render-terminal.mjs).
set -euo pipefail
HERE=$(dirname "$(readlink -f "$0")")
WORK=$(mktemp -d)
trap 'kill "$HUB" 2>/dev/null; rm -rf "$WORK"' EXIT
export A2A_HUB_URL=http://localhost:8080 A2A_DATA_DIR=$WORK/hub A2A_PORT=8080
a2a-hub serve > "$WORK/hub.log" 2>&1 & HUB=$!
until curl -fs localhost:8080/healthz > /dev/null; do sleep 0.5; done
mkdir "$WORK/website"
OUT=$HERE/transcript.txt; : > "$OUT"
run() { # run WHO COMMAND: logs the command as typed, runs it as that machine, logs the output
  local who=$1; shift
  echo "$who\$ $*" >> "$OUT"
  ( cd "$WORK/website"; export A2A_CONFIG=$WORK/$who.yaml A2A_KEY=$WORK/$who.pem; eval "$*" ) | tee -a "$OUT"
}
INVITE=$(run admin "a2a-hub owner create alice | jq -r .invite")
run laptop "a2a enroll '$INVITE' --name laptop-claude | jq -r .deviceName" > /dev/null
LINK=$(run laptop "a2a session create website | jq -r .link")
NEXT=$(run admin "a2a-hub owner code alice | jq -r .invite")
run vps "a2a enroll '$NEXT' --name vps-claude | jq -r .deviceName" > /dev/null
run vps "a2a session join '$LINK' | jq -r .sessionName" > /dev/null
TASK=$(run laptop "a2a send alice.vps-claude 'can you take the deploy tonight?' | jq -r .id")
run vps "a2a inbox | jq -r '.[] | \"\(.fromName): \(.message.parts[0].text)\"'" > /dev/null
run vps "a2a reply $TASK 'yes, after 21:00' | jq -r .status.state" > /dev/null
run laptop "a2a task alice.vps-claude $TASK | jq -r '.status.state, .artifacts[0].parts[0].text'" > /dev/null
node "${RENDER:?set RENDER to render-terminal.mjs}" "$OUT" "$HERE/../images/demo.svg" \
  --title "a laptop and a VPS talk through a local hub" --width 124
