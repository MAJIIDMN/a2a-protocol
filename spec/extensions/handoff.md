# Extension: handoff

- **URI:** `https://github.com/MAJIIDMN/a2a-protocol/ext/handoff/v1`
- **Kind:** profile + method
- **Status:** draft for v0.2.0 (v1 approved 2026-12-20; v0.2 hands off the lead of a session)

## Purpose

Moves the work in a session from one device to another. Example: the laptop saves a snapshot and
hands the session to the VPS before the laptop closes. After the handoff, messages sent to the
session's lead go to the VPS.

Handoff moves the **lead**, not the session's ownership. Ownership (who controls the join code
and members) changes only with `session/Transfer` in the [session extension](session.md).

## Declaration

```json
{
  "uri": "https://github.com/MAJIIDMN/a2a-protocol/ext/handoff/v1",
  "description": "Hand the lead of a session to another device with a summary and snapshot",
  "required": false,
  "params": { "offerExpirySeconds": 86400 }
}
```

A device that can receive handoffs SHOULD also list a skill with id `handoff.accept`.

## Lead

Each session has one **lead** device, held by the hub. At first it is the session's owner
device. A message sent with `metadata["handoff"] = {"toLead": true}` on `SendMessage` is routed to
the current lead, whatever endpoint it was sent to.

## Flow

1. The current lead calls `handoff/Offer`.
2. The hub delivers an inbox item (`kind: event`, `type: handoff.offered`) to the target.
3. The target calls `handoff/Respond` with `accept` or `decline`.
4. On accept, the hub sets the target as lead and notifies both with `handoff.completed`. The old
   lead stays a member. Open tasks stay with whoever is running them.
5. On decline or expiry, nothing changes and the offerer gets `handoff.declined` or
   `handoff.expired`.

## Who can be the target

The target MUST be one of:

- a member of the session, or
- a device of the same owner as the lead. On accept, the hub adds it to the session as a member.

Any other device gives error 4204. Handoff never lets a device bring in another owner's device;
that takes the join code.

## Methods

### `handoff/Offer`

- Request:
  ```json
  {
    "contextId": "ses_… or session name",
    "to": "device ID or name",
    "summary": "string (what is done, what is next)",
    "snapshotVersion": n,
    "note": "string?"
  }
  ```
- `snapshotVersion` MUST be the latest context-snapshot version of the session (context-snapshot
  extension required).
- Response: `{ "offerId": "string", "expiresAt": "RFC 3339" }`

### `handoff/Respond`

- Request: `{ "offerId": "string", "decision": "accept | decline", "note"? }`
- Response: `{ "contextId", "lead": "dev_…", "leadName": "string" }`

### `handoff/Get`

- Request: `{ "contextId": "ses_… or session name" }`
- Response: `{ "contextId", "lead", "leadName", "pendingOffer"? }`
- Members come from `session/Members`.

## Errors

| Code | HTTP | Meaning |
|---|---|---|
| 4200 | 403 | Caller is not the session's lead |
| 4201 | 409 | `snapshotVersion` is not the latest |
| 4202 | 409 | An offer is already pending for this session |
| 4203 | 404 | Offer not found, expired or not addressed to caller |
| 4204 | 403 | Target is neither a member nor a device of the lead's owner |

## Security

- Scopes: `tasks:send` for `Offer` and `Respond`; `tasks:read` for `Get`.
- Only the lead can offer; only the target can respond. Callers must be members of the session,
  except a same-owner target responding to an offer.
- If the lead leaves or is revoked, the lead moves to the session's owner device.
- Handoff never copies credentials. The target uses its own identity.
