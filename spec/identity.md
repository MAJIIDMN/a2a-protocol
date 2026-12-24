# Identity: owners, devices and enrollment

- **Status:** draft for v0.2.0
- **Applies to:** every hub endpoint and extension

## Purpose

v0.1 made every (machine, project) pair its own agent, each with its own key registered by hand.
v0.2 splits identity from topic:

- An **owner** is a person. Owners own devices and sessions.
- A **device** is one runtime with one key: a laptop, a server, an IDE. A device is the A2A agent.
- A **session** is what devices work on together. It is the A2A context and is defined in the
  [session extension](extensions/session.md).

This document defines IDs, names, enrollment, tokens and visibility. The device methods are in
the [device extension](extensions/device.md).

## IDs

Every owner, device, session and grant has an ID made by the hub:

| Object | Format | Example |
|---|---|---|
| Owner | `own_` + 12 characters | `own_7k2m9q4xw3ab` |
| Device | `dev_` + 12 characters | `dev_3pq8r6n2ck5d` |
| Session | `ses_` + 12 characters | `ses_x4f7h2m9a6tv` |
| Grant | `grt_` + 12 characters | `grt_b8d3k5w2q7ny` |

The 12 characters are lowercase RFC 4648 base32 (`a-z`, `2-7`) from a random source. IDs never
change and are never reused. Tokens, storage, routing and authorization use IDs only.

Task, message, item and file IDs stay opaque strings, as in v0.1.

## Names

Names are labels for people. They map to IDs and can be renamed.

| Object | Form | Rule | Unique |
|---|---|---|---|
| Owner handle | `alice` | `[a-z][a-z0-9-]{1,31}` | on the hub |
| Device name | `<handle>.<label>` | label `[a-z0-9][a-z0-9.-]{0,62}`, may contain dots (`budi.laptop.kantor`) | label per owner |
| Session name | `<handle>/<slug>` | slug `[a-z0-9][a-z0-9-]{0,62}` | slug per owner |

The `<handle>` part of a device or session name is the handle of its owner, so renaming an owner
renames the device and session names with it.

### Resolution

Every method that takes a device or session accepts an ID or a name. The hub resolves names only
among objects the caller can see (see [Visibility](#visibility)):

1. A value with an ID prefix (`dev_`, `ses_`) is looked up as an ID.
2. A full name (`alice.laptop`, `alice/job-hunt`) is looked up as a name.
3. A short name, the label or slug alone (`laptop`, `job-hunt`), matches visible objects with that
   label or slug. One match resolves. More than one match fails with error `4010`, whose `data`
   lists the candidates as `[{"id", "name"}]`. The caller retries with a full name or an ID.

An object that does not exist and one the caller cannot see give the same "not found" error, so
names and IDs cannot be probed.

Responses always return both: `"deviceId": "dev_…", "deviceName": "alice.laptop"`.

## Owners

Only the hub admin creates owners, with the admin CLI (`a2a-admin owner create <handle>`). There
is no open sign-up. Creating an owner prints the first enrollment code for that owner.

An owner has no key of its own. It acts through its devices, and all devices of one owner have
equal rights.

The hub admin is the operator of the hub process, acting through the admin CLI on the server. It
is not an owner and holds no device.

## Enrollment

A device joins the hub with an **enrollment code**:

- Issued by the hub admin (first device of an owner) or by any enrolled device of the same owner
  (`device/IssueEnrollmentCode`). A code a device issued works only after another device of the
  owner approves its `device.add` request.
- One use. Expires 24 hours after it is issued.
- At least 128 bits from a random source. The hub stores only its SHA-256 hash and compares in
  constant time.
- Printed as `enr_` followed by 26 base32 characters.

### `POST /enroll`

A public endpoint, outside JSON-RPC. The device generates its key pair locally and sends only the
public key.

Request:

```json
{
  "code": "enr_…",
  "label": "laptop",
  "publicJwk": { "kty": "OKP", "crv": "Ed25519", "x": "…" }
}
```

Response `201`:

```json
{
  "deviceId": "dev_3pq8r6n2ck5d",
  "deviceName": "alice.laptop",
  "ownerId": "own_7k2m9q4xw3ab",
  "ownerHandle": "alice",
  "hubUrl": "https://hub.example.com",
  "tokenEndpoint": "https://hub.example.com/oauth/token"
}
```

The hub refuses, with `400` and `{"error": "<code>"}`:

| Error | When |
|---|---|
| `invalid_code` | Unknown, used or expired code (one error for all three) |
| `code_not_approved` | A device issued the code and no other device has approved it (yet) |
| `invalid_key` | Not an Ed25519 or P-256 public key, or the JWK has a private part (`d`) |
| `invalid_label` | Label breaks the name rule |
| `name_taken` | The owner already has a device with this label |

The hub rate-limits `/enroll` per client address. Every enrollment, success or failure, goes to
the audit log.

## Tokens

Authentication works as in v0.1 (OAuth 2.0 client credentials with `private_key_jwt`), with the
device ID in place of the agent ID:

- The client assertion has `iss` = `sub` = device ID and the header `kid` = device ID.
- The access token `sub` is the device ID. The token also carries `owner` = owner ID.
- Names never appear in tokens and never decide authorization.

Every enrolled device gets the scopes `tasks:send`, `tasks:read`, `directory:read` and
`artifacts:write`. The v0.1 `approve` scope is gone: who may approve is decided by ownership (see
the [approval extension](extensions/approval.md)). `admin` is not granted to devices.

A disabled device, or a device of a disabled owner, gets no new tokens, and its live tokens are
refused at once.

## Visibility

A device sees:

- every enabled device of its own owner, and
- every enabled device it shares a session with.

Visibility applies to the directory, presence, name resolution and message routing. A device can
send a message only to a device it can see, inside a session both belong to (see the
[session extension](extensions/session.md)).

## Hosted device addressing

Each device has an Agent Card and endpoint on the hub, addressed by ID. The paths keep the v0.1
shape, with the device ID in place of the agent ID:

- Agent Card: `https://<hub>/agents/<deviceId>/.well-known/agent-card.json`
- A2A endpoint (JSON-RPC): `https://<hub>/agents/<deviceId>/a2a`

The card's `name` is the device name. The hub signs hosted cards with its own key.

## Admin CLI

`a2a-admin` on the hub server covers what no device may do:

- `owner create <handle>`, `owner list`, `owner disable <handle>`, `owner code <handle>` (new
  enrollment code)
- `device list`, `device disable <device>`
- `key revoke <device>`, `token revoke <jti>`
- `session list`
- `retention run`

## Errors

Shared by every extension:

| Code | HTTP | Meaning |
|---|---|---|
| 4001 | 401 | Not authenticated |
| 4003 | 403 | Authenticated but not allowed |
| 4010 | 409 | Short name matches more than one visible object; `data.candidates` lists them |
