# Extension: device

- **URI:** `https://github.com/MAJIIDMN/a2a-protocol/ext/device/v1`
- **Kind:** method
- **Status:** draft for v0.2.0

## Purpose

Lets a device manage itself and the other devices of its owner: add a new device without SSH
access to the hub, list, rename, disable, and rotate its key. IDs, names and enrollment are
defined in [identity.md](../identity.md).

## Declaration

On the hub card:

```json
{
  "uri": "https://github.com/MAJIIDMN/a2a-protocol/ext/device/v1",
  "description": "Enroll and manage the devices of an owner",
  "required": false,
  "params": { "enrollmentCodeTtlSeconds": 86400 }
}
```

## Data

```json
Device {
  "deviceId": "dev_3pq8r6n2ck5d",
  "deviceName": "alice.laptop",
  "ownerId": "own_7k2m9q4xw3ab",
  "ownerHandle": "alice",
  "enrolledAt": "RFC 3339",
  "enrolledBy": "dev_… | admin",
  "disabled": false,
  "keyIds": ["string"]
}
```

## Methods

All methods act on devices of the caller's own owner. A device of another owner gives the same
"not found" error as one that does not exist.

### `device/IssueEnrollmentCode`

- Request: `{}`
- Response: `{ "code": "enr_…", "expiresAt": "RFC 3339", "requestId": "apr_…", "state": "pending" }`
- The code enrolls one new device for the caller's owner (see `POST /enroll` in
  [identity.md](../identity.md#post-enroll)). The code appears only in this response.
- The hub raises an approval request with action `device.add` and `risk: "high"` (see
  [approval.md](approval.md)). The code enrolls nothing until another device of the same owner
  approves that request; before that, and after a reject or expiry, `POST /enroll` answers
  `code_not_approved`. No grant decides `device.add`. This keeps an agent, which holds its device's
  key, from adding a device of its own and approving its own requests with it.
- An owner with a single device gets the next code from the hub admin (`a2a-hub owner code`).
- Clients pass the code on as an invite link, `{hubUrl}/enroll#{code}`. The code is the URL
  fragment, so a browser that opens the link does not send it. `GET /enroll` answers with a short
  plain-text page that says how to use the link; it needs no token and reveals nothing.

### `device/RevokeEnrollmentCode`

- Request: `{ "requestId": "apr_…" }`, from `device/IssueEnrollmentCode`
- Response: `{ "revoked": true }`, or `false` when the code was already used
- Ends the code at once, approved or not, and rejects its `device.add` request if it still waits.
  Any device of the same owner may call it. A code of another owner, or an admin code, gives 4263.

### `device/List`

- Request: `{ "includeDisabled": false }`
- Response: `{ "devices": [Device] }`

### `device/Rename`

- Request: `{ "device": "ID or name", "label": "string" }`
- Response: the updated `Device`.

### `device/Disable`

- Request: `{ "device": "ID or name" }`
- Response: the updated `Device`.
- Effects: the device's keys are revoked and its live tokens refused at once. Sessions it owns
  move to another device of the same owner (oldest enrolled first); with none left, the hub admin
  controls them until it transfers them. Its session memberships end.
- A device can disable itself. Disabling is final: re-enroll to come back.

### `device/RotateKey`

- Request: `{ "publicJwk": { public JWK }, "revokeOld": true }`
- Response: the updated `Device`.
- Acts on the caller only. The new key replaces the old one under the same key ID (the device
  ID), so the old key gets no new tokens. With `revokeOld` (the default) tokens issued under the
  old key stop at once; without it they run until they expire.

## Errors

| Code | HTTP | Meaning |
|---|---|---|
| 4260 | 404 | Device not found or not visible |
| 4261 | 409 | Label already used by another device of this owner |
| 4262 | 400 | Label breaks the name rule, or the key is not a supported public key |
| 4263 | 404 | No invite of the caller's owner has this `requestId` |

## Security

- Scope: `tasks:send` for every method.
- Every method call goes to the audit log with the caller's device ID.
- A leaked enrollment code enrolls one device for that owner; it expires in 24 hours. The owner
  sees the new device in `device/List` and can disable it.
