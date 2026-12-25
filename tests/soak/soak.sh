#!/usr/bin/env bash
# Soak test: a throwaway hub on localhost, DEVICES devices that each keep an inbox stream open and
# reconnect it every few seconds, and a sender that keeps messaging them for MINUTES minutes.
# Prints the hub's memory (RSS) and open file descriptors each minute; both should level off.
# Needs a2a and a2a-hub (server extra) on PATH and jq. Usage: tests/soak/soak.sh [MINUTES] [DEVICES]
set -euo pipefail
MINUTES=${1:-10} DEVICES=${2:-10}
HERE=$(dirname "$(readlink -f "$0")")
WORK=$(mktemp -d)
PORT=$((19000 + RANDOM % 1000))
trap 'kill "$HUB" "${LOAD:-}" 2>/dev/null; rm -rf "$WORK"' EXIT
# No rate limit, so the load reaches the hub instead of 429s.
export A2A_HUB_URL=http://localhost:$PORT A2A_DATA_DIR=$WORK/hub A2A_PORT=$PORT HOME=$WORK A2A_RATE_PER_MINUTE=0
a2a-hub serve > "$WORK/hub.log" 2>&1 & HUB=$!
until curl -fs "localhost:$PORT/healthz" > /dev/null; do sleep 0.3; done
invite=$(a2a-hub owner create soak | jq -r .invite)
for i in $(seq 0 "$DEVICES"); do
  [ "$i" -gt 0 ] && invite=$(a2a-hub owner code soak | jq -r .invite)
  A2A_CONFIG=$WORK/d$i.yaml A2A_KEY=$WORK/d$i.pem a2a enroll "$invite" --name "d$i" > /dev/null
done
python3 "$HERE/load.py" "$WORK" "$DEVICES" "$MINUTES" & LOAD=$!
echo "minute rss_mb fds"
for m in $(seq 0 "$MINUTES"); do
  echo "$m $(( $(awk '/VmRSS/ {print $2}' /proc/$HUB/status) / 1024 )) $(ls /proc/$HUB/fd | wc -l)"
  [ "$m" -lt "$MINUTES" ] && sleep 60
done
wait "$LOAD"
grep -c " 500 " "$WORK/hub.log" | sed 's/^/HTTP 500 responses: /' || true
