# Extension: approval

- **URI:** `https://github.com/MAJIIDMN/a2a-protocol/ext/approval/v1`
- **Kind:** profile + method
- **Status:** draft for v0.2.0 (v1 approved 2026-12-20; v0.2 replaces the `approve` scope with an
  owner check and adds auto-approve grants; v0.7 adds requests without a task, grant answers and
  the away switch)

## Purpose

Some delegated work must not run without a human saying yes: pushing code, editing files outside
the target repo, installing packages, changing firewall rules. This extension defines how a task
asks for approval, who may answer, what happens on approve, reject or timeout, and how an owner
lets a repeated action through without asking every time. It uses the core state
`TASK_STATE_INPUT_REQUIRED`; it does not add states.

## Declaration

On any device that may request approval:

```json
{
  "uri": "https://github.com/MAJIIDMN/a2a-protocol/ext/approval/v1",
  "description": "Pauses risky tasks until the device's owner approves",
  "required": false,
  "params": { "defaultExpirySeconds": 86400, "suggestGrantAfter": 5 }
}
```

The hub declares it too, because it stores requests, grants and decisions.

## Who may approve

A request is raised by the device doing the work. It may be decided only by **another device of
the same owner**:

- A device of a different owner can never decide it, even when both are members of the session.
  Another owner can send tasks to my devices but cannot approve risky steps on them.
- The device that raised the request cannot decide it, so a worker cannot approve its own push.
- The hub checks owner and device IDs from the token. Names and scopes play no part.

## Requesting approval

The device doing the work moves the task to `TASK_STATE_INPUT_REQUIRED` with a status message
whose metadata holds:

```json
"metadata": {
  "approval": {
    "requestId": "string",
    "action": "git.push",
    "summary": "Push 2 commits to example/repo main",
    "details": { "repo": "...", "commits": ["abc123", "def456"], "diffStat": "+40 -3" },
    "risk": "low | medium | high",
    "expiresAt": "RFC 3339",
    "requestedBy": "dev_…"
  }
}
```

- `action` is a dotted name from the device's worker policy (for example `git.push`,
  `fs.write_outside_repo`, `pkg.install`, `net.open_port`).
- The status message `parts` carry the same summary as text so clients without this extension
  still show something useful.
