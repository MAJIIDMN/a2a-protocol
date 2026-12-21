# Extension: budget

- **URI:** `https://github.com/MAJIIDMN/a2a-protocol/ext/budget/v1`
- **Kind:** method
- **Status:** draft for v0.5.0

## Purpose

Caps the work one device does in one session per day. An owner who lets a worker run a paid
model unattended sets a limit, for example 6 runs a day; the worker spends one unit before each
run and stops when the hub refuses.

A unit means what the device counts. The library's worker counts one model run as one unit.
The hub only adds numbers; it does not watch what the device does, so a budget limits a device
that cooperates (the owner's own worker), not a hostile one.

## Declaration

```json
{
  "uri": "https://github.com/MAJIIDMN/a2a-protocol/ext/budget/v1",
  "description": "Daily limits on the work a device does in a session",
  "required": false,
  "params": { "period": "day", "timezone": "UTC" }
}
```

## Rules

- A budget belongs to one device in one session. No budget means no limit.
- Usage counts per UTC day and starts at 0 at 00:00 UTC.
- Only a device of the same owner as the target sets its budget, and the target must be a member
  of the session. A device can set its own.
- `budget/Spend` is atomic: two spends racing for the last unit cannot both succeed. A refused
  spend counts nothing.

## Objects

```json
// Budget
{
  "session": "ses_…", "sessionName": "alice/jobs",
  "device": "dev_…", "deviceName": "alice.vps-claude",
  "unitsPerDay": 6,        // null: no limit
  "usedToday": 2,
  "remaining": 4,          // null when unitsPerDay is null
  "resetsAt": "RFC 3339",  // next 00:00 UTC
  "setBy": "dev_…", "setAt": "RFC 3339"   // absent without a limit
}
```

## Methods

### `budget/Set`

- Request: `{ "session": "ID or name", "device": "ID or name"?, "unitsPerDay": n | null }`
- Response: `Budget`
- `device` defaults to the caller. `null` removes the limit. `unitsPerDay` is 0 to 100000.

### `budget/Get`

- Request: `{ "session": "ID or name", "device": "ID or name"? }`
- Response: `Budget`. Any member can read any member's budget.

### `budget/Spend`

- Request: `{ "session": "ID or name", "units": 1 }`
- Response: `Budget` after the spend.
- Spends the caller's own budget only. Over the limit fails with 4300 and
  `data: { "unitsPerDay", "resetsAt" }`.

## Worker behavior

A worker that supports budgets calls `budget/Spend` before each run of a new task (not before
the run that follows an approval, which finishes the same task). On 4300 it marks the task
`TASK_STATE_FAILED` with a message that names the reset time and does not run the agent. On any
other error, including `-32601` from a hub without this extension, it runs the task.

## Errors

| Code | HTTP | Meaning |
|---|---|---|
| 4300 | 429 | Budget used up for today; `data.resetsAt` says when it starts over |
| 4301 | 403 | Only a device of the target's owner sets its budget |
| 4302 | 404 | The device is not a member of the session |
| 4303 | 400 | `unitsPerDay` or `units` out of range or not a whole number |

## Security

- Scopes: `tasks:read` for `Get`; `tasks:send` for `Set` and `Spend`.
- A member of another owner can read a budget but never change it.
