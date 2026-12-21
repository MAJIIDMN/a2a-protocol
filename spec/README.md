# a2a-protocol extension specifications

Status: **v1, approved 2026-12-20; may change until v0.1.0 ships**.

These documents define the extensions that `a2a-protocol` adds to
[A2A v1.0.1](https://a2a-protocol.org/latest/specification/). The core protocol is not changed:
everything here follows the rules in the A2A
[extensions topic](https://a2a-protocol.org/latest/topics/extensions/).

| Extension | URI | Kind | Document |
|---|---|---|---|
| inbox | `https://github.com/MAJIIDMN/a2a-protocol/ext/inbox/v1` | method | [inbox.md](extensions/inbox.md) |
| directory | `https://github.com/MAJIIDMN/a2a-protocol/ext/directory/v1` | method + data | [directory.md](extensions/directory.md) |
| approval | `https://github.com/MAJIIDMN/a2a-protocol/ext/approval/v1` | profile + method | [approval.md](extensions/approval.md) |
| context-snapshot | `https://github.com/MAJIIDMN/a2a-protocol/ext/context-snapshot/v1` | profile + method | [context-snapshot.md](extensions/context-snapshot.md) |
| presence | `https://github.com/MAJIIDMN/a2a-protocol/ext/presence/v1` | method + data | [presence.md](extensions/presence.md) |
| handoff | `https://github.com/MAJIIDMN/a2a-protocol/ext/handoff/v1` | profile + method | [handoff.md](extensions/handoff.md) |
| artifact-store | `https://github.com/MAJIIDMN/a2a-protocol/ext/artifact-store/v1` | method | [artifact-store.md](extensions/artifact-store.md) |
| groups | `https://github.com/MAJIIDMN/a2a-protocol/ext/groups/v1` | method | [groups.md](extensions/groups.md) |

Phase 2 (not specified yet): `schedule`, `budget`.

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
- Timestamps are RFC 3339 strings in UTC. Ids are opaque strings (UUIDv7 recommended).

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
| 4240-4259 | groups |

Shared errors that every extension can return: core `-32001`-style A2A errors where they apply,
and HTTP 401 / 403 for authentication and authorization failures (JSON-RPC `4001`
unauthenticated, `4003` forbidden).

A hub MAY limit how many requests each agent makes. A request over the limit gets HTTP 429
with a `Retry-After` header in seconds and the body `{"error": "rate_limited"}`, before the
request reaches any extension. Clients SHOULD wait that long before retrying.

### Identity and authorization

- The caller is always the agent in the access token `sub` claim (see the auth section of
  [docs/architecture.md](../docs/architecture.md#security-model)). No method accepts the caller's own agent id as a parameter; servers MUST ignore
  any such field.
- An agent may only see objects in contexts it participates in. A context's participants are
  the agents that sent or received a message in it, plus agents added by handoff.
- Each document lists the scopes its methods need.

### Versioning

A breaking change creates a new URI (`/v2`). Additive, optional fields keep `/v1`.