- If a live grant covers the request, the hub decides it at once (see
  [Auto-approve](#auto-approve)).

### Without a task

An interactive agent (a coding agent's permission hook, for example) has no A2A task to pause.
It calls `approval/Request` and polls `approval/Get` until the state is no longer `pending`. The
same owner rule, grants, push notifications and timeout apply; the hub delivers no message and
ends no task, because there is none. Such a request has `taskId` `""`, and `contextId` `""` when
it names no session.

The hub raises one such request itself: `device.add`, when a device calls
`device/IssueEnrollmentCode` (see [device.md](device.md)). The code enrolls only after the request
is approved.

## Methods

### `approval/List`

- Request: `{ "state": "pending | decided | expired"?, "session": "ID or name"?, "pageSize"?, "pageToken"? }`
- Response:
  ```json
  {
    "requests": [ApprovalRequest],
    "suggestions": [ { "sessionId", "deviceId", "deviceName", "action", "approvedCount" } ],
    "nextPageToken": "string?"
  }
  ```
  `ApprovalRequest` is the metadata object above plus `taskId`, `contextId`, `sessionName`,
  `requestedByName`, `state` and `decision`?.
- A caller sees requests raised by devices of its own owner.
- `suggestions` lists each (session, device, action) that a human approved `suggestGrantAfter`
  times or more and that no live grant covers. A suggestion is a hint only; it creates nothing.

### `approval/Request`

- Request: `{ "action": "string", "summary": "string"?, "details": {}?, "risk": "low | medium | high"?, "session": "ID or name"?, "expiresInSeconds": n? }`
- Response: `ApprovalRequest`, already `approved` when a live grant matches.
- `summary` is cut to 500 characters. `expiresInSeconds` defaults to and may not exceed
  `defaultExpirySeconds`. Without `session` the request can be approved once but not granted.

### `approval/Get`

- Request: `{ "requestId": "string" }`
- Response: `ApprovalRequest`. Devices of the request's owner see it; others get error 4140.
  A working device checks a decision it received this way, by ID, before acting on it.

### `approval/Decide`

- Request: `{ "requestId": "string", "decision": "approve | reject", "note": "string"?, "grant": "session | always"? }`
- Response: the updated core `Task`, or the `ApprovalRequest` for a request without a task.
- `grant` with `approve` also creates a grant for the request's session, device and action:
  `session` expires after 12 hours, `always` never expires. It is ignored with `reject`, and a
  request outside a session cannot take one (error 4144). When a grant for the same session,
  device and action is already active, the answer only ever extends it: `always` removes its
  expiry, and `session` never shortens a longer one.
- The decision and the message to the working device are stored together: either both happen or
  neither does, so a failed call can be repeated.
- Effects:
  - **approve**: the hub records the decision and delivers a `Message` to the working device in
    the same task with `metadata["approval"] = {"requestId", "decision": "approve", "decidedBy",
    "decidedAt", "note"}`. The device continues and moves the task to `TASK_STATE_WORKING`.
  - **reject**: the task ends as `TASK_STATE_REJECTED` with the note in the status message.
- A request can be decided once. Later calls return error 4141.

## Timeout

When `expiresAt` passes without a decision the hub ends the task as `TASK_STATE_CANCELED` with
`metadata["approval"] = {"requestId", "decision": "expired"}`. A request without a task just
becomes `expired`.

## Away

One switch per owner says the owner is away from their machines. Permission hooks read it: while
it is on they send the agent's permission prompts as requests without a task; while it is off they
let the agent ask in its own window.

### `approval/Away`

- Request: `{}`
- Response: `{ "away": false, "pushDevices": 1 }`, where `pushDevices` counts the owner's devices
  with a Web Push subscription.

### `approval/SetAway`

- Request: `{ "away": true }`
- Response: as `approval/Away`.
- Turning it on fails with error 4145 while `pushDevices` is 0, so prompts never go where nobody
  is told about them. The change goes to the audit log.

## Auto-approve

A **grant** lets one device run one action in one session without asking. Grants exist only
because an owner asked for one: no method lets a device request a grant, and the hub never
creates one from a suggestion.

```json
Grant {
  "grantId": "grt_b8d3k5w2q7ny",
  "sessionId": "ses_…",
  "sessionName": "alice/job-hunt",
  "deviceId": "dev_…",               // the device whose action is approved
  "deviceName": "alice.vps",
  "action": "git.push",
  "grantedBy": "dev_…",
  "grantedByName": "alice.laptop",
  "grantedAt": "RFC 3339",
  "expiresAt": "RFC 3339 | null",
  "expiresSoon": false,              // true when expiresAt is less than 24 hours away
  "uses": 3,
  "lastUsedAt": "RFC 3339 | null",
  "state": "active | revoked | expired",
  "revokedBy": "dev_… | null",
  "revokedAt": "RFC 3339 | null"
}
```

When a device raises a request and an active grant matches its session, device and action
exactly, the hub decides it as approve with `decidedBy` = the grant ID and the note
`auto-approved (grt_…)`, adds one to `uses`, sets `lastUsedAt`, and writes an audit entry. The
working device sees the same approve message as for a human decision. No grant decides a `device.add` request.

### `approval/Grant`

- Request: `{ "session": "ID or name", "device": "ID or name", "action": "string", "expiresInSeconds": n? }`
- Response: `Grant`
- The caller and the target device MUST have the same owner, and the caller MUST NOT be the
  target device. The target device MUST be a member of the session.
- An active grant for the same session, device and action is returned unchanged, with its expiry
  updated when one is given.

### `approval/RevokeGrant`

- Request: `{ "grantId": "string" }`
- Response: `Grant` with `state: revoked`.
- Any device of the grant's owner may revoke it. The next matching request asks a human again.

### `approval/Grants`

The grant recap.

- Request: `{ "session": "ID or name"?, "device": "ID or name"?, "state": "active | revoked | expired"?, "history": false }`
- Response:
  ```json
  {
    "grants": [Grant],
    "history": [ { "grantId", "event": "created | used | revoked | expired", "by": "dev_… | grt_…", "at": "RFC 3339", "taskId": "string?" } ]
  }
  ```
- A caller sees grants on devices of its own owner. `history` is filled only when asked for.

## Errors

| Code | HTTP | Meaning |
|---|---|---|
| 4140 | 404 | Request or grant not found, or not visible |
| 4141 | 409 | Already decided or expired |
| 4142 | 403 | Caller may not decide this request: another owner, or the device that raised it |
| 4143 | 403 | Caller may not grant: another owner, or the target device itself |
| 4144 | 400 | Target device is not a member of the session, expiry out of range or not a whole number, or a grant asked for a request outside a session |
| 4145 | 409 | Away cannot turn on: no device of the owner has notifications on |

## Security

- Scopes: `tasks:send` for `Request`, `Decide`, `Grant`, `RevokeGrant` and `SetAway`;
  `tasks:read` for `List`, `Get`, `Grants` and `Away`.
- Every decision, grant change and auto-approval goes to the audit log with the token `sub`,
  `jti` and time.
- MCP tools and CLI commands that decide, grant or revoke are described as "call only when the
  user asks", so an assistant does not call them on its own.
