# Architecture

This page explains how `a2a-protocol` is put together and why. The wire formats live in
[spec/](../spec/README.md); this page covers the code.

## Where it sits

```mermaid
flowchart LR
    subgraph laptop["Laptop (behind NAT)"]
        A["Coding agent"] --> M["MCP bridge"]
    end
    subgraph vps["Server"]
        H["A2A hub<br/>(server + ext + auth)"]
        W["Worker"] --> C["Coding agent"]
        H --- DB[("SQL storage")]
    end
    M -- "A2A over HTTPS<br/>+ extensions" --> H
    W -- "inbox/Subscribe (SSE)" --> H
```

An agent without a public URL never receives a connection. It keeps an outbound stream open to
the hub (`inbox/Subscribe`) and the hub delivers queued requests over it. Agents with a public URL
can still talk to each other directly with plain A2A.

## Packages

| Package | Holds | Depends on |
|---|---|---|
| `auth` | Key handling, `private_key_jwt` client assertions, token cache with early renewal, a small OAuth 2.0 authorization server, request middleware, Agent Card signing and verification | `a2a-sdk[signing]` |
| `ext` | One module per extension. Each exposes its `AgentExtension` declaration, server handlers and client helpers | `auth`, `server` storage |
| `server` | App factory that mounts the SDK's JSON-RPC and REST routes, the extension routes, storage (SQLite or PostgreSQL through SQLAlchemy), authorization rules and size limits | `a2a-sdk[http-server,sql]` |
| `client` | Hub client over httpx: tokens, extension calls, messages to hosted agents, a reconnecting inbox stream and verified card lookup | `auth` |
| `worker` | Long-running loop that reads an agent's inbox and runs tasks through a handler, under a receiver-side policy | `client` |
| `mcp` | MCP server that turns A2A operations into tools for coding agents | `client` |
| `cli` | The `a2a` command: keys, registration, send, inbox, snapshots | `client` |

## Design decisions

- **Extensions, not a fork.** Core A2A types, task states and methods are used as the SDK defines
  them. Everything custom is an extension declared in the Agent Card and activated with the
  `A2A-Extensions` header, with custom data in `metadata`. A plain A2A client can still talk to a
  hub built with this library; it just cannot use the extensions.
- **Build on `a2a-sdk`.** Transports, task handling and core types come from the official SDK,
  pinned to one minor version (`>=1.4.1,<1.5`) so an upstream change is a deliberate upgrade.
- **Identity is a key pair.** An agent proves who it is with a signed client assertion
  (RFC 7523), so the same agent id works from any machine that holds its private key. No shared
  secrets travel over the network.
- **Short-lived access tokens with silent renewal.** Tokens live 15 minutes and the client renews
  them 60 seconds before expiry. Long sessions keep working; a leaked token is useful for a short
  time; revoking a key takes effect on the next request.
- **The receiver decides what runs.** A worker only auto-runs tasks its own policy allows.
  Anything else lands in the inbox, and risky actions wait for a human through the approval
  extension, whoever sent them.
- **Session state is an artifact.** A context snapshot is a versioned artifact attached to a
  `contextId`. Code stays in git and project rules stay in `AGENTS.md`; the library does not try
  to be a shared memory.

## Security model

- The caller is always the agent in the access token's `sub` claim. No method takes the caller's
  id as a parameter.
- An agent sees tasks, inbox items, snapshots and artifacts only in contexts it takes part in.
- Revoked keys and token ids (`jti`) are rejected at once.
- Agent Cards are signed, and clients verify the signature before trusting a card.
- Request bodies are size-limited and validated against the SDK types.
