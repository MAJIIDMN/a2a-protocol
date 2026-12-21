# Extension: approval

- **URI:** `https://github.com/MAJIIDMN/a2a-protocol/ext/approval/v1`
- **Kind:** profile + method
- **Status:** v1, approved 2026-12-20; may change until v0.1.0 ships

## Purpose

Some delegated work must not run without a human saying yes: pushing code, editing files outside
the target repo, installing packages, changing firewall rules. This extension defines how a task
asks for approval, who may answer, and what happens on approve, reject or timeout. It uses the
core state `TASK_STATE_INPUT_REQUIRED`; it does not add states.

## Declaration

On any agent that may request approval:

```json
{
  "uri": "https://github.com/MAJIIDMN/a2a-protocol/ext/approval/v1",
  "description": "Pauses risky tasks until an authorized human approves",
  "required": false,
  "params": { "defaultExpirySeconds": 86400 }
}
```

The hub declares it too, because it stores requests and accepts decisions.

## Requesting approval

The agent doing the work moves the task to `TASK_STATE_INPUT_REQUIRED` with a status message
whose metadata holds:

```json
"metadata": {
  "approval": {
    "requestId": "string",
    "action": "git.push",
    "summary": "Push 2 commits to MAJIIDMN/mcp-open-data main",
    "details": { "repo": "...", "commits": ["abc123", "def456"], "diffStat": "+40 -3" },
    "risk": "low | medium | high",
    "expiresAt": "RFC 3339",
    "approvers": ["owner"],
    "requestedBy": "vps.generic-kits"
  }
}
```

- `action` is a dotted name from the requesting agent's policy (for example `git.push`,
  `fs.write_outside_repo`, `pkg.install`, `net.open_port`).
- `approvers` lists principals, not agents. Phase 1 has one principal, `owner`. A principal acts
  through any agent whose token carries the `approve` scope.
- The status message `parts` carry the same summary as text so clients without this extension
  still show something useful.

## Methods

### `approval/List`

- Request: `{ "state": "pending | decided | expired"?, "pageSize"?, "pageToken"? }`
- Response: `{ "requests": [ApprovalRequest], "nextPageToken"? }` where `ApprovalRequest` is the
  metadata object above plus `taskId`, `contextId`, `state`, `decision`?.

### `approval/Decide`

- Request: `{ "requestId": "string", "decision": "approve | reject", "note": "string"? }`
- Response: the updated core `Task`.
- Effects:
  - **approve**: the hub records the decision and delivers a `Message` to the working agent in
    the same task with `metadata["approval"] = {"requestId", "decision": "approve", "decidedBy",
    "decidedAt", "note"}`. The agent continues and moves the task to `TASK_STATE_WORKING`.
  - **reject**: the task ends as `TASK_STATE_REJECTED` with the note in the status message.
- A request can be decided once. Later calls return error 4141.

## Timeout

When `expiresAt` passes without a decision the hub ends the task as `TASK_STATE_CANCELED` with
`metadata["approval"] = {"requestId", "decision": "expired"}`.

## Errors

| Code | HTTP | Meaning |
|---|---|---|
| 4140 | 404 | Request not found or not visible |
| 4141 | 409 | Already decided or expired |
| 4142 | 403 | Caller is not an approver for this request |

## Security

- Scopes: `approve` for `approval/Decide`; `tasks:read` for `approval/List` (callers see
  requests in their own contexts; `approve` holders see all pending requests).
- The sender of a task can never approve its own risky action unless it also holds `approve`.
  In phase 1 only the owner's own sessions get `approve`.
- Every decision is written to the audit log with the token `sub`, `jti` and time.
