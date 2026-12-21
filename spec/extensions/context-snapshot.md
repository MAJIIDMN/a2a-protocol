# Extension: context-snapshot

- **URI:** `https://github.com/MAJIIDMN/a2a-protocol/ext/context-snapshot/v1`
- **Kind:** profile + method
- **Status:** draft for v0.2.0 (v1 approved 2026-12-20; v0.2 scopes snapshots to sessions)

## Purpose

A session has state that is not code: the goal, decisions made, what is done, what is open. This
extension stores that state as a versioned **snapshot** attached to the session (its `contextId`),
so another device can continue from it. Snapshots
are A2A artifacts; nothing outside the core data model is invented.

Project rules that should live with the code (build commands, conventions) belong in the repo's
`AGENTS.md`, not in snapshots.

## Declaration

```json
{
  "uri": "https://github.com/MAJIIDMN/a2a-protocol/ext/context-snapshot/v1",
  "description": "Versioned working-state snapshots per contextId",
  "required": false,
  "params": { "maxSnapshotBytes": 262144, "historyLimit": 50 }
}
```

## Snapshot format

A snapshot is a core `Artifact`:

```json
{
  "artifactId": "snap-<contextId>-v3",
  "name": "context snapshot v3",
  "parts": [ { "text": "# Session: job-hunt\n...", "mediaType": "text/markdown" } ],
  "metadata": {
    "contextSnapshot": {
      "contextId": "ses_…",
      "version": 3,
      "parentVersion": 2,
      "author": "dev_…",
      "authorName": "majiid.laptop",
      "createdAt": "RFC 3339",
      "reason": "session-end | handoff | manual | import",
      "title": "job-hunt"
    }
  }
}
```

Media type of the content: `application/vnd.a2a.context-snapshot+markdown` in
`metadata.contextSnapshot.mediaType`; the part itself uses `text/markdown` so any client can show
it.

Recommended sections in the markdown: Goal, Current state, Decisions, Open items, Rules,
Pointers (repos, files, URLs). Secrets MUST NOT be written into snapshots.

## Methods

### `context/Snapshot`

Saves a new version.

- Request: `{ "contextId": "string", "parentVersion": n | null, "title"?, "reason", "markdown": "string" }`
- `parentVersion` MUST equal the current latest version (`null` for the first snapshot).
  Otherwise the hub rejects the save with 4161 and returns the latest version so the caller can
  merge. This stops two agents from silently overwriting each other.
- Response: the stored snapshot `Artifact`.
- Effect: the other members of the session receive an inbox item or push notification of type
  `context.snapshot.created` with `{contextId, version, author}`.

### `context/Latest`

- Request: `{ "contextId": "ID or session name" }` or `{ "title": "string" }` (latest snapshot
  with that title in any session the caller is a member of)
- Response: the snapshot `Artifact`, or error 4160.

### `context/History`

- Request: `{ "contextId": "string", "pageSize"?, "pageToken"? }`
- Response: `{ "snapshots": [ metadata only, newest first ], "nextPageToken"? }`

### `context/Get`

- Request: `{ "contextId": "string", "version": n }`
- Response: the snapshot `Artifact`.

## Errors

| Code | HTTP | Meaning |
|---|---|---|
| 4160 | 404 | No snapshot / context not visible |
| 4161 | 409 | `parentVersion` is stale; `data.latestVersion` holds the current one |
| 4162 | 413 | Snapshot larger than `maxSnapshotBytes` |
| 4163 | 422 | Possible secret detected in the snapshot |

## Security

- Scopes: `tasks:read` to read, `tasks:send` to save.
- Only members of the session can read or write its snapshots. A revoked member loses access at
  once; snapshots it wrote stay in the history.
- Hubs SHOULD scan snapshots for obvious secrets (private key headers, common token prefixes)
  and reject them with error 4163.
