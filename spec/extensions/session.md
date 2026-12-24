# Extension: session

- **URI:** `https://github.com/MAJIIDMN/a2a-protocol/ext/session/v1`
- **Kind:** profile + method
- **Status:** draft for v0.2.0

## Purpose

A session is a topic that devices work on together, such as `alice/job-hunt`. It is the A2A
context: the session ID is the `contextId` of every task in it. Devices join with a join code,
and the device that owns the session decides who stays in.

Sessions replace the v0.1 groups and the v0.1 rule that whoever sent or received a message in a
context could see it. IDs and names follow [identity.md](../identity.md).

## Declaration

On the hub card:

```json
{
  "uri": "https://github.com/MAJIIDMN/a2a-protocol/ext/session/v1",
  "description": "Sessions that devices join with a code; the session ID is the contextId",
  "required": false,
  "params": { "joinCodeTtlSeconds": 604800, "maxJoinCodeTtlSeconds": 2592000 }
}
```

## Data

```json
Session {
  "sessionId": "ses_x4f7h2m9a6tv",
  "sessionName": "alice/job-hunt",
  "ownerDeviceId": "dev_…",
  "ownerDeviceName": "alice.laptop",
  "role": "owner | member",          // the caller's role
  "createdAt": "RFC 3339",
  "joinedAt": "RFC 3339"              // when the caller joined
}

Member {
  "deviceId": "dev_…",
  "deviceName": "budi.laptop",
  "role": "owner | member",
  "joinedAt": "RFC 3339"
}
```

## Roles

The **owner device** created the session or received it by transfer. It can:

- see the join code's expiry and rotate the code,
- revoke members,
- rename the session,
- transfer ownership to another member.

A **member** can send messages and read tasks in the session, save and read snapshots, upload and
read artifacts, and leave. The owner device is also a member.

When the owner device is disabled, ownership moves to another member device of the same owner,
oldest enrolled first. With none left, the hub admin controls the session until it transfers it
with the admin CLI.

## Join codes

- One live code per session. It works for any number of devices until it expires or is rotated.
- At least 128 bits from a random source, printed as `join_` followed by 26 base32 characters.
- The hub stores only its SHA-256 hash and compares in constant time. The plain code appears only
  in the response that creates it (`session/Create` or a rotating `session/Code`). A lost code
  cannot be shown again; the owner rotates to get a new one, and existing members stay.
- Default expiry `joinCodeTtlSeconds` (7 days), at most `maxJoinCodeTtlSeconds`.
- Joining with a live code makes the device a member at once. Every join goes to the audit log,
  and the owner device gets an inbox item `kind: event`, `type: session.joined`, with
  `{sessionId, deviceId, deviceName}`.
- A revoked device cannot rejoin with the code that was live when it was revoked. It can join
  again only with a code created after the revocation.
- Clients pass the code on as a join link, `{hubUrl}/join#{code}`, and accept either form when
  joining. A client refuses a link whose hub is not the one it is enrolled on. `GET /join`
  answers with a short plain-text page that says how to use the link, without a token.

The code grants access to the session only. Messages are not end-to-end encrypted: the hub
operator can read them.

## Messages in a session

This extension is a profile on the core `SendMessage` and `SendStreamingMessage`:

- A message to a hosted device MUST carry `contextId` set to a session ID.
- The caller and the target device MUST both be members of that session.
- A message without `contextId` fails with 4285. The hub never creates a session on its own; the
  error `data.hint` tells the caller to create or join one.
- The sender reads and cancels its task with the core methods (`GetTask`, `SubscribeToTask`,
  `CancelTask`); the target works on it through its inbox. Other members see the session's
  snapshots and artifacts, not each other's tasks.

Every other extension that takes a `contextId` checks membership of that session instead of the
v0.1 participant rule. Each extension document says how.

## Methods

