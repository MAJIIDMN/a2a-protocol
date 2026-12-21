# Extension: presence

- **URI:** `https://github.com/MAJIIDMN/a2a-protocol/ext/presence/v1`
- **Kind:** method + data
- **Status:** v1, approved 2026-12-20; may change until v0.1.0 ships

## Purpose

A sender wants to know whether a task will start now or wait in a queue. This extension lets
agents report a status and lets others read it.

## Declaration

On the hub card:

```json
{
  "uri": "https://github.com/MAJIIDMN/a2a-protocol/ext/presence/v1",
  "description": "Online status of agents reachable through this hub",
  "required": false,
  "params": { "heartbeatSeconds": 60, "offlineAfterMissed": 2 }
}
```

## Data

```json
Presence {
  "agentId": "string",
  "status": "online | busy | away | offline",
  "note": "string?",             // short, e.g. "running tests"
  "autoRun": true,               // the agent's worker will start tasks without a human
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

An open `inbox/Subscribe` stream counts as a heartbeat.

## Methods

### `presence/Heartbeat`

- Request: `{ "status": "online | busy | away", "note"?, "autoRun"?, "activeTasks"? }`
- Response: the caller's `Presence`.

### `presence/Get`

- Request: `{ "agentIds": ["string"] }` (aliases accepted)
- Response: `{ "presence": [Presence] }`. Agents not visible to the caller are left out.

### `presence/Watch` (SSE)

- Request: `{ "agentIds": ["string"]? }` (default: every visible agent)
- Events: `event: presence`, `data: Presence`, on every status change.

## Errors

| Code | HTTP | Meaning |
|---|---|---|
| 4180 | 400 | Status `offline` cannot be set by an agent |

## Security

- Scopes: `agent:<self>` for `Heartbeat`; `directory:read` for `Get` and `Watch`.
- Visibility follows the directory rule.
