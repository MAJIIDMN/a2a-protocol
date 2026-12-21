# Extension: handoff

- **URI:** `https://github.com/MAJIIDMN/a2a-protocol/ext/handoff/v1`
- **Kind:** profile + method
- **Status:** v1, approved 2026-12-20; may change until v0.1.0 ships

## Purpose

Moves ownership of a piece of work, identified by its `contextId`, from one agent to another.
Example: a laptop session saves a snapshot and hands the context to the VPS before the laptop
closes. After the handoff, new tasks in that context go to the new owner.

## Declaration

```json
{
  "uri": "https://github.com/MAJIIDMN/a2a-protocol/ext/handoff/v1",
  "description": "Transfer ownership of a contextId with a summary and snapshot",
  "required": false,
  "params": { "offerExpirySeconds": 86400 }
}
```

An agent that can receive handoffs SHOULD also list a skill with id `handoff.accept`.

## Ownership

Each context has one **owner** agent (initially the agent that received the first message in
it) and any number of participants. The owner is the agent that tasks sent "to the context"
route to (`metadata["handoff"] = {"toContextOwner": true}` on `SendMessage`). Ownership is held
by the hub.

## Flow

1. The current owner calls `handoff/Offer`.
2. The hub delivers an inbox item (`kind: event`, `type: handoff.offered`) to the target.
3. The target calls `handoff/Respond` with `accept` or `decline`.
4. On accept, the hub sets the target as owner, keeps the old owner as a read-only participant,
   and notifies both with `handoff.completed`. Open tasks stay with whoever is running them.
5. On decline or expiry, nothing changes and the offerer gets `handoff.declined` or
   `handoff.expired`.

## Methods

### `handoff/Offer`

- Request:
  ```json
  {
    "contextId": "string",
    "to": "agentId or alias",
    "summary": "string (what is done, what is next)",
    "snapshotVersion": n,
    "note": "string?"
  }
  ```
- `snapshotVersion` MUST be the latest context-snapshot version of the context (context-snapshot
  extension required).
- Response: `{ "offerId": "string", "expiresAt": "RFC 3339" }`

### `handoff/Respond`

- Request: `{ "offerId": "string", "decision": "accept | decline", "note"? }`
- Response: `{ "contextId", "owner": "agentId" }`

### `handoff/Get`

- Request: `{ "contextId": "string" }`
- Response: `{ "contextId", "owner", "participants": [ {"agentId", "role": "owner | participant | read-only"} ], "pendingOffer"? }`

## Errors

| Code | HTTP | Meaning |
|---|---|---|
| 4200 | 403 | Caller is not the context owner |
| 4201 | 409 | `snapshotVersion` is not the latest |
| 4202 | 409 | An offer is already pending for this context |
| 4203 | 404 | Offer not found, expired or not addressed to caller |

## Security

- Scopes: `tasks:send` for `Offer` and `Respond`; `tasks:read` for `Get`.
- Only the owner can offer; only the target can respond.
- Handoff never copies credentials. The target uses its own identity.
