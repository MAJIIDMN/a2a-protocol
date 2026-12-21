# Extension: directory

- **URI:** `https://github.com/MAJIIDMN/a2a-protocol/ext/directory/v1`
- **Kind:** method + data
- **Status:** v1, approved 2026-12-20; may change until v0.1.0 ships

## Purpose

A2A defines how to fetch one Agent Card from a known URL but has no registry. This extension lets
an authenticated agent list and look up the agents it is allowed to reach, by agent id.

## Declaration

On the hub card:

```json
{
  "uri": "https://github.com/MAJIIDMN/a2a-protocol/ext/directory/v1",
  "description": "Private directory of agents reachable through this hub",
  "required": false,
  "params": { "maxPageSize": 100 }
}
```

## Data

```json
DirectoryEntry {
  "agentId": "laptop.job-hunt",
  "card": { core AgentCard },
  "cardUrl": "https://hub.example.com/agents/laptop.job-hunt/.well-known/agent-card.json",
  "hosted": true,
  "groups": ["laptop", "all"],
  "aliases": [],
  "presence": "online | busy | away | offline | unknown",
  "updatedAt": "RFC 3339"
}
```

`presence` is filled only when the presence extension is enabled; otherwise `unknown`.

## Visibility

The hub decides what each caller sees, never the caller. Default rule: an agent sees every
enabled agent that shares at least one group with it. Admins (`admin` scope) see all agents,
including disabled ones (`"disabled": true` in the entry).

## Methods

### `directory/List`

- Request: `{ "group": "string"?, "query": "string"?, "pageSize": 1..100?, "pageToken": "string"? }`
  - `query` matches agent id, card `name`, `description` and skill tags (case-insensitive).
- Response: `{ "entries": [DirectoryEntry], "nextPageToken": "string"? }`

### `directory/Get`

- Request: `{ "agentId": "string" }` (aliases accepted, for example `vps`)
- Response: `DirectoryEntry`

### `directory/Resolve`

Resolves several ids or aliases at once (used before group sends).

- Request: `{ "agentIds": ["string"] }`
- Response: `{ "entries": [DirectoryEntry], "missing": ["string"] }`

## Errors

| Code | HTTP | Meaning |
|---|---|---|
| 4120 | 404 | Agent not found or not visible to caller (same error, so ids cannot be probed) |
| 4121 | 400 | Bad page token or page size |

## Security

- Scope: `directory:read`.
- Cards in responses keep their signatures so clients can verify them before use.
- The directory never returns keys, tokens or policy files.
