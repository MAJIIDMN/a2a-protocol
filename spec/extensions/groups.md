# Extension: groups

- **URI:** `https://github.com/MAJIIDMN/a2a-protocol/ext/groups/v1`
- **Kind:** method
- **Status:** v1, approved 2026-12-20; may change until v0.1.0 ships

## Purpose

Named sets of agents, used for two things: visibility (the directory shows agents that share a
group) and fan-out (send one message to every member, for example "all VPS agents, run
workspace.sync").

## Declaration

On the hub card:

```json
{
  "uri": "https://github.com/MAJIIDMN/a2a-protocol/ext/groups/v1",
  "description": "Named groups of agents and fan-out messaging",
  "required": false,
  "params": { "maxFanOut": 50 }
}
```

## Data

```json
Group {
  "groupId": "vps",
  "description": "string",
  "members": ["vps.job-hunt", "vps.generic-kits"],
  "sendPolicy": "members | admins"   // who may groups/Send to it
}
```

## Methods

### `groups/List`

- Request: `{}`
- Response: `{ "groups": [Group] }` (groups the caller belongs to; admins see all)

### `groups/Send`

- Request:
  ```json
  {
    "groupId": "string",
    "message": { core Message, without taskId },
    "excludeSelf": true
  }
  ```
- The hub resolves members the caller may reach, then performs one core `SendMessage` per member.
  Each resulting task gets `metadata["groups"] = {"groupSendId", "groupId"}`; each member gets
  its own `contextId` unless `message.contextId` is set, in which case all members join it.
- Response: `{ "groupSendId": "string", "tasks": [ {"agentId", "taskId"} ], "skipped": [ {"agentId", "reason"} ] }`

### `groups/Status`

- Request: `{ "groupSendId": "string" }`
- Response: `{ "tasks": [ {"agentId", "taskId", "state"} ] }`

### Admin methods

`groups/Create`, `groups/Update`, `groups/Delete`, `groups/AddMembers`, `groups/RemoveMembers`
(scope `admin`). Request and response shapes follow `Group`.

## Errors

| Code | HTTP | Meaning |
|---|---|---|
| 4240 | 404 | Group not found or not visible |
| 4241 | 403 | Caller may not send to this group |
| 4242 | 413 | Group larger than `maxFanOut` |

## Security

- Scopes: `directory:read` for `List`; `tasks:send` for `Send` and `Status`; `admin` for changes.
- Fan-out obeys each member's own policy: auto-run is decided by the receiver, as with any task.
- Rate limits count each member delivery as one request for the sender.
