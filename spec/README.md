# a2a-protocol extension specifications

Status: **draft for v0.8.0**. v0.1.x implements the v1 documents approved on 2026-12-20; v0.2
replaced per-project agents with owners, devices and sessions; v0.5 adds `budget` and `schedule`
and lets an owner archive a session; v0.6 adds `push` and an approval app for phones; v0.7 adds
approval requests without a task, grant answers and the owner's away switch to `approval`; v0.8
adds task notes to `push`.

These documents define the extensions that `a2a-protocol` adds to
[A2A v1.0.1](https://a2a-protocol.org/latest/specification/). The core protocol is not changed:
everything here follows the rules in the A2A
[extensions topic](https://a2a-protocol.org/latest/topics/extensions/).

Start with [identity.md](identity.md): owners, devices, IDs, names, enrollment, tokens and
visibility. Every extension builds on it.

| Extension | URI | Kind | Document |
|---|---|---|---|
| device | `https://github.com/MAJIIDMN/a2a-protocol/ext/device/v1` | method | [device.md](extensions/device.md) |
| session | `https://github.com/MAJIIDMN/a2a-protocol/ext/session/v1` | profile + method | [session.md](extensions/session.md) |
| inbox | `https://github.com/MAJIIDMN/a2a-protocol/ext/inbox/v1` | method | [inbox.md](extensions/inbox.md) |
| directory | `https://github.com/MAJIIDMN/a2a-protocol/ext/directory/v1` | method + data | [directory.md](extensions/directory.md) |
| approval | `https://github.com/MAJIIDMN/a2a-protocol/ext/approval/v1` | profile + method | [approval.md](extensions/approval.md) |
| context-snapshot | `https://github.com/MAJIIDMN/a2a-protocol/ext/context-snapshot/v1` | profile + method | [context-snapshot.md](extensions/context-snapshot.md) |
| presence | `https://github.com/MAJIIDMN/a2a-protocol/ext/presence/v1` | method + data | [presence.md](extensions/presence.md) |
| handoff | `https://github.com/MAJIIDMN/a2a-protocol/ext/handoff/v1` | profile + method | [handoff.md](extensions/handoff.md) |
| artifact-store | `https://github.com/MAJIIDMN/a2a-protocol/ext/artifact-store/v1` | method | [artifact-store.md](extensions/artifact-store.md) |
| budget | `https://github.com/MAJIIDMN/a2a-protocol/ext/budget/v1` | method | [budget.md](extensions/budget.md) |
| schedule | `https://github.com/MAJIIDMN/a2a-protocol/ext/schedule/v1` | method | [schedule.md](extensions/schedule.md) |
| push | `https://github.com/MAJIIDMN/a2a-protocol/ext/push/v1` | method | [push.md](extensions/push.md) |

The v0.1 `groups` extension is removed in v0.2: sessions decide who sees whom.

## Common conventions

The key words MUST, SHOULD and MAY are used as in RFC 2119.

### Declaration and activation

- A server that supports an extension MUST list it in `AgentCard.capabilities.extensions` as an
  `AgentExtension` with the URI above, a `description`, `required: false` unless stated, and the
  `params` defined in the extension document.
- A client activates extensions per request with the `A2A-Extensions` header (comma-separated
  URIs), as the core spec defines. The server echoes the URIs it applied in the response
  `A2A-Extensions` header.
- A request that calls an extension method without activating that extension MUST fail with
  JSON-RPC error `-32601` (method not found).
- Every request also carries `A2A-Version: 1.0`.

### Where custom data goes

The core spec forbids extensions from adding fields to core objects or values to core enums.
So:

- Custom data on `Message`, `Task`, `TaskStatus`, `Artifact` and `Part` goes in their
  `metadata` map, under a key named after the extension (for example `metadata["approval"]`).
- Extension substates reuse the 8 core task states and describe the detail in
  `TaskStatus.message.metadata`.

### New methods

- JSON-RPC method names are `<extension>/<Method>`, for example `inbox/Poll`.
- Each method also has an HTTP+JSON binding: `POST /ext/<extension>/<method-in-kebab-case>`
  (for example `POST /ext/inbox/poll`), with the same request and response bodies as the
  JSON-RPC `params` and `result`. Streaming methods use SSE on the same path.
- Request and response field names are camelCase, as in the core JSON binding.
- Timestamps are RFC 3339 strings in UTC. Owner, device, session and grant IDs follow
  [identity.md](identity.md#ids); other IDs are opaque strings (UUIDv7 recommended).
- A field that names a device or session accepts an ID or a name, resolved as in
  [identity.md](identity.md#resolution). Responses return both.

### Errors

Extension errors use JSON-RPC application codes outside the reserved range, one block per
extension. The HTTP binding maps them to the status shown in each document and returns
`{"error": {"code", "message", "data"}}`.

| Block | Extension |
|---|---|
| 4100-4119 | inbox |
| 4120-4139 | directory |
| 4140-4159 | approval |
| 4160-4179 | context-snapshot |
| 4180-4199 | presence |
| 4200-4219 | handoff |
| 4220-4239 | artifact-store |
| 4240-4259 | reserved (v0.1 groups) |
| 4260-4279 | device |
| 4280-4299 | session |
| 4300-4319 | budget |
| 4320-4339 | schedule |
| 4400-4419 | push |

Shared errors that every extension can return: core `-32001`-style A2A errors where they apply,
`4003` when an authenticated device may not do something, and `4010` for an ambiguous short name
(see [identity.md](identity.md#errors)).

A request without a valid access token never reaches the JSON-RPC layer. A2A leaves
authentication to HTTP, so the hub answers as an OAuth 2.0 resource server
([RFC 6750](https://www.rfc-editor.org/rfc/rfc6750#section-3)): HTTP 401 with
`WWW-Authenticate: Bearer error="invalid_token"` and the body
`{"error": "invalid_token", "error_description": "..."}`. Clients renew the token once on 401 and
give up if it repeats. A valid token that lacks the method's scope reaches the method and gets
`4003` (HTTP 403 over REST). JSON-RPC `4001` is used only where a binding cannot carry the HTTP
status.

A hub MAY limit how many requests each device makes. A request over the limit gets HTTP 429
with a `Retry-After` header in seconds and the body `{"error": "rate_limited"}`, before the
request reaches any extension. Clients SHOULD wait that long before retrying.

### Identity and authorization

- The caller is always the device in the access token `sub` claim (see
  [identity.md](identity.md#tokens)). No method accepts the caller's own device ID as a
  parameter; servers MUST ignore any such field.
- A device sees only devices of its own owner and devices it shares a session with.
- Tasks, inbox items, snapshots, artifacts and approvals belong to a session. Only members of
  that session can reach them; each document says which extra rule applies.
- Each document lists the scopes its methods need.

### Versioning

A breaking change creates a new URI (`/v2`). Additive, optional fields keep `/v1`.
