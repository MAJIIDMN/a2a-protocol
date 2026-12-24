# Extension: schedule

- **URI:** `https://github.com/MAJIIDMN/a2a-protocol/ext/schedule/v1`
- **Kind:** method
- **Status:** draft for v0.5.0

## Purpose

Lets a device ask the hub to send a task later, once or on an interval, while the device itself
is off. Example: the laptop schedules "check new job posts" to the VPS worker every 6 hours.

Each run is an ordinary task from the schedule's creator to its target, in the schedule's
session. The target cannot tell it from a task the creator sent by hand, except for
`message.metadata["schedule"]`.

## Declaration

```json
{
  "uri": "https://github.com/MAJIIDMN/a2a-protocol/ext/schedule/v1",
  "description": "Tasks the hub sends on a device's behalf, once or on an interval",
  "required": false,
  "params": { "minIntervalSeconds": 300, "maxActivePerDevice": 50 }
}
```

## Rules

- The creator and the target must both be members of the session. Before each run the hub
  checks again; if either left or was revoked, the schedule stops with `stoppedReason`.
- A schedule has `at` (first run), `intervalSeconds` (repeat), or both. With only
  `intervalSeconds`, the first run is one interval after creation. With only `at`, it runs once.
- The hub fires due schedules from its sweep loop, so a run can be late by up to the sweep period
  (30 seconds by default). Runs missed while the hub was down are skipped, not replayed: the next
  run is the first interval point after now.
- A device has at most `maxActivePerDevice` active schedules.

## Objects

```json
// Schedule
{
  "scheduleId": "…",
  "session": "ses_…", "sessionName": "alice/jobs",
  "from": "dev_…", "fromName": "alice.laptop-claude",
  "to": "dev_…", "toName": "alice.vps-claude",
  "text": "check new job posts",
  "intervalSeconds": 21600,      // null: runs once
  "nextRunAt": "RFC 3339",       // null once ended
  "lastRunAt": "RFC 3339 | null",
  "lastTaskId": "… | null",
  "runs": 3,
  "state": "active | done | stopped",
  "stoppedReason": "…",          // only when stopped
  "createdAt": "RFC 3339"
}
```

Each run's message carries `metadata["schedule"] = { "scheduleId", "run": n }`.

## Methods

### `schedule/Create`

- Request: `{ "session": "ID or name", "to": "device ID or name", "text": "…", "at": "RFC 3339 with offset"?, "intervalSeconds": n? }`
- Response: `Schedule`
- `text` is 1 to 20000 characters. `intervalSeconds` is at least `minIntervalSeconds`. An `at`
  in the past means the first run is due now. An `at` without a zone offset (`Z` or `+07:00`)
  gives 4322.

### `schedule/List`

- Request: `{ "session": "ID or name"?, "includeEnded": false }`
- Response: `{ "schedules": [Schedule] }`, those the caller created or receives.

### `schedule/Delete`

- Request: `{ "scheduleId": "…" }`
- Response: `Schedule`, stopped with `stoppedReason: "deleted by <device name>"`.
- The creator or the target can delete it, so a device can refuse work it no longer wants.

## Errors

| Code | HTTP | Meaning |
|---|---|---|
| 4283 | 404 | The target is not a member of the session (shared with session) |
| 4321 | 404 | Schedule not found, or the caller is neither its creator nor its target |
| 4322 | 400 | Bad `text`, `at` or `intervalSeconds`, or neither timing field given |
| 4323 | 409 | The caller already has `maxActivePerDevice` active schedules |

## Security

- Scopes: `tasks:read` for `List`; `tasks:send` for `Create` and `Delete`.
- A run is sent with the creator's identity, so a schedule can do only what the creator could do
  by hand at that moment.
