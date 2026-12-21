# a2a-protocol

Lets AI agents on different machines message and delegate to each other over A2A, using the official a2a-sdk.

[![CI](https://github.com/MAJIIDMN/a2a-protocol/actions/workflows/ci.yml/badge.svg)](https://github.com/MAJIIDMN/a2a-protocol/actions/workflows/ci.yml)
[![Python 3.12 | 3.13](https://img.shields.io/badge/python-3.12%20%7C%203.13-blue)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

[Why](#why) · [Quick start](#quick-start) · [Extensions](#extensions) ·
[How it works](#how-it-works) · [Roadmap](#roadmap) · [Contributing](#contributing)

> [!NOTE]
> Version 0.2.0. Owners enroll devices with one-time codes, and devices work together inside
> sessions that other owners can join with a code. 0.2 breaks 0.1 clients: agent IDs, groups and
> the `approve` scope are gone. Expect more breaking changes before 1.0.

A laptop asks which devices it may reach in one session, using the
[directory](spec/extensions/directory.md) extension through its HTTP+JSON binding:

```http
POST /ext/directory/list HTTP/1.1
Host: hub.example.com
Authorization: Bearer ACCESS_TOKEN
A2A-Version: 1.0
A2A-Extensions: https://github.com/MAJIIDMN/a2a-protocol/ext/directory/v1
Content-Type: application/json

{"session": "majiid/job-hunt"}
```

Over JSON-RPC the same call is the method `directory/List`. The reply lists each device in that
session with its name (`budi.laptop`), signed Agent Card and presence. `ACCESS_TOKEN` is a 15-minute JWT the client gets and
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

You need Python 3.12 or newer, [uv](https://docs.astral.sh/uv/) and `make`.

```bash
git clone https://github.com/MAJIIDMN/a2a-protocol.git
cd a2a-protocol
make setup
make check
```

The last lines of the output should read:

```text
Success: no issues found in 45 source files
uv run --no-sync pytest
........................................................................ [ 38%]
........................................................................ [ 76%]
.........s..s..s..s..s..s..s..s..s..s........                            [100%]
179 passed, 10 skipped in 50.00s
```

The skipped tests are the PostgreSQL runs. Set `A2A_TEST_POSTGRES_URL` (see `.env.example`) to
include them. `tests/e2e` starts a real hub with uvicorn and drives it with workers, the MCP
bridge and the CLI (enroll, sessions, grants, hook), using a fake `claude` binary.

To check A2A conformance, `make tck` clones the [A2A TCK](https://github.com/a2aproject/a2a-tck) into
`.tck/` and runs its MUST tests against a local hub. 133 pass; the 4 that fail also fail against
the TCK's own reference server and are listed in
[conformance/known-failures.txt](conformance/known-failures.txt).

### Run a hub

`create_hub()` builds the whole hub, with every extension, from a SQLAlchemy engine:

```python
from pathlib import Path

import uvicorn
from sqlalchemy.ext.asyncio import create_async_engine

from a2a_protocol.auth import AgentKey
from a2a_protocol.server.hub import HubConfig, create_hub

engine = create_async_engine("sqlite+aiosqlite:///hub.db")
# Run `await a2a_protocol.server.sql.migrate(engine)` once before the first start.
config = HubConfig(
    url="https://hub.example.com",
    signing_key=AgentKey.generate(kid="hub-1"),  # load a saved key in production
    file_dir=Path("files"),
    file_secret=b"change me",
)
uvicorn.run(create_hub(engine, config).app, host="127.0.0.1", port=8080)
```

Create an owner with `await hub.devices.create_owner("majiid")`. It returns the owner and a
one-time enrollment code for the owner's first device; that device can issue codes for the next
ones. A device sees the other devices of its owner and the devices it shares a session with.
Set `rate_per_minute` in `HubConfig` to limit each device's requests (off by default); callers over
the limit get HTTP 429 with `Retry-After`.

### Connect a device

```bash
a2a enroll enr_CODE --name laptop --hub https://hub.example.com   # key in ~/.a2a/device.pem
a2a session create job-hunt              # prints a join code for the other devices
a2a session join join_CODE               # on another device, of yours or someone else's
a2a session use majiid/job-hunt          # map this folder to the session
a2a devices                              # who you can reach
a2a send majiid.vps "summarize the open issues" --wait 300
a2a inbox                                # tasks other devices sent you, per session
```

`a2a mcp` serves the same operations to Claude Code as 24 MCP tools (`a2a_send`, `a2a_inbox`,
`a2a_session_join`, `a2a_grants`, ...), and `a2a hook` prints a line at session start with the
current session, the items waiting per session and pending approvals. The session follows the
folder: its name by default, or a folder-to-session map in `~/.a2a/config.yaml`. A runtime with
its own key, such as another IDE, sets `A2A_KEY`.

`a2a worker policy.yaml` runs tasks unattended with `claude -p`, one at a time, but only for the
sessions its policy lists and only with the tools it allows. When a task needs more, the worker
pauses it for approval. Another device of the same owner approves or rejects; a device of another
owner never can. An owner can grant one device one action in one session, and matching requests
then pass without asking.

## Extensions

Each extension is specified in [spec/](spec/README.md): its URI, methods, errors and required
scopes.

| Extension | What it does |
| --- | --- |
| [device](spec/extensions/device.md) | Owners enroll devices with one-time codes, rename, disable and rotate their keys |
| [session](spec/extensions/session.md) | A shared `contextId` that devices join with a code; the owner device manages members |
| [inbox](spec/extensions/inbox.md) | The hub hosts devices that have no public URL and queues requests until they connect |
| [directory](spec/extensions/directory.md) | Lists the devices a caller may reach: its owner's and those sharing a session |
| [approval](spec/extensions/approval.md) | A risky task pauses in `INPUT_REQUIRED` until another device of the owner decides, or a grant lets it through |
| [context-snapshot](spec/extensions/context-snapshot.md) | Versioned working state for a session, so another device can continue it |
| [presence](spec/extensions/presence.md) | Online, busy, away or offline, from heartbeats |
| [handoff](spec/extensions/handoff.md) | Moves the lead of a session to another device |
| [artifact-store](spec/extensions/artifact-store.md) | Files up to 50 MB, referenced from messages by signed URL |

Devices authenticate with OAuth 2.0 client credentials and `private_key_jwt` (RFC 7523), so a
device's identity is its key pair. [spec/identity.md](spec/identity.md) covers owners, devices and
names.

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
- [x] M4: inbox, directory, presence, artifact-store
- [x] M5: approval, context-snapshot, handoff
- [x] M6: groups
- [x] M7: client, worker, Claude Code handler
- [x] M8: MCP bridge, CLI, end-to-end suite, v0.1.0
- [x] M9: specifications for owners, devices, sessions and grants
- [x] M10: owners, devices and enrollment
- [x] M11: sessions, membership checks in every extension, inbox claims
- [x] M12: owner-based approvals and auto-approve grants
- [x] M13: client, CLI, MCP, hook and worker on devices and sessions
- [x] M14: hub migration, live scenarios and v0.2.0

Next: a laptop worker with desktop notifications, and an approval page.

<details>
<summary>How 0.1.0 measures against its targets</summary>

| Metric | Target | 0.1.0 |
| --- | --- | --- |
| [A2A TCK](https://github.com/a2aproject/a2a-tck) MUST suite | 100% pass | 133 pass, 4 known failures shared with the TCK's reference server |
| Messages delivered to a NAT agent across reconnects | 100% | Covered by `tests/e2e` (stream reconnect after token expiry) |
| Hub idle memory with this library | under 150 MB RSS | 48 to 100 MB RSS on the deployed hub (PostgreSQL, 18 agents) |
| Tests per extension method | success, auth failure, cross-agent denial | Partial: every method has a success test; denial tests cover the main paths |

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
