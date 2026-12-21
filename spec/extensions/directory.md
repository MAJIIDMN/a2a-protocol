# Extension: directory

- **URI:** `https://github.com/MAJIIDMN/a2a-protocol/ext/directory/v1`
- **Kind:** method + data
- **Status:** draft for v0.2.0 (v1 approved 2026-12-20; v0.2 lists devices instead of agents and
  drops groups and aliases)

## Purpose

A2A defines how to fetch one Agent Card from a known URL but has no registry. This extension lets
an authenticated device list and look up the devices it can see, by ID or name.

## Declaration

On the hub card:

```json
{
  "uri": "https://github.com/MAJIIDMN/a2a-protocol/ext/directory/v1",
  "description": "Private directory of devices reachable through this hub",
  "required": false,
  "params": { "maxPageSize": 100 }
}
```

## Data

```json
DirectoryEntry {
  "deviceId": "dev_3pq8r6n2ck5d",
  "deviceName": "majiid.laptop",
  "ownerId": "own_7k2m9q4xw3ab",
  "ownerHandle": "majiid",
  "card": { core AgentCard },
  "cardUrl": "https://hub.example.com/agents/dev_3pq8r6n2ck5d/.well-known/agent-card.json",
  "hosted": true,
  "sharedSessions": ["ses_…"],
  "presence": "online | busy | away | offline | unknown",
  "updatedAt": "RFC 3339"
}
```

`sharedSessions` lists the sessions the entry's device shares with the caller. `presence` is
filled only when the presence extension is enabled; otherwise `unknown`.

## Visibility

The hub decides what each caller sees, never the caller. The rule is in
[identity.md](../identity.md#visibility): devices of the caller's own owner and devices it shares
a session with.

## Methods

### `directory/List`

- Request: `{ "session": "ID or name"?, "query": "string"?, "pageSize": 1..100?, "pageToken": "string"? }`
  - `session` limits the list to members of that session.
  - `query` matches device name, card `name`, `description` and skill tags (case-insensitive).
- Response: `{ "entries": [DirectoryEntry], "nextPageToken": "string"? }`

### `directory/Get`

- Request: `{ "device": "ID or name" }`
- Response: `DirectoryEntry`

### `directory/Resolve`

Resolves several IDs or names at once.

- Request: `{ "devices": ["string"] }`
- Response: `{ "entries": [DirectoryEntry], "missing": ["string"], "ambiguous": [ { "value", "candidates": [ {"id", "name"} ] } ] }`

## Errors

| Code | HTTP | Meaning |
|---|---|---|
| 4120 | 404 | Device not found or not visible to caller (same error, so IDs and names cannot be probed) |
| 4121 | 400 | Bad page token or page size |

A short name that matches more than one visible device fails with the shared error 4010.

## Security

- Scope: `directory:read`.
- Cards in responses keep their signatures so clients can verify them before use.
- The directory never returns keys, tokens, enrollment codes, join codes or policy files.
