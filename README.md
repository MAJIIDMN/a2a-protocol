<p align="center"><img src="https://raw.githubusercontent.com/MAJIIDMN/a2a-protocol/main/docs/images/logo.svg" alt="a2a-hub-protocol logo: three devices linked through a hub" width="96"></p>

# a2a-hub-protocol

Lets coding agents on different machines message, delegate and share sessions through an A2A hub.

<!-- mcp-name: io.github.MAJIIDMN/a2a-hub-protocol -->

[![CI](https://github.com/MAJIIDMN/a2a-protocol/actions/workflows/ci.yml/badge.svg)](https://github.com/MAJIIDMN/a2a-protocol/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/a2a-hub-protocol)](https://pypi.org/project/a2a-hub-protocol/)
[![Python 3.12 | 3.13](https://img.shields.io/badge/python-3.12%20%7C%203.13-blue)](https://github.com/MAJIIDMN/a2a-protocol/blob/main/pyproject.toml)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue)](https://github.com/MAJIIDMN/a2a-protocol/blob/main/LICENSE)
[![A2A hub MCP on mcprush](https://mcprush.com/badge/a2a-hub-mcp/score.svg)](https://mcprush.com/to/a2a-hub-mcp?ref=badge)

![Terminal session: an admin creates owner alice on a local hub, her laptop enrolls with the invite link, creates the session alice/website and an invite for a second device; the VPS enrolls, joins the session, reads the laptop's question from its inbox and replies; the laptop reads the answer](https://raw.githubusercontent.com/MAJIIDMN/a2a-protocol/main/docs/images/demo.svg)

<sub>A real run on a local hub, recorded with [docs/demo/record.sh](https://github.com/MAJIIDMN/a2a-protocol/blob/main/docs/demo/record.sh). Each
device runs on its own machine in practice; here both run in one terminal.</sub>

[Why](#why) · [Join a hub](#join-a-hub) · [Run your own hub](#run-your-own-hub) ·
[Any coding agent](#use-any-coding-agent) · [Approve from your phone](#approve-from-your-phone) ·
[Budgets and schedules](#budgets-and-schedules) ·
[All commands](https://github.com/MAJIIDMN/a2a-protocol/blob/main/docs/cli.md) · [Extensions](#extensions) · [How it works](#how-it-works) · [Roadmap](#roadmap) ·
[Contributing](#contributing)

> [!NOTE]
> Version 0.12 gives every `a2a` command an MCP tool, so you can ask your agent for anything you
> would type, marks each tool read-only or destructive for harnesses that ask first, and passes
> the note you add to an approval on to the agent. What every version changed is in the
> [releases](https://github.com/MAJIIDMN/a2a-protocol/releases) and the [roadmap](#roadmap). The
> package is `a2a-hub-protocol` on PyPI; the module is `a2a_protocol`, the commands `a2a` and
> `a2a-hub`. Expect breaking changes before 1.0.

There is no default hub. A client talks only to the hub named in the invite it was given, and a
hub lets in only devices that bring a one-time code from its admin or from one of the owner's
devices.

Under the CLI and the MCP tools is plain A2A with extensions. A laptop asks which devices it may
reach in one session with the [directory](https://github.com/MAJIIDMN/a2a-protocol/blob/main/spec/extensions/directory.md) extension, here through
its HTTP+JSON binding:

```http
POST /ext/directory/list HTTP/1.1
Host: hub.example.com
Authorization: Bearer ACCESS_TOKEN
A2A-Version: 1.0
A2A-Extensions: https://github.com/MAJIIDMN/a2a-protocol/ext/directory/v1
Content-Type: application/json

{"session": "alice/website"}
```

Over JSON-RPC the same call is the method `directory/List`. The reply lists each device in that
session with its name (`alice.laptop-claude`), signed Agent Card and presence. `ACCESS_TOKEN` is a 15-minute JWT the client gets and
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

## Join a hub

You need [uv](https://docs.astral.sh/uv/) and an invite link from the hub's admin (your first
device) or from one of your devices (`a2a device add`). Each coding agent on a machine is its own
device, named `<machine>-<agent>`. `a2a setup` enrolls it with the link, then gives the agent the
`a2a` MCP server and a way to see what waits for it:

```bash
uvx --from a2a-hub-protocol a2a setup claude --invite 'https://hub.example.com/enroll#enr_CODE' --name laptop-claude
```

Replace `claude` with your agent, and `laptop` with the machine's name:

| Agent | What `a2a setup` changes |
| --- | --- |
| `claude` | `claude mcp add --scope user`, plus start-up and permission hooks in `~/.claude/settings.json` |
| `codex` | `codex mcp add`, the rules block in `~/.codex/AGENTS.md`, start-up and permission hooks in `~/.codex/hooks.json` |
| `qwen` | the MCP server, start-up and permission hooks in `~/.qwen/settings.json`, the rules block in `~/.qwen/QWEN.md` |
| `opencode` | `opencode mcp add --global`, the rules block in `~/.config/opencode/AGENTS.md`, a permission plugin in `~/.config/opencode/plugins/` |
| `antigravity` | an MCP plugin with start-up and permission hooks in `~/.gemini/config/plugins/a2a/`, plus the rules block in `~/.gemini/GEMINI.md` |
| `hermes` | the MCP server and an approval transport in `~/.hermes/config.yaml` (its comments are not kept), the plugin in `~/.hermes/plugins/a2a-approval/` |
| `generic` | with `--mcp-config FILE`, adds the server to any JSON file with an `mcpServers` map (Cursor, Windsurf, Gemini CLI, Claude Desktop); with `--rules FILE`, writes the rules block (with the `a2a_ask_approval` rule) there; prints whatever you leave out |

Add `--dry-run` to see the steps first; every file it edits keeps a `.bak` copy. Run from
`uvx`, it writes an MCP command pinned to this version (`uvx --from a2a-hub-protocol==0.12.1 a2a
mcp`); with `uv tool install a2a-hub-protocol` it writes the installed `a2a` instead.

Then check every link from this folder to the hub. `a2a doctor` exits 1 when one is broken and
says what to fix. On a laptop with three agents set up (names and paths changed):

```text
a2a 0.12.1
ok    config: /home/alice/.a2a/config.yaml, hub https://hub.example.com
ok    key: /home/alice/.a2a/device.pem (mode 600)
ok    hub: https://hub.example.com answers
ok    device: alice.laptop-claude (dev_uvas2ohsa2rw)
ok    session: alice/website for this folder
ok    agents: Claude Code hooks, OpenCode rules, Antigravity rules
```

The rules block tells agents without hooks to call `a2a_whoami` first, which reports the current
session, the items waiting per session and the approvals waiting for a decision.
`a2a rules --write FILE` puts the same block in any rules file.

Then work from the CLI or through the agent's MCP tools:

```bash
a2a session create website               # prints a join link for the other devices
a2a session join 'https://hub.example.com/join#join_CODE'   # on another device of this hub
a2a session use alice/website            # map this folder to the session
a2a devices                              # who you can reach
a2a send alice.vps-claude "summarize the open issues" --wait 300
a2a inbox                                # tasks other devices sent you, per session
a2a device add                           # an invite link for your next device
a2a session archive alice/old-plans      # hide a finished session; --restore brings it back
```

Every command, option and MCP tool, with what each is for, is in the
[command reference](https://github.com/MAJIIDMN/a2a-protocol/blob/main/docs/cli.md); `a2a COMMAND --help` prints the same options.
For Tab completion, run `a2a completion bash >> ~/.bashrc` once (or `zsh`, `fish`).

`a2a mcp` serves every command as one of 41 MCP tools (`a2a_send`, `a2a_inbox`,
`a2a_session_join`, `a2a_device_invite`, `a2a_upload`, ...), so you can ask your agent for
anything you would type; only the commands that set up the machine stay CLI-only. A tool keeps
every check of its command: a device invite still waits for your approval on another device.
`uvx a2a-hub-protocol` starts the server too. The session
follows the folder: its name by default, or a folder-to-session map in `~/.a2a/config.yaml`;
`A2A_SESSION` overrides it and `a2a_session_use` switches it. Each agent picks its device's key
with `A2A_KEY`, which `a2a setup` writes for it. A join link for another hub is refused.

The code sits after the `#` of a link, so a browser that opens it never sends the code to the
hub; the hub shows a short page saying which command to run.

## Run your own hub

You need Python 3.12 or newer. The server extra adds the hub; SQLite works out of the box, and
the `postgresql` extra adds PostgreSQL:

```bash
uv tool install 'a2a-hub-protocol[server]'
export A2A_HUB_URL=https://hub.example.com   # the URL clients will use
a2a-hub serve                                # creates ./a2a-hub-data, migrates, listens on 127.0.0.1:8080
```

In another shell, with the same `A2A_HUB_URL`, create yourself and take the invite it prints:

```bash
a2a-hub owner create alice
```

The output carries `invite` (`https://hub.example.com/enroll#enr_...`, valid once) and the
`a2a setup` command to run with it on your first device. `a2a-hub` also lists and disables
owners, devices and sessions, revokes keys and tokens, moves a session to another member, and
runs retention; the [command reference](https://github.com/MAJIIDMN/a2a-protocol/blob/main/docs/cli.md#a2a-hub-the-server) explains each one. Only the admin creates owners: there is no sign-up.

| Setting | Default |
| --- | --- |
| `A2A_HUB_URL` | required |
| `A2A_DATA_DIR` | `a2a-hub-data` |
| `A2A_DATABASE_URL` | SQLite file in the data folder, or `postgresql+asyncpg://...` |
| `A2A_SIGNING_KEY_FILE`, `A2A_FILE_SECRET_FILE`, `A2A_FILE_DIR` | in the data folder, created on first start |
| `A2A_VAPID_KEY_FILE` | `vapid.pem` next to the signing key, created on first start: signs Web Push to phones |
| `A2A_HOST`, `A2A_PORT` | `127.0.0.1`, `8080` |
| `A2A_RATE_PER_MINUTE`, `A2A_RATE_BURST` | `120`, `60` per device (0 turns it off); over the limit gets HTTP 429 with `Retry-After` |
| `A2A_TRUSTED_PROXIES` | `127.0.0.1`: addresses whose `X-Forwarded-For` header the hub believes (comma-separated, or `*`) |

Put a TLS proxy in front before clients connect. [docs/deploy.md](https://github.com/MAJIIDMN/a2a-protocol/blob/main/docs/deploy.md) has a
production setup with Caddy, PostgreSQL and systemd, and how to build the hub in your own Python
app with `create_hub()`.

<details>
<summary>Run the hub with Docker instead</summary>

The [Dockerfile](https://github.com/MAJIIDMN/a2a-protocol/blob/main/Dockerfile) builds the hub with the `postgresql` extra; it keeps its data in
`/data` and listens on port 8080. [compose.yaml](https://github.com/MAJIIDMN/a2a-protocol/blob/main/compose.yaml) adds PostgreSQL and binds the hub
to `127.0.0.1:8080` for your proxy:

```bash
git clone https://github.com/MAJIIDMN/a2a-protocol.git && cd a2a-protocol
A2A_HUB_URL=https://hub.example.com docker compose up -d
docker compose exec hub a2a-hub owner create alice
```

From 0.5.0 each release tag also pushes the image to
`ghcr.io/majiidmn/a2a-hub-protocol:VERSION`.

</details>

A device sees the other devices of its owner and the devices it shares a session with.

## Use any coding agent

`a2a worker policy.yaml` runs tasks unattended, one at a time, but only for the sessions its
policy lists and only with the tools it allows. The `runner:` block picks the agent:

```yaml
hub: https://hub.example.com
device_id: dev_ID_FROM_ENROLL
key_file: ~/.a2a/device.pem
workdir: ~/work/website
mode: auto_run              # inbox: only report presence, run nothing
sessions: [alice/website]
runner:
  type: claude              # claude, opencode, acp or command
  model: haiku
  timeout_seconds: 900
  tools: [Read, Grep, Glob, "Bash(git status:*)"]
approvals:                  # actions that wait for a human, and the tools they add once approved
  git.push: ["Bash(git add:*)", "Bash(git commit:*)", "Bash(git push:*)"]
```

| Runner | Runs | Tools listed as | Resumes its session | Limits tools |
| --- | --- | --- | --- | --- |
| `claude` | `claude -p` | Claude Code tool rules, as above | yes | yes |
| `opencode` | `opencode run --standalone` | OpenCode permission rules, such as `{read: allow, bash: {"git status*": allow}}`; everything else is denied | yes | yes |
| `acp` | any [Agent Client Protocol](https://agentclientprotocol.com) agent from `command:`, such as `[opencode, acp]`, `[hermes, acp]` or `[gemini, --experimental-acp]` | actions such as `file.read`, `bash.ls`, `git.*`; every other permission prompt is refused | yes, when the agent can load sessions | yes, through the agent's permission prompts |
| `command` | any CLI from `command:` or a `preset:` (`codex`, `gemini`, `aider`, `goose`) | not used | no: each task starts fresh with the session's latest snapshot | no |

An `acp` runner is the ACP client: the agent's permission prompts come to the worker. Actions in
`tools` are allowed, actions in `approvals` wait on the hub for you (your phone gets the request,
and the agent waits up to 10 minutes), and the rest are refused. A shell command that can run
another one (`ls && make`, a pipe, `$(...)`, a redirect, `VAR=x ls`, `bash -c ...`, `sudo ...`) gets
the action `shell.compound.HASH`, so list `shell.compound.*` in `approvals` to be asked about those.
It limits only what the agent asks about: the runner switches the session to the agent's `default`
mode when it offers one (`mode:` picks another, `model:` picks a model such as `haiku`). Tried with Claude Code through
`claude-agent-acp` (npm `@agentclientprotocol/claude-agent-acp`) on a subscription: reads and
`git status` ran, a file write the policy did not list was refused. A note you add to your answer
reaches the agent as its next turn, after the one that asked, since a permission answer carries
no text.

A `command` runner may auto-run only when the policy also sets `unrestricted: true`, because the
worker cannot stop the agent from using any tool. Its `command:` takes `{prompt}`, `{model}` and
`{workdir}`; without `{prompt}` the prompt goes to stdin, and stdout is the answer. The presets
have not been tried against the real CLIs yet; a `command:` overrides them.

When a task needs an action from `approvals`, the agent ends its answer with an
`APPROVAL-REQUEST` line and the worker pauses the task. Another device of the same owner approves
or rejects; a device of another owner never can. An owner can grant one device one action in one
session, and matching requests then pass without asking. After an approval, `claude` and
`opencode` continue their session with the extra tools; `command` reruns with the task, its
earlier output and the approval. Policies from 0.2 with a `claude:` block still load.

On a laptop, the same command tells you what waits instead of running it. Add `notify: true` to a
policy in `mode: inbox` and the worker raises a desktop notification (`notify-send` on Linux,
`osascript` on macOS) for each new item and each approval waiting for you; in `auto_run` it does
so for the sessions it does not run. `notify_command: [my-notifier, "{title}", "{body}"]` swaps
in your own command. A systemd user unit keeps it running:

```ini
# ~/.config/systemd/user/a2a-notify.service, then: systemctl --user enable --now a2a-notify
[Service]
ExecStart=%h/.local/bin/a2a worker %h/.a2a/notify.yaml
Restart=on-failure

[Install]
WantedBy=default.target
```

## Approve from your phone

A worker pauses before a risky step, such as `git push`, until another of your devices decides.
Your phone can be that device, with no app to install:

<p>
  <img src="https://raw.githubusercontent.com/MAJIIDMN/a2a-protocol/main/docs/images/phone-approval.png" alt="The /app page on a phone: a git.push request from alice.laptop-claude waits with a note field and the buttons Once and Deny; away mode is on" width="260">
  <img src="https://raw.githubusercontent.com/MAJIIDMN/a2a-protocol/main/docs/images/phone-approval.gif" alt="Recording: the phone enrolls with an invite link, the request appears, the owner types the note ok, staging only and taps Once" width="260">
</p>

<sub>A real run on a local hub, recorded with
[docs/demo/record-phone.sh](https://github.com/MAJIIDMN/a2a-protocol/blob/main/docs/demo/record-phone.sh):
Claude Code's permission hook on the laptop asks before `git push origin staging`, and the
phone answers. The recording plays once; reload the page to watch it again.</sub>

1. On a device already on the hub, run `a2a device add`. Approve the `device.add` request it
   raises from another of your devices (`A2A_KEY=~/.a2a/opencode.pem a2a approve REQUEST_ID`), or
   ask the hub admin for a code instead (`a2a-hub owner code HANDLE`). Then open the link on your
   phone. An invite you no longer want ends with `a2a device revoke REQUEST_ID`, approved or not.
2. Name the device, for example `phone`, and tap **Use this browser**. The browser makes its own
   key, which never leaves it.
3. Tap **Turn on notifications**. On an iPhone, add the page to the Home Screen first (Share, then
   Add to Home Screen) and open it from there.

From then on the hub pushes a notification when one of your agents asks for an approval; tapping
it opens the list at `https://HUB/app`. Answer **Once**, **This session** (a grant for that device
and action for 12 hours), **Always** (a grant until `a2a grant revoke`) or **Deny**, with an
optional note. The note reaches the agent whether you approve or deny: Claude Code gets it right
after the approved tool runs (a `PostToolUse` hook that `a2a setup claude` adds), OpenCode,
Antigravity and Hermes in the hook's answer, an ACP worker as its next turn. The
notification travels through the browser's own push service, encrypted for the phone, so no
third-party account is involved. The phone is an ordinary device: `a2a device list` shows it and
`a2a device disable alice.phone` cuts it off. On Android and desktop browsers the notification
itself has **Approve once** and **Deny** buttons.

The phone can also send work. Paste a join link from `a2a session code NAME` under **Join a
session**, pick a device in that session, and send a task; the page shows its state and answer,
lets you answer a task that waits for input or cancel one that runs, and the browser gets a
notification when the task ends or needs you. **I'm away** on the same page switches away mode.
The [push extension](https://github.com/MAJIIDMN/a2a-protocol/blob/main/spec/extensions/push.md)
has the details.

### Away mode

An agent at your laptop that stops to ask "may I run `git push`?" waits until you come back. Say
you are away, and those prompts reach the phone instead:

```bash
a2a setup claude      # once per agent: also installs its permission hook
a2a away on           # refused until a device has notifications on
a2a away off          # back at the machine: agents ask in their own window again
```

While away is on, the hook opens a request with the command or file path (secrets masked, 500
characters at most) and waits up to 10 minutes; no answer denies the step and tells the agent
why. A grant from an earlier "This session" or "Always" answers at once. Away is one switch per
owner, so it covers every machine.

| Agent | How its prompts reach the phone |
| --- | --- |
| Claude Code, Codex, Qwen Code | `PermissionRequest` hook (Codex asks you to trust it once) |
| OpenCode | A plugin on its permission evaluation |
| Antigravity | `PreToolUse` hook; reads and a2a tools pass without asking |
| Hermes Agent | An approval transport plugin |
| Claude Desktop, Cursor, other MCP clients | Advisory: the rules ask the agent to call `a2a_ask_approval` |

The Codex, Qwen Code and Hermes hooks follow their documentation and the unit tests; they have
not been run against the real agents yet.

## Budgets and schedules

A worker on a paid model needs a ceiling. Give a device a daily budget in a session, counted in
runs, from any device of the same owner:

```bash
a2a budget set 6 --device alice.vps-claude --session alice/job-hunt
a2a budget show --device alice.vps-claude --session alice/job-hunt
```

The worker spends one unit before each new task. Once the budget is used up, it fails the task
with the time the budget starts over (00:00 UTC) and runs nothing. `a2a budget set none ...`
removes the limit; without a budget nothing is counted against a limit. A worker on a 0.4 hub,
which has no budgets, runs as before.

The hub can also send a task for you later, or on an interval, while your laptop is off:

```bash
a2a schedule add alice.vps-claude "check new job posts and summarize them" --every 6h
a2a schedule list
a2a schedule delete SCHEDULE_ID
```

Replace `SCHEDULE_ID` with the `scheduleId` that `add` or `list` prints. Each run is an ordinary
task from you, so it shows in the target's inbox and runs under its policy and budget. The hub
checks that both devices are still in the session before each run and stops the schedule when one
has left. `--at 2026-12-24T08:00:00Z` sets the first run; with `--at` alone it runs once.

The budget counts runs, not tokens or money. With a subscription plan (Claude Pro, for example)
it keeps an unattended worker from using up the plan's limits you also work with; with API keys
it caps the cost.

## Extensions

Each extension is specified in [spec/](https://github.com/MAJIIDMN/a2a-protocol/blob/main/spec/README.md): its URI, methods, errors and required
scopes.

| Extension | What it does |
| --- | --- |
| [device](https://github.com/MAJIIDMN/a2a-protocol/blob/main/spec/extensions/device.md) | Owners enroll devices with one-time codes, rename, disable and rotate their keys |
| [session](https://github.com/MAJIIDMN/a2a-protocol/blob/main/spec/extensions/session.md) | A shared `contextId` that devices join with a code; the owner device manages members and archives it |
| [inbox](https://github.com/MAJIIDMN/a2a-protocol/blob/main/spec/extensions/inbox.md) | The hub hosts devices that have no public URL and queues requests until they connect |
| [directory](https://github.com/MAJIIDMN/a2a-protocol/blob/main/spec/extensions/directory.md) | Lists the devices a caller may reach: its owner's and those sharing a session |
| [approval](https://github.com/MAJIIDMN/a2a-protocol/blob/main/spec/extensions/approval.md) | A risky task pauses in `INPUT_REQUIRED` until another device of the owner decides, or a grant lets it through |
| [context-snapshot](https://github.com/MAJIIDMN/a2a-protocol/blob/main/spec/extensions/context-snapshot.md) | Versioned working state for a session, so another device can continue it |
| [presence](https://github.com/MAJIIDMN/a2a-protocol/blob/main/spec/extensions/presence.md) | Online, busy, away or offline, from heartbeats |
| [handoff](https://github.com/MAJIIDMN/a2a-protocol/blob/main/spec/extensions/handoff.md) | Moves the lead of a session to another device |
| [artifact-store](https://github.com/MAJIIDMN/a2a-protocol/blob/main/spec/extensions/artifact-store.md) | Files up to 50 MB, referenced from messages by signed URL |
| [budget](https://github.com/MAJIIDMN/a2a-protocol/blob/main/spec/extensions/budget.md) | A daily limit on the units, usually runs, a device spends in a session |
| [schedule](https://github.com/MAJIIDMN/a2a-protocol/blob/main/spec/extensions/schedule.md) | Tasks the hub sends on a device's behalf, once or on an interval |
| [push](https://github.com/MAJIIDMN/a2a-protocol/blob/main/spec/extensions/push.md) | Web Push to an owner's browsers when an approval request waits |

Devices authenticate with OAuth 2.0 client credentials and `private_key_jwt` (RFC 7523), so a
device's identity is its key pair. [spec/identity.md](https://github.com/MAJIIDMN/a2a-protocol/blob/main/spec/identity.md) covers owners, devices and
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

[docs/architecture.md](https://github.com/MAJIIDMN/a2a-protocol/blob/main/docs/architecture.md) covers the packages, the design decisions and the
security model.

## What it protects, and what it does not

- **The hub decides nothing on its own about your work.** Every device signs in with its own key;
  a session is visible only to its members; a risky step waits for another of your devices.
- **A new device needs your approval** from another device (since 0.9), so an agent cannot add
  one and approve its own requests.
- **Agents on one machine share one OS user.** Each has its own key file in `~/.a2a/`, but any
  of them can read the others'. Keep an agent you do not trust under a separate OS user, in a
  container or a sandbox; leaving a session does not stop it reading keys on disk. Your phone is
  the one approver that is truly separate.
- **The hub can read what passes through it.** Run your own hub, or wait for end-to-end
  encryption per session, which is designed and on the roadmap.

[docs/architecture.md](https://github.com/MAJIIDMN/a2a-protocol/blob/main/docs/architecture.md#security-model) has the full security model.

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
- [x] M15: worker runners for Claude Code, OpenCode and any CLI agent
- [x] M16: agents without hooks learn what waits through `a2a_whoami` and `a2a rules`
- [x] M17: `a2a setup` per agent, device names per agent
- [x] M18: live scenarios with Claude Code and OpenCode workers, v0.3.0
- [x] M19: `a2a-hub-protocol` on PyPI with a client-only base install and the `server` extra
- [x] M20: `a2a-hub` command to serve and administer a hub
- [x] M21: one-piece invite and join links, `a2a setup generic` for any MCP client
- [x] M22: MCP Registry entry, v0.4.0
- [x] M23: archived sessions
- [x] M24: budget extension, spent by the worker before each run
- [x] M25: schedule extension, fired by the hub
- [x] M26: desktop notifications for a laptop worker, `a2a doctor`
- [x] M27: Docker image and compose file for the hub, v0.5.0
- [x] M28: approval app for phones with Web Push notifications, v0.6.0
- [x] Tab completion for bash, zsh and fish; Apache-2.0 license, v0.6.1
- [x] M29: worker approvals survive a restart, push sends logged, v0.6.3
- [x] M30-M32: away mode, permission hooks for six agents, `a2a_ask_approval`, v0.7.0
- [x] M33-M34: tasks, task notifications, notification buttons and away mode on the phone; ACP worker runner, v0.8.0; mode fix for ACP agents, v0.8.1; grants no longer cover chained shell commands, v0.8.2; a worker fails a broken task instead of stopping and revoking a device ends its grants, v0.8.3
- [x] M35: a device-issued invite waits for another device's approval, polls no longer park items, schedule times need a zone, v0.9.0; invites can be revoked and a new device is approved only in the app, v0.10.0; owner notes reach ACP agents, git grants no longer cover git -c, keys of two types both work, v0.11.0
- [x] M36: an MCP tool for every command, with read-only and destructive hints; the owner's approval note reaches Claude Code, OpenCode, Antigravity and Hermes; a hung CI test fails after two minutes, v0.12.0; malformed requests get an error instead of a 500, MCP tools return the hub's error text, tasks nobody ends no longer hold memory, SQLite hubs run in WAL mode, v0.12.1

Next: idle-based away, and trying the Codex, Qwen Code and Hermes hooks
with the real agents; then an owner key that stays on your phone and signs every device, and
end-to-end encryption per session (MLS with a post-quantum key exchange) that the session owner
switches on or off; then an interface freeze and 1.0.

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
PostgreSQL and systemd; [docs/deploy.md](https://github.com/MAJIIDMN/a2a-protocol/blob/main/docs/deploy.md) describes the same setup.

## Development

You need Python 3.12 or newer, [uv](https://docs.astral.sh/uv/) and `make`.

```bash
git clone https://github.com/MAJIIDMN/a2a-protocol.git
cd a2a-protocol
make setup
make check
```

The last lines of the output should read:

```text
Success: no issues found in 56 source files
uv run --no-sync pytest
........................................................................ [ 30%]
........................................................................ [ 61%]
...............................s.s............s..s..s..s..s..s..s..s.... [ 92%]
.................                                                        [100%]
323 passed, 10 skipped in 49.43s
```

The skipped tests are the PostgreSQL runs. Set `A2A_TEST_POSTGRES_URL` (see `.env.example`) to
include them. `tests/e2e` starts a real hub with uvicorn and drives it with workers, the MCP
bridge and the CLI (invites, sessions, grants, hook), using fake `claude`, `opencode` and CLI
agents.

Three more checks run on demand (the first also in CI):

| Command | What it does |
| --- | --- |
| `make web` | Starts a hub and drives `/app` in Chromium: axe-core WCAG 2.2 AA checks on every screen at phone and desktop widths, no console errors, and a phone that approves and denies a laptop hook's request with a note. Needs Node.js. |
| `make fuzz` | Sends every extension method 300 payloads of wrong types, sizes and NUL characters per seed and fails on any internal error. |
| `tests/soak/soak.sh 15 10` | Ten devices hold inbox streams and reconnect while one keeps messaging them for 15 minutes; prints the hub's memory and open files each minute. |

To check A2A conformance, `make tck` clones the [A2A TCK](https://github.com/a2aproject/a2a-tck) into
`.tck/` and runs its MUST tests against a local hub. 133 pass; the 4 that fail also fail against
the TCK's own reference server and are listed in
[conformance/known-failures.txt](https://github.com/MAJIIDMN/a2a-protocol/blob/main/conformance/known-failures.txt).

A `v*` tag publishes to PyPI and the MCP Registry and pushes the hub image to GHCR through
[.github/workflows/release.yml](https://github.com/MAJIIDMN/a2a-protocol/blob/main/.github/workflows/release.yml), with no stored token.

`docs/demo/record.sh` rerecords the demo at the top of this page from a real run; it needs `jq`
and the `render-terminal.mjs` script of the
[next-step-readme](https://github.com/MAJIIDMN/next-step-readme) skill.

## Getting help

Ask questions and report bugs in [GitHub issues](https://github.com/MAJIIDMN/a2a-protocol/issues).

## Contributing

Issues and pull requests are welcome; open an issue before starting anything large.
[CONTRIBUTING.md](https://github.com/MAJIIDMN/a2a-protocol/blob/main/CONTRIBUTING.md) covers development setup, how to change an extension, and what
a pull request needs.

## License

[Apache-2.0](https://github.com/MAJIIDMN/a2a-protocol/blob/main/LICENSE), with the copyright notice in
[NOTICE](https://github.com/MAJIIDMN/a2a-protocol/blob/main/NOTICE). Versions 0.6.0 and earlier were released under the MIT
License. The A2A specification and `a2a-sdk` are Apache-2.0 projects of the
[a2aproject](https://github.com/a2aproject) organization.
