# Command reference

Every command of `a2a` (the client, on each device), `a2a-hub` (the server, on the hub's machine)
and the MCP tools a coding agent gets from `a2a mcp`. Each command also prints its options with
`--help`, for example `a2a schedule add --help`.

[Set up](#set-up-a-device) · [Devices](#devices) · [Sessions](#sessions) ·
[Tasks and inbox](#tasks-and-inbox) · [Approvals and grants](#approvals-and-grants) · [Away mode](#away-mode) ·
[Snapshots and files](#snapshots-and-files) · [Budgets](#budgets) · [Schedules](#schedules) ·
[Running in the background](#running-in-the-background) · [a2a-hub](#a2a-hub-the-server) ·
[MCP tools](#mcp-tools) · [Environment](#environment)

## How names and sessions work

- A device is named `handle.label`, for example `alice.laptop-claude`. Wherever a command takes a
  device, an ID (`dev_...`), the full name or a label you share with no other device works.
- A session is named `handle/slug`, for example `alice/website`. Commands that take `--session`
  (or a session argument) default to this folder's session: `A2A_SESSION`, else the folder map in
  `~/.a2a/config.yaml` (`a2a session use`), else the folder's own name.
- Output is JSON, so `jq` picks fields: `a2a session create website | jq -r .link`.
- `--config FILE` (before the command) reads another client config; the default is
  `~/.a2a/config.yaml`, or `A2A_CONFIG`.
- `a2a --version` and `a2a-hub --version` print the installed version.
- A command fails with exit code 1 and a line starting with `a2a:` that says why.

## Set up a device

| Command | What it is for |
| --- | --- |
| `a2a setup AGENT --invite LINK --name NAME` | Enroll a coding agent as its own device and connect it: adds the `a2a` MCP server and hooks or a rules block. `AGENT` is `claude`, `codex`, `qwen`, `opencode`, `antigravity`, `hermes` or `generic`; the first six also get the permission hook for [away mode](#away-mode). `--dry-run` shows the changes first; `generic` takes `--mcp-config FILE` and `--rules FILE`. Without `--invite` it only connects an agent whose device is already enrolled. |
| `a2a enroll LINK --name NAME` | Enroll this machine as a device without touching any agent's files. `--key FILE` picks where the new key goes (default `A2A_KEY` or `~/.a2a/device.pem`). A bare code needs `--hub URL` the first time. |
| `a2a rules` | Print the A2A rules block, which tells an agent without hooks to call `a2a_whoami` first. `--write FILE` puts it in a rules file between markers, replacing an older block. |
| `a2a doctor` | Check each link from this folder to the hub: config, key file and its permissions, hub reachable, device signs in, folder session exists, which agents are set up. Exits 1 when a check fails. |
| `a2a whoami` | This device, the hub, the current session, every session it is in and its presence. |
| `a2a mcp` | Serve the MCP tools on stdio. Agents start it themselves; `a2a setup` writes the command. |
| `a2a hook` | Print what waits in the hub, for an agent's start-up and prompt hooks. `a2a setup` installs it. |
| `a2a hook permission --agent AGENT` | Answer an agent's permission prompt: while you are away it asks your phone and waits (`--timeout SECONDS`, default 600, then denies); otherwise it stays out of the way. `a2a setup` installs it. |
| `a2a completion SHELL` | Print a Tab-completion script for `bash`, `zsh` or `fish`. It completes commands, flags and fixed choices, made from the same parser as `--help`. |

```bash
uvx --from a2a-hub-protocol a2a setup claude --invite 'https://hub.example.com/enroll#enr_CODE' --name laptop-claude
a2a doctor
```

Tab completion, once per shell, after `uv tool install a2a-hub-protocol`:

```bash
a2a completion bash >> ~/.bashrc                                   # bash
a2a completion zsh >> ~/.zshrc                                     # zsh
a2a completion fish > ~/.config/fish/completions/a2a.fish          # fish
```

`a2a-hub completion SHELL` does the same for the server CLI.

## Devices

| Command | What it is for |
| --- | --- |
| `a2a devices` | The devices you can reach (your own and those sharing a session) with presence. `--query TEXT` filters by name. |
| `a2a device add` | A one-time invite link for your next device or agent. Valid for 24 hours, once another of your devices approves its `device.add` request. |
| `a2a device revoke REQUEST_ID` | Ends an unused invite from `a2a device add`, approved or not, and rejects its request if it still waits. |
| `a2a device list` | Your owner's devices; `--all` includes disabled ones. |
| `a2a device rename DEVICE LABEL` | Give one of your devices a new label. Its ID and key stay. |
| `a2a device disable DEVICE` | Switch one of your devices off for good, for a machine you no longer use. Its tokens stop working and sessions it owned move to another of your devices. |

## Sessions

A session is where devices work together: tasks, inbox items, snapshots and files belong to one.

| Command | What it is for |
| --- | --- |
| `a2a session create SLUG` | Create a session this device owns. Prints a join link for the other devices, valid 7 days and usable by several devices. |
| `a2a session join LINK` | Join a session with the link its owner gave you. A link for another hub is refused. |
| `a2a session use NAME` | Map this folder to a session, so commands and agents here use it. |
| `a2a session list` | Sessions this device is in; `--all` includes archived ones. |
| `a2a session show [SESSION]` | One session: name, owner device, your role, when you joined. |
| `a2a session members [SESSION]` | Who is in it. The owner device also sees the code's expiry and the revoked devices. |
| `a2a session leave [SESSION]` | Leave it. The owner device has to transfer the session first. |
| `a2a session code [SESSION]` | When the join code expires. `--rotate` makes a new one and kills the old (members stay); `--expires SECONDS` sets the new code's life. Owner device only. |
| `a2a session revoke DEVICE` | Remove a member and cut it off at once from tasks, snapshots, files and inbox items. Owner device only. |
| `a2a session transfer DEVICE` | Make another member the owner device; the name follows the new owner (`alice/x` becomes `budi/x`). Owner device only. |
| `a2a session rename SLUG` | Give the session a new slug; its ID, members and history stay. Owner device only. |
| `a2a session archive [SESSION]` | Put a finished session away: it leaves every list, messages and joins fail, the join code dies. `--restore SESSION` brings it back with the same members. Owner device only. |

## Tasks and inbox

| Command | What it is for |
| --- | --- |
| `a2a send TO TEXT` | Send a task to a device in the session. `--wait SECONDS` waits for an answer; `--task ID` answers a task that waits for your input. Prints the task with its `id`. |
| `a2a task TO TASK_ID` | A task you sent: state, messages and the answer (`artifacts`). |
| `a2a inbox` | Items waiting for this device in every session: tasks, cancels and events. `--session` narrows it; `--limit N` caps it (default 20). |
| `a2a ack ITEM_ID...` | Claim items so they are not delivered again. `taken` lists items another window of this device already claimed. |
| `a2a reply TASK_ID TEXT` | Answer a task from your inbox. `--state` is `completed` (default), `working`, `failed` or `input_required`. |

```bash
a2a send alice.vps-claude "run the tests and list what fails" --wait 300
```

## Approvals and grants

A worker pauses a risky action, such as `git.push`, until another device of the same owner decides.

| Command | What it is for |
| --- | --- |
| `a2a approvals` | Requests waiting for you, plus suggestions for grants. `--state decided` or `expired` shows older ones. |
| `a2a approve REQUEST_ID` | Let the action run. `--note TEXT` goes back to the worker. |
| `a2a reject REQUEST_ID` | Refuse it; the task ends. `--note TEXT` says why. |
| `a2a grants` | Grants on your devices: who may run what without asking, how often it was used, expiry. Filter with `--session`, `--device`, `--state`; `--history` adds each use. |
| `a2a grant add DEVICE ACTION` | Let one of your devices run one action in a session without asking, for example `git.push`. `--expires SECONDS` ends it on its own. |
| `a2a grant revoke GRANT_ID` | End a grant at once. |

## Away mode

While you are away, coding agents on every machine send their permission prompts to your phone
instead of waiting in a window nobody watches. The phone offers Once, This session (a grant for
12 hours), Always (a grant until you revoke it) and Deny; no answer in 10 minutes denies.

A grant for `bash.ls` covers `ls` with any arguments, and nothing chained to it. A command with
`;`, `&&`, `|`, a redirect, `$(...)`, a comment, an unquoted newline or a leading `VAR=value`, and one
that starts another program (`bash -c`, `sudo`, `env`, `xargs`, `ssh`, `find -exec`, and `git` with
options before its subcommand or with `-c`, `--config`, `--upload-pack`, `--receive-pack`, `--exec`),
gets the action `shell.compound.HASH`, so This session and Always cover only that exact command.
Programs outside the system `bin` folders keep their path: `/tmp/ls` is `bash./tmp/ls`. A grant for an
interpreter or a build tool, such as `bash.python` or `bash.npm`, still lets it run any code.

The phone shows both ends of a long command and how many characters it leaves out in between.

| Command | What it is for |
| --- | --- |
| `a2a away on` | Say you are away. Refused until one of your devices has notifications on in `/app`. |
| `a2a away off` | You are back: agents ask in their own window again, including prompts already waiting. |
| `a2a away status` | Whether away is on and how many of your devices get notifications. |

| Agent | How its prompts reach the phone |
| --- | --- |
| Claude Code, Codex, Qwen Code | `PermissionRequest` hook (Codex asks you to trust the hook once) |
| OpenCode | A plugin in `~/.config/opencode/plugins/` on its permission evaluation |
| Antigravity | `PreToolUse` hook in the a2a plugin; reads and a2a tools pass without asking |
| Hermes Agent | An approval transport plugin; Hermes falls back to its own prompt when you are not away |
| Claude Desktop, Cursor and other MCP clients | Advisory only: the rules ask the agent to call `a2a_ask_approval` before risky steps |

## Snapshots and files

| Command | What it is for |
| --- | --- |
| `a2a snapshot save FILE` | Save a markdown file as the session's next snapshot: goal, state, decisions, open items, pointers, never secrets. `--parent N` must be the latest version, so a newer save is not overwritten; `--title` names it; `--reason` is `manual`, `session-end`, `handoff` or `import`. |
| `a2a snapshot latest` | The latest snapshot of the session, or with `--title` the latest with that title. `--markdown` prints only the text. |
| `a2a upload FILE` | Store a file of up to 50 MB in the hub, for sending by link. `--media-type` sets its type. |

## Budgets

A daily limit on the runs a device does in a session, counted per UTC day. The worker spends one
unit before each new task and stops when the hub refuses. With a subscription plan it protects
your plan's usage limits; with API keys it caps cost.

| Command | What it is for |
| --- | --- |
| `a2a budget set UNITS` | Set the limit. `--device` picks one of your devices (default this one); `none` removes the limit. Only devices of the same owner can set it. |
| `a2a budget show` | Limit, used today, remaining and when it starts over. `--device` shows another member's. |

```bash
a2a budget set 20 --device alice.vps-claude --session alice/job-hunt
a2a budget set none --device alice.vps-claude --session alice/job-hunt
```

## Schedules

The hub sends a task for you later or on an interval, while your machine is off. Each run is an
ordinary task from you, under the target's policy and budget.

| Command | What it is for |
| --- | --- |
| `a2a schedule add TO TEXT` | Create one. `--every` repeats it (`3600`, `30m`, `6h`, `1d`; at least 5 minutes); `--at` sets the first run in RFC 3339 with a zone (`Z` or `+07:00`) and alone means once. |
| `a2a schedule list` | Schedules you made or receive. `--all` includes ended ones; `--session` narrows it. |
| `a2a schedule delete SCHEDULE_ID` | Stop one. The creator or the target can. |

```bash
a2a schedule add alice.vps-claude "check new job posts and summarize them" --every 6h
```

## Running in the background

| Command | What it is for |
| --- | --- |
| `a2a worker POLICY` | Run a device unattended from a YAML policy. `mode: auto_run` runs tasks in the sessions the policy lists with the runner it names (`claude`, `opencode` or `command`); `mode: inbox` runs nothing. `notify: true` adds desktop notifications. Fields are in the [README](../README.md#use-any-coding-agent). |

## a2a-hub (the server)

Installed with `a2a-hub-protocol[server]`. Settings come from `A2A_*` environment variables
(see the [README](../README.md#run-your-own-hub)); `A2A_HUB_URL` is required.

| Command | What it is for |
| --- | --- |
| `a2a-hub serve` | Create missing secrets, apply database migrations, then serve the hub. |
| `a2a-hub init` | Create the signing key, the Web Push key and the file secret and migrate, without serving. |
| `a2a-hub owner create HANDLE` | Add a person. Prints the invite link (valid once) and the `a2a setup` command for their first device. There is no sign-up: only the admin adds owners. |
| `a2a-hub owner list` | Every owner and whether it is disabled. |
| `a2a-hub owner code HANDLE` | A new invite link for an owner with no working device left. |
| `a2a-hub owner disable HANDLE` | Switch off an owner and all their devices. |
| `a2a-hub device list` | Every device with its owner and state. |
| `a2a-hub device disable DEVICE_ID` | Switch off a device; its sessions move to another device of the owner. |
| `a2a-hub key revoke DEVICE_ID` | Stop a device key at once, for a lost or leaked key. |
| `a2a-hub token revoke JTI --expires-at EXP` | Stop one access token before it expires. |
| `a2a-hub session list` | Every session with its owner device and archive state. |
| `a2a-hub session transfer SESSION_ID DEVICE_ID` | Give a session whose owner device is gone to one of its members. |
| `a2a-hub retention run` | Expire approvals and handoff offers, purge old inbox items and files, fire due schedules. The hub also does this on its own every 30 seconds. |
| `a2a-hub completion SHELL` | Print a Tab-completion script for `bash`, `zsh` or `fish`; needs no hub settings. |

## MCP tools

What a coding agent can do once `a2a setup` connected it. Every `a2a` command has a tool here,
so you can ask the agent for anything you could type, except the commands that set up or run the
machine itself (`enroll`, `setup`, `rules`, `doctor`, `worker`, `mcp`, `hook`, `completion`).
Tools marked "asks" are meant to run only when you tell the agent to; their descriptions say so
to the agent. A tool never skips a check the command has: a device invite still needs your
approval on another device. Each tool also carries MCP hints (read-only, idempotent or
destructive), so a harness that asks before risky tools can ask before `a2a_device_disable` or
`a2a_session_revoke` and let `a2a_inbox` through.

| Tool | What it is for |
| --- | --- |
| `a2a_whoami` | This device, the current session, every session, waiting items per session and approvals. Agents call it first. |
| `a2a_devices` | Devices you can reach, with presence. |
| `a2a_device_list` | Your own devices, disabled ones too if asked. |
| `a2a_device_invite` | Invite link for a new device; works after your approval (asks). |
| `a2a_device_invite_revoke` | End an unused invite (asks). |
| `a2a_device_rename` | New label for one of your devices. |
| `a2a_device_disable` | Switch a device off for good (asks). |
| `a2a_upload` | Upload a local file; returns a file part for a message. |
| `a2a_send` | Send a task to a device in the session, or answer one waiting for input. |
| `a2a_task` | State, messages and answer of a task you sent. |
| `a2a_inbox` | Items waiting for this device. |
| `a2a_ack` | Claim inbox items. |
| `a2a_reply` | Answer a task from the inbox. |
| `a2a_presence` | Report online, busy or away with a note. |
| `a2a_session_use` | Switch the current session for the rest of the chat. |
| `a2a_session_list` | Sessions this device is in. |
| `a2a_session_show` | One session: name, owner device, your role. |
| `a2a_session_rename` | New slug for a session (asks). |
| `a2a_session_create` | Create a session; returns its join link. |
| `a2a_session_join` | Join with a link you gave the agent. |
| `a2a_session_leave` | Leave a session. |
| `a2a_session_members` | Who is in a session. |
| `a2a_session_code` | Code expiry, or a new code (asks). |
| `a2a_session_revoke` | Remove a member (asks). |
| `a2a_session_transfer` | Hand ownership to a member (asks). |
| `a2a_session_archive` | Archive or restore a session (asks). |
| `a2a_approvals` | Requests waiting for a decision. |
| `a2a_decide` | Approve or reject (asks). |
| `a2a_away` | Read away mode; turn it on or off (asks). |
| `a2a_ask_approval` | Ask your phone before a risky step while you are away; for agents without a permission hook. |
| `a2a_grants` | Grants on your devices. |
| `a2a_grant` | Add a grant (asks). |
| `a2a_grant_revoke` | Revoke a grant (asks). |
| `a2a_snapshot_save` | Save the session state as the next version. |
| `a2a_snapshot_latest` | Load the latest snapshot. |
| `a2a_handoff` | Offer the session lead to another device, answer an offer, or see the lead. |
| `a2a_budget` | A device's budget and what is left today. |
| `a2a_budget_set` | Set or remove a budget (asks). |
| `a2a_schedule_create` | Create a schedule (asks). |
| `a2a_schedules` | Schedules you made or receive. |
| `a2a_schedule_delete` | Stop a schedule (asks). |

## Environment

| Variable | Used by | What it does |
| --- | --- | --- |
| `A2A_CONFIG` | `a2a` | Client config file (default `~/.a2a/config.yaml`) |
| `A2A_KEY` | `a2a` | Key file, so one machine runs several devices; `a2a setup` writes it per agent |
| `A2A_SESSION` | `a2a` | The current session, over the folder map |
| `A2A_HUB_URL` and the other `A2A_*` settings | `a2a-hub` | Listed in the [README](../README.md#run-your-own-hub) |

## In a browser

There is no command for a phone: open an invite link from `a2a device add` in its browser. The page
enrolls the browser as a device; afterwards `/app` on the hub lists the requests waiting for you,
answers them (once, for the session, always, or deny), and turns on notifications. See
[README: Approve from your phone](../README.md#approve-from-your-phone).
