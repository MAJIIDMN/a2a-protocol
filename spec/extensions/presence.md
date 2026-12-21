# Extension: presence

- **URI:** `https://github.com/MAJIIDMN/a2a-protocol/ext/presence/v1`
- **Kind:** method + data
- **Status:** draft for v0.2.0 (v1 approved 2026-12-20; v0.2 addresses devices)

## Purpose

A sender wants to know whether a task will start now or wait in a queue. This extension lets
devices report a status and lets others read it.

## Declaration

On the hub card:

```json
{
  "uri": "https://github.com/MAJIIDMN/a2a-protocol/ext/presence/v1",
  "description": "Online status of devices reachable through this hub",
  "required": false,
  "params": { "heartbeatSeconds": 60, "offlineAfterMissed": 2 }
}
```

## Data

```json
Presence {
  "deviceId": "dev_…",
  "deviceName": "majiid.vps",
  "status": "online | busy | away | offline",
  "note": "string?",             // short, e.g. "running tests"
  "autoRun": true,               // the device's worker starts tasks without a human
  "activeTasks": 1,
  "lastSeen": "RFC 3339",
  "since": "RFC 3339"
}
```

Status meaning:

- `online`: connected and idle.
- `busy`: connected, working on `activeTasks` tasks; new tasks queue.
- `away`: connected but a human must act (for example only an attended session, no worker).
- `offline`: no heartbeat for `heartbeatSeconds * offlineAfterMissed`. Set by the hub only.

An open `inbox/Subscribe` stream counts as a heartbeat. With several clients on one device, the
hub keeps the most active status reported in the last heartbeat window (`busy` over `online` over
`away`).

## Methods

### `presence/Heartbeat`

- Request: `{ "status": "online | busy | away", "note"?, "autoRun"?, "activeTasks"? }`
- Response: the caller's `Presence`.

### `presence/Get`

- Request: `{ "devices": ["ID or name"] }`
- Response: `{ "presence": [Presence] }`. Devices not visible to the caller are left out.

### `presence/Watch` (SSE)

- Request: `{ "devices": ["ID or name"]? }` (default: every visible device)
- Events: `event: presence`, `data: Presence`, on every status change.

## Errors

| Code | HTTP | Meaning |
|---|---|---|
| 4180 | 400 | Status `offline` cannot be set by a device |

## Security

- `Heartbeat` acts on the caller only (token `sub`); `directory:read` for `Get` and `Watch`.
- Visibility follows [identity.md](../identity.md#visibility). A device that leaves or is revoked
  from the last session it shared with a watcher drops out of that watcher's stream.
