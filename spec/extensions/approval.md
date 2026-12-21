# Extension: approval

- **URI:** `https://github.com/MAJIIDMN/a2a-protocol/ext/approval/v1`
- **Kind:** profile + method
- **Status:** draft for v0.2.0 (v1 approved 2026-12-20; v0.2 replaces the `approve` scope with an
  owner check and adds auto-approve grants)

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

### `approval/Decide`

- Request: `{ "requestId": "string", "decision": "approve | reject", "note": "string"? }`
- Response: the updated core `Task`.
- Effects:
  - **approve**: the hub records the decision and delivers a `Message` to the working device in
    the same task with `metadata["approval"] = {"requestId", "decision": "approve", "decidedBy",
    "decidedAt", "note"}`. The device continues and moves the task to `TASK_STATE_WORKING`.
  - **reject**: the task ends as `TASK_STATE_REJECTED` with the note in the status message.
- A request can be decided once. Later calls return error 4141.

## Timeout

When `expiresAt` passes without a decision the hub ends the task as `TASK_STATE_CANCELED` with
`metadata["approval"] = {"requestId", "decision": "expired"}`.

## Auto-approve

A **grant** lets one device run one action in one session without asking. Grants exist only
because an owner asked for one: no method lets a device request a grant, and the hub never
creates one from a suggestion.

```json
Grant {
  "grantId": "grt_b8d3k5w2q7ny",
  "sessionId": "ses_…",
  "sessionName": "majiid/job-hunt",
  "deviceId": "dev_…",               // the device whose action is approved
  "deviceName": "majiid.vps",
  "action": "git.push",
  "grantedBy": "dev_…",
  "grantedByName": "majiid.laptop",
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
working device sees the same approve message as for a human decision.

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
| 4144 | 400 | Target device is not a member of the session, or expiry is in the past |

## Security

- Scopes: `tasks:send` for `Decide`, `Grant` and `RevokeGrant`; `tasks:read` for `List` and
  `Grants`.
- Every decision, grant change and auto-approval goes to the audit log with the token `sub`,
  `jti` and time.
- MCP tools and CLI commands that decide, grant or revoke are described as "call only when the
  user asks", so an assistant does not call them on its own.
