# a2a-protocol

Lets AI agents on different machines message and delegate to each other over A2A, using the official a2a-sdk.

[![CI](https://github.com/MAJIIDMN/a2a-protocol/actions/workflows/ci.yml/badge.svg)](https://github.com/MAJIIDMN/a2a-protocol/actions/workflows/ci.yml)
[![Python 3.12 | 3.13](https://img.shields.io/badge/python-3.12%20%7C%203.13-blue)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

[Why](#why) · [Quick start](#quick-start) · [Extensions](#extensions) ·
[How it works](#how-it-works) · [Roadmap](#roadmap) · [Contributing](#contributing)

> [!WARNING]
> Pre-alpha. The auth package and the hub app factory work and pass the A2A TCK MUST suite; the
> extensions are not written yet. Do not depend on it yet; watch the [roadmap](#roadmap).

This is what a call to the hub will look like once the code lands. A laptop agent asks which
agents it may reach, using the [directory](spec/extensions/directory.md) extension through its
HTTP+JSON binding:

```http
POST /ext/directory/list HTTP/1.1
Host: a2a.majiidmn.tech
Authorization: Bearer ACCESS_TOKEN
A2A-Version: 1.0
A2A-Extensions: https://a2a.majiidmn.tech/ext/directory/v1
Content-Type: application/json

{"group": "vps"}
```

Over JSON-RPC the same call is the method `directory/List`. The reply lists each reachable agent
with its signed Agent Card and presence. `ACCESS_TOKEN` is a 15-minute JWT the client gets and
renews by itself.

## Why

[A2A](https://a2a-protocol.org) v1.0 defines how two agents talk once both have a public URL. A
coding agent on a laptop has none: it sits behind NAT and cannot receive a request. A2A also has
no standard way to list the agents you may contact, make a risky task wait for a human, pass a
conversation to another agent, or save a session's working state so another machine can pick it
up. Projects that need these invent their own, and they do not interoperate.

`a2a-protocol` adds them as documented A2A extensions. The core protocol stays untouched, so a hub
built with it still works as a plain A2A server for clients that ignore the extensions.

Use something else when:

- Both agents already have public URLs and need only core A2A. Use
  [`a2a-sdk`](https://pypi.org/project/a2a-sdk/) directly.
- You need interop with other A2A implementations today. These extensions are this project's own,
  and other implementations will not support them unless they adopt the specifications.
- You need gRPC or OpenTelemetry. Neither is in the first release, to keep a hub inside 1 GB of
  RAM.

## Quick start

The auth package and the hub app factory are usable so far. Build them and run the test suite with
Python 3.12 or newer,
[uv](https://docs.astral.sh/uv/) and `make`:

```bash
git clone https://github.com/MAJIIDMN/a2a-protocol.git
cd a2a-protocol
```

```bash
make setup
```

```bash
make check
```

The last lines of the output should read:

```text
Success: no issues found in 28 source files
uv run --no-sync pytest
.......................................................................s [ 69%]
.s......s..s..s..s..s..s..s..s..                                         [100%]
94 passed, 10 skipped in 2.40s
```

The skipped tests are the PostgreSQL runs. Set `A2A_TEST_POSTGRES_URL` (see `.env.example`) to
include them.

To check A2A conformance, `make tck` clones the [A2A TCK](https://github.com/a2aproject/a2a-tck) into
`.tck/` and runs its MUST tests against a local hub. 133 pass; the 4 that fail also fail against
the TCK's own reference server and are listed in
[conformance/known-failures.txt](conformance/known-failures.txt).

## Extensions

Each extension is specified in [spec/](spec/README.md): its URI, methods, errors and required
scopes.

| Extension | What it does |
| --- | --- |
| [inbox](spec/extensions/inbox.md) | The hub hosts agents that have no public URL and queues requests until they connect |
| [directory](spec/extensions/directory.md) | Lists the agents a caller is allowed to reach |
| [approval](spec/extensions/approval.md) | A risky task pauses in `INPUT_REQUIRED` until the owner approves or rejects it |
| [context-snapshot](spec/extensions/context-snapshot.md) | Versioned working state for a `contextId`, so another agent can continue the session |
| [presence](spec/extensions/presence.md) | Online, busy, away or offline, from heartbeats |
| [handoff](spec/extensions/handoff.md) | Moves ownership of a `contextId` to another agent |
| [artifact-store](spec/extensions/artifact-store.md) | Files up to 50 MB, referenced from messages by signed URL |
| [groups](spec/extensions/groups.md) | Named groups of agents and fan-out sends |

Agents authenticate with OAuth 2.0 client credentials and `private_key_jwt` (RFC 7523), so an
agent's identity is its key pair and works from any machine that holds it.

## How it works

```mermaid
flowchart LR
    subgraph laptop["Laptop (behind NAT)"]
        A["Coding agent"] --> M["MCP bridge"]
    end
    subgraph server["Server"]
        H["A2A hub"]
        W["Worker"] --> C["Coding agent"]
        H --- DB[("SQL storage")]
    end
    M -- "A2A + extensions" --> H
    W -- "inbox stream (SSE)" --> H
```

The laptop agent reaches the hub through the MCP bridge. The worker on the server keeps an
outbound stream open to the hub and runs only the tasks its own policy allows; risky actions wait
for approval. The hub stores tasks, inbox items and snapshots in SQLite or PostgreSQL.

[docs/architecture.md](docs/architecture.md) covers the packages, the design decisions and the
security model.

## Roadmap

- [x] M1: scaffold, CI, gitleaks, specifications for the 8 extensions
- [x] M2: auth (keys, client assertion, authorization server, middleware, card signing)
- [x] M3: server app factory, SQL storage with migrations, per-method scopes, body limits, A2A TCK MUST suite
- [ ] M4: inbox, directory, presence, artifact-store
- [ ] M5: approval, context-snapshot, handoff
- [ ] M6: groups
- [ ] M7: client, worker, Claude Code handler
- [ ] M8: MCP bridge, CLI, docs, v0.1.0

<details>
<summary>Targets the first release is measured against</summary>

| Metric | Target |
| --- | --- |
| [A2A TCK](https://github.com/a2aproject/a2a-tck) core suite | 100% pass |
| Messages delivered to a NAT agent across reconnects | 100% |
| Hub idle memory with this library | under 150 MB RSS |
| Tests per extension method | success, auth failure, cross-agent denial |

</details>

`a2a-server-hub` is the private deployment of this library on a small VPS, with Caddy,
PostgreSQL and systemd.

## Getting help

Ask questions and report bugs in [GitHub issues](https://github.com/MAJIIDMN/a2a-protocol/issues).

## Contributing

Issues and pull requests are welcome; open an issue before starting anything large.
[CONTRIBUTING.md](CONTRIBUTING.md) covers development setup, how to change an extension, and what
a pull request needs.

## License

[MIT](LICENSE). The A2A specification and `a2a-sdk` are Apache-2.0 projects of the
[a2aproject](https://github.com/a2aproject) organization.
