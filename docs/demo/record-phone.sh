#!/usr/bin/env bash
# Records the phone approval demo for the README: a throwaway hub on localhost:8091, a laptop in
# away mode whose Claude Code hook asks before `git push`, and /app on a phone-sized browser that
# approves it with a note. Writes docs/images/phone-approval.png and docs/images/phone-approval.gif.
# Needs a2a and a2a-hub with the server extra on PATH, jq, python3, ffmpeg and Playwright for Node.js.
set -euo pipefail
HERE=$(dirname "$(readlink -f "$0")")
IMAGES=$HERE/../images
WORK=$(mktemp -d)
trap 'kill "$HUB" "${BROWSER:-}" 2>/dev/null; rm -rf "$WORK"' EXIT
export A2A_HUB_URL=http://localhost:8091 A2A_DATA_DIR=$WORK/hub A2A_PORT=8091
a2a-hub serve > "$WORK/hub.log" 2>&1 & HUB=$!
until curl -fs localhost:8091/healthz > /dev/null; do sleep 0.5; done
export A2A_CONFIG=$WORK/laptop.yaml A2A_KEY=$WORK/laptop.pem
a2a enroll "$(a2a-hub owner create alice | jq -r .invite)" --name laptop-claude > /dev/null
PHONE=$(a2a-hub owner code alice | jq -r .invite)
PLAYWRIGHT=$(npm root -g)/playwright/index.mjs node "$HERE/phone.mjs" "$PHONE" "$WORK" & BROWSER=$!
until [ -f "$WORK/phone-ready" ]; do kill -0 "$BROWSER"; sleep 0.2; done
# Away mode needs a device with notifications on. Headless Chrome has no push service, so register
# a stand-in subscription for the phone; the hub's push to it fails and is only logged.
PHONE_ID=$(a2a device list | jq -r '.devices[] | select(.deviceName == "alice.phone") | .deviceId')
python3 -c "import sqlite3, sys; c = sqlite3.connect(sys.argv[1]); c.execute('INSERT INTO push_subscriptions VALUES (?, ?, ?, ?, 0)', ('https://push.invalid/demo', sys.argv[2], 'k', 'a')); c.commit()" "$WORK/hub/hub.db" "$PHONE_ID"
a2a away on > /dev/null
echo '{"session_id":"demo","cwd":"/home/alice/website","tool_name":"Bash","tool_input":{"command":"git push origin staging"}}' \
  | a2a hook permission --agent claude | tee "$WORK/hook.json"
# After the tool runs, Claude Code's PostToolUse hook picks up the note (and removes it).
echo '{"session_id":"demo","hook_event_name":"PostToolUse"}' | a2a hook --event PostToolUse
wait "$BROWSER"
cp "$WORK/phone-approval.png" "$IMAGES/"
VIDEO=$(ls "$WORK"/video/*.webm)
ffmpeg -y -loglevel error -i "$VIDEO" -loop -1 -vf "fps=10,scale=360:-1:flags=lanczos,split[a][b];[a]palettegen=stats_mode=diff:max_colors=64[p];[b][p]paletteuse=dither=bayer:bayer_scale=4" "$IMAGES/phone-approval.gif"