Methods take a session as an ID or a name (`session` field), resolved as in
[identity.md](../identity.md#resolution) among sessions the caller is a member of.

### `session/Create`

- Request: `{ "slug": "string" }`
- Response: `{ "session": Session, "code": "join_…", "codeExpiresAt": "RFC 3339" }`
- The caller becomes owner and first member. The name is `<caller's owner handle>/<slug>`.

### `session/Get`

- Request: `{ "session": "ID or name" }`
- Response: `Session`

### `session/List`

- Request: `{ "includeArchived": false }`
- Response: `{ "sessions": [Session] }`, the sessions the caller is a member of. Archived ones
  appear only with `includeArchived`, with `archivedAt` set.

### `session/Join`

- Request: `{ "code": "join_…" }`
- Response: `Session`
- Joining a session the caller is already in returns it unchanged.

### `session/Leave`

- Request: `{ "session": "ID or name" }`
- Response: `{}`
- The owner device must transfer ownership first (error 4287).

### `session/Members`

The access recap of a session.

- Request: `{ "session": "ID or name" }`
- Response, for every member:
  ```json
  { "members": [Member] }
  ```
- The owner device also gets:
  ```json
  {
    "codeExpiresAt": "RFC 3339 | null",
    "codeCreatedAt": "RFC 3339 | null",
    "revoked": [ { "deviceId", "deviceName", "revokedAt", "revokedBy" } ]
  }
  ```

### `session/Code` (owner)

- Request: `{ "session": "ID or name", "rotate": false, "expiresInSeconds": n? }`
- Without `rotate`: `{ "codeExpiresAt", "codeCreatedAt" }`. The plain code is not returned.
- With `rotate`: the old code stops working, and the response is
  `{ "code": "join_…", "codeExpiresAt", "codeCreatedAt" }`. Existing members stay.

### `session/Revoke` (owner)

- Request: `{ "session": "ID or name", "device": "ID or name" }`
- Response: `{ "members": [Member] }`
- The device is cut off at once from the session's tasks, snapshots, artifacts and inbox items.
  Its grants in the session are revoked and pending handoff offers to or from it are canceled,
  also when it leaves by itself. What it sent stays in the history. The owner device cannot
  revoke itself.

### `session/Rename` (owner)

- Request: `{ "session": "ID or name", "slug": "string" }`
- Response: `Session`. The session ID does not change.

### `session/Transfer` (owner)

- Request: `{ "session": "ID or name", "device": "ID or name" }`
- Response: `Session`
- The target must be a member. The name's handle follows the new owner device's owner
  (`alice/notes` becomes `budi/notes`); if that owner already has a session with the slug, the
  transfer fails with 4284 and the session must be renamed first.

### `session/Archive` (owner)

- Request: `{ "session": "ID or name", "restore": false }`
- Response: `Session`, with `archivedAt` while archived.
- An archived session keeps its members and history, but nobody can use it: it disappears from
  `session/List`, messages and joins fail as for a non-member (4283, 4281), and devices that
  share only that session stop seeing each other. Archiving also clears the join code.
  Inbox items of the session that still wait stay stored but leave `inbox/Poll`, `inbox/Subscribe`,
  `inbox/Summary` and `inbox/Stats` until the session is restored.
- With `restore: true` it becomes usable again with the same members. The caller names it, since
  an archived session is not in the list a short name resolves against.
- Archiving an archived session, or restoring a live one, fails with 4289.

## Errors

| Code | HTTP | Meaning |
|---|---|---|
| 4280 | 404 | Session not found or caller is not a member (one error for both) |
| 4281 | 400 | Join code unknown, expired or rotated (one error for all three) |
| 4282 | 403 | Caller is a member but not the owner device |
| 4283 | 403 | Target device is not a member of the session |
| 4284 | 409 | Slug already used by a session of this owner |
| 4285 | 400 | Message has no `contextId`; `data.hint` says to create or join a session |
| 4286 | 400 | Slug breaks the name rule, or expiry above `maxJoinCodeTtlSeconds` |
| 4287 | 409 | The owner device cannot leave or revoke itself; transfer first |
| 4288 | 403 | Device was revoked and the code predates the revocation |
| 4289 | 409 | Session is already archived, or already live when restoring |

## Security

- Scopes: `tasks:read` for `Get`, `List` and `Members`; `tasks:send` for the rest.
- Join codes carry 128 random bits, so guessing one is not practical; the hub's per-device rate
  limit also applies to `session/Join`.
- Owner-only methods check the caller's device ID against the owner device, never a name.
- Every create, join, leave, revoke, rotate, rename and transfer goes to the audit log.
