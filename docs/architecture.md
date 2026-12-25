# Architecture

This page explains how `a2a-hub-protocol` (module `a2a_protocol`) is put together and why. The wire formats live in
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

A device without a public URL never receives a connection. It keeps an outbound stream open to
the hub (`inbox/Subscribe`) and the hub delivers queued requests over it. Agents with a public URL
can still talk to each other directly with plain A2A.

## Owners, devices and sessions

An **owner** is a person (`alice`). A **device** is one machine or runtime of an owner, named
`handle.label` (`alice.laptop-claude`, one device per coding agent on a machine) and identified by its key pair; it joins with a one-time
enrollment code. A **session** is a shared A2A `contextId` named `handle/slug`
(`alice/job-hunt`). Devices of any owner join it with a code, and every message, snapshot,
artifact and handoff belongs to one session. The device that created a session owns it: it
rotates the code, revokes members, renames, transfers and archives the session.

## Packages

| Package | Holds | Depends on |
|---|---|---|
| `auth` | Key handling, `private_key_jwt` client assertions, token cache with early renewal, a small OAuth 2.0 authorization server, request middleware, Agent Card signing and verification | `a2a-sdk[signing]` |
| `ext` | One module per extension. Each exposes its `AgentExtension` declaration, server handlers and client helpers | `auth`, `server` storage |
| `server` | App factory that mounts the SDK's JSON-RPC and REST routes, the extension routes, storage (SQLite or PostgreSQL through SQLAlchemy), authorization rules and size limits; the approval web app for phones (`server/web`); the `a2a-hub` command (serve, owners, devices, keys, sessions, retention) with settings from the environment. Installed with the `server` extra | `a2a-sdk[http-server,sql]`, `alembic`, `uvicorn` |
| `client` | Hub client over httpx: tokens, the folder's current session, extension calls, messages to hosted devices, a reconnecting inbox stream and verified card lookup | `auth` |
| `worker` | Long-running loop that reads a device's inbox for the sessions its policy lists and runs each task through a runner: Claude Code, OpenCode, any ACP agent (its permission prompts go to the policy and the owner), or any CLI agent from a command template. Spends one unit of the device's budget per run, and can raise desktop notifications for what waits for a person | `client`, `cli.permission` |
| `mcp` | MCP server that turns A2A operations into tools for coding agents | `client` |
| `cli` | The `a2a` command: enrollment from an invite link, `setup` per coding agent (or any MCP client through `generic`), permission hooks and away mode, rules block, `doctor`, devices, sessions, send, inbox, approvals, grants, snapshots, budgets, schedules | `client` |

## Design decisions

### The base install is the client

`pip install a2a-hub-protocol` gives the client, CLI, MCP bridge and worker, without SQLAlchemy
or Alembic: most installs are devices joining someone's hub. `a2a-hub-protocol[server]` adds the
hub. Importing the hub without the extra fails with one line naming it.

### No default hub, invites in one piece

The client ships without a hub URL. An invite is one link, `https://HUB/enroll#CODE` or
`https://HUB/join#CODE`: the hub URL and the code cannot be mixed up, the code stays out of server
logs because it is the fragment, and a client refuses a join link for a hub it is not on. A hub
admits nobody without a code, and only its admin creates owners.

- **Extensions, not a fork.** Core A2A types, task states and methods are used as the SDK defines
  them. Everything custom is an extension declared in the Agent Card and activated with the
  `A2A-Extensions` header, with custom data in `metadata`. A plain A2A client can still talk to a
  hub built with this library; it just cannot use the extensions.
- **Build on `a2a-sdk`.** Transports, task handling and core types come from the official SDK,
  pinned to one minor version (`>=1.4.1,<1.5`) so an upstream change is a deliberate upgrade.
- **Identity is a key pair.** A device proves who it is with a signed client assertion
  (RFC 7523) whose key ID is the device ID. No shared secrets travel over the network, and an
  enrollment code is used once and stored only as a hash. A code a device issues works only after
  another device of the owner approves it, because an agent holds its device's key and could
  otherwise add a device of its own to approve its own requests.
- **Short-lived access tokens with silent renewal.** Tokens live 15 minutes and the client renews
  them 60 seconds before expiry. Long sessions keep working; a leaked token is useful for a short
  time; revoking a key takes effect on the next request.
- **The receiver decides what runs.** A worker only auto-runs tasks in the sessions its own
  policy lists. Anything else lands in the inbox, and risky actions wait for another device of the
  same owner through the approval extension, whoever sent them. Only the owner's explicit grant
  lets an action through without asking.
- **A worker fails a task, never itself.** A broken agent, a missing binary or a dropped
  connection ends that task as failed and the worker takes the next one. Task updates are sent
  again after a dropped connection. The state file names the task that is running, so a worker
  that was stopped in the middle marks that task failed when it starts again, instead of leaving
  it working forever.
- **Any coding agent, limits enforced by the agent.** A runner states whether its agent refuses
  tools the policy does not list (Claude Code through `--allowedTools`, OpenCode through a
  deny-by-default permission config). A runner that cannot, such as a plain command line, may
  auto-run only when the policy says `unrestricted: true`.
- **No hook required.** Claude Code learns what waits through its hooks; every other agent calls
  `a2a_whoami` at the start, as its rules block tells it. The session comes from `A2A_SESSION`,
  the folder map or the working folder, not from MCP roots, which MCP deprecated in its
  2026-07-28 specification.
- **Budgets count, they do not police.** The hub adds up units the device reports with
  `budget/Spend` and refuses past the limit, atomically. It cannot see a model run, so a budget
  limits the owner's own worker, which is the case it exists for: an unattended paid model.
- **The hub sends scheduled tasks as the creator.** A schedule run is an ordinary task from the
  creator, sent by the hub's sweep loop, so it needs no new delivery path and can do no more than
  the creator could by hand. Membership is checked again before each run.
- **A phone is a device, not a login.** The approval app enrolls the browser with an invite link
  and a WebCrypto key that cannot be copied out, then signs client assertions like any device. The
  hub needs no passwords or sessions for people, and `a2a device disable` cuts a lost phone off.
  Notifications use Web Push with the browser's own push service, so a hub needs no account with a
  third party.
- **Session state is an artifact.** A context snapshot is a versioned artifact attached to a
  session. Code stays in git and project rules stay in `AGENTS.md`; the library does not try
  to be a shared memory.

## Security model

- The caller is always the device in the access token's `sub` claim. No method takes the caller's
  id as a parameter.
- A device sees snapshots, artifacts and inbox items only in sessions it is a member of, and only
  the devices of its owner or of a shared session. A revoked member is cut off at once.
- Only another device of the same owner can decide an approval; a device of another owner in the
  same session cannot.
- Revoked keys and token ids (`jti`) are rejected at once.
- Agent Cards are signed, and clients verify the signature before trusting a card.
- Request bodies are size-limited and validated against the SDK types.
- A device-issued invite works only after another device of the owner approves its `device.add`
  request, and no grant can approve that action, so an agent cannot add a device of its own.
- Limit: agents that run as one OS user can read each other's key files in `~/.a2a/`, so any of
  them can act as the others, approvals included. Separate OS users, containers or sandboxes
  close that; the phone, whose key cannot be copied out of the browser, is the only approver
  that is separate by design.
- Limit: the hub stores message content in the clear. End-to-end encryption per session (MLS)
  is planned.
