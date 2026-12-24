# Extension: inbox

- **URI:** `https://github.com/MAJIIDMN/a2a-protocol/ext/inbox/v1`
- **Kind:** method
- **Status:** draft for v0.2.0 (v1 approved 2026-12-20; v0.2 adds the session filter, claims and
  `inbox/Summary`)

## Purpose

A2A assumes every agent serves its own endpoint. Devices behind NAT (a laptop, a CI job, an IDE)
cannot. With this extension a **hub** hosts such a device: it publishes the device's Agent Card,
accepts A2A requests addressed to it, and queues them. The device connects out to the hub to
receive the queue and answers through the hub.

To other devices a hosted device is an ordinary A2A agent with a URL on the hub. Only the hosted
device itself and the hub use the methods below.

One device can run several clients at once, for example two Claude Code windows on one laptop.
They share the device's inbox. Each item carries its session, clients filter by session, and the
first client to ack an item claims it.

## Hosted device addressing

See [identity.md](../identity.md#hosted-device-addressing). The hub signs hosted cards with its
own key.

## Declaration

On the **hub** card:

```json
{
  "uri": "https://github.com/MAJIIDMN/a2a-protocol/ext/inbox/v1",
  "description": "Hosts devices without a public URL and queues requests for them",
  "required": false,
  "params": {
    "heartbeatSeconds": 30,
    "maxDeliveryAttempts": 20,
    "retentionDays": 90
  }
}
```

On a **hosted device** card, `params` is `{"hostedBy": "<hub card URL>"}`.

## Delivery model

1. A sender calls `SendMessage` (or `SendStreamingMessage`) on the hosted device's endpoint, with
   `contextId` set to a session both belong to (see the
   [session extension](session.md#messages-in-a-session)).
2. The hub creates the task in state `TASK_STATE_SUBMITTED`, stores an **inbox item** for the
   hosted device, and returns the task (non-blocking behaviour is forced: the hub cannot wait for
   a device that may be offline). Senders follow progress with `GetTask`, `SubscribeToTask` or
   push notifications as usual.
3. The hosted device receives the item through `inbox/Subscribe` or `inbox/Poll`.
4. The hosted device processes it and reports progress with `inbox/Update` (status updates,
   artifacts, final state). The hub applies these to the task, so the sender sees normal
   `TaskStatusUpdateEvent` and `TaskArtifactUpdateEvent` events.
5. A client of the hosted device calls `inbox/Ack` once it has durably taken the item. The first
   ack claims the item for that client; unacked items are redelivered.

Delivery is **at least once**. Clients MUST dedupe by `itemId`.

Items for a session that no client is following wait in the inbox. `inbox/Summary` lets a client
that starts up announce them per session.

When a device is revoked from a session, its pending items for that session are dropped and it
cannot ack, update or read them.

## Data

```json
InboxItem {
  "itemId": "string",
  "kind": "message | cancel | event",
  "taskId": "string",
  "contextId": "ses_…",                 // the session
  "sessionName": "alice/job-hunt",
  "from": "dev_…",
  "fromName": "alice.vps",
  "message": { core Message },          // kind = message
  "event": { "type": "string", "data": {} },  // kind = event (e.g. context.snapshot.created)
  "createdAt": "RFC 3339",
  "deliveryAttempt": 1
}
```

`kind: cancel` tells the device that the sender called `CancelTask`.

## Methods

`sessions`, where a method takes it, filters items to those sessions (IDs or names). Without it a
method covers every session of the device.

### `inbox/Subscribe` (SSE)

Opens a stream of inbox items for the caller. HTTP: `GET /ext/inbox/subscribe` with
`Accept: text/event-stream`, or JSON-RPC with an SSE response.

- Request: `{ "kinds": ["message","cancel","event"]?, "sessions": ["string"]?, "lastEventId": "string"? }`
- Each SSE event: `id: <itemId>`, `event: item`, `data: InboxItem`.
- A comment line (`: ping`) is sent every `heartbeatSeconds`.
- When the access token behind the stream expires the hub sends `event: reauth` and closes.
  The client reconnects with a fresh token and `Last-Event-ID`.
- Pending unclaimed items are replayed first, oldest first.

### `inbox/Poll`

- Request: `{ "limit": 1..100 (default 20), "waitSeconds": 0..25 (default 0), "sessions": ["string"]? }`
- Response: `{ "items": [InboxItem] }`. `waitSeconds > 0` long-polls. Claimed items are not
  returned.
- A poll only looks: it does not count as a delivery attempt, so `deliveryAttempt` in a poll
  answer is the number of stream deliveries so far, and polling never parks an item.

### `inbox/Ack`

Claims items for the calling client.

- Request: `{ "itemIds": ["string"], "client": "string"? }`
  - `client` is a free label for the client, for example `claude:real-work:4121`. It is shown to
    other clients that try to ack the same item.
- Response:
  ```json
  {
    "acked": ["itemId"],
    "taken": [ { "itemId", "client", "claimedAt" } ]
  }
  ```
- An item can be claimed once. The claim is a single conditional update, so two clients that ack
  at the same moment get one `acked` and one `taken`. Acking an item the caller has already
  claimed under the same `client` lists it in `acked` again.
- Unknown items and items of another device are left out of both lists, not an error.

### `inbox/Update`

Reports work on a task taken from the inbox.

- Request:
  ```json
  {
    "taskId": "string",
    "status": { core TaskStatus }?,
    "artifact": { core Artifact }?,
    "append": false,
    "lastChunk": false
  }
  ```
- The hub rejects updates for tasks not addressed to the caller, tasks in a session the caller is
  no longer a member of, and any transition the core spec does not allow (for example leaving a
  terminal state).
- Response: the updated core `Task`.

### `inbox/Summary`

Pending item counts per session, for start-up hooks.

- Request: `{}`
- Response:
  ```json
  {
    "sessions": [
      { "sessionId": "ses_…", "sessionName": "alice/job-hunt", "pending": 2, "oldestCreatedAt": "RFC 3339" }
    ]
  }
  ```
- Sessions with no pending items are left out.

### `inbox/Stats`

- Request: `{ "sessions": ["string"]? }`
- Response: `{ "pending": n, "oldestCreatedAt": "RFC 3339"? }`

## Errors

| Code | HTTP | Meaning |
|---|---|---|
| 4100 | 404 | Task not addressed to caller, or caller left its session |
| 4101 | 409 | Invalid task transition |
| 4102 | 429 | Too many open streams for this device |
| 4103 | 400 | Item limit or wait out of range |

## Security

- Every method acts on the caller's own inbox (token `sub`); no extra scope is needed.
- Only the hosted device can read its inbox. The hub never delivers an item to a different `sub`.
- Messages are size-limited by the hub (default 1 MB); large content goes through
  artifact-store.
- After `maxDeliveryAttempts` stream deliveries (`inbox/Subscribe`) without ack, the item is
  parked and the task is marked `TASK_STATE_FAILED` with
  `metadata["inbox"] = {"reason": "undeliverable"}`.

## Example

```http
GET /ext/inbox/subscribe HTTP/1.1
Host: hub.example.com
Authorization: Bearer <token for alice.laptop>
A2A-Version: 1.0
A2A-Extensions: https://github.com/MAJIIDMN/a2a-protocol/ext/inbox/v1
Accept: text/event-stream

id: 01JF8Z...
event: item
data: {"itemId":"01JF8Z...","kind":"message","taskId":"t-41","contextId":"ses_x4f7h2m9a6tv","sessionName":"alice/job-hunt","from":"dev_9w2k4m7p3q8r","fromName":"alice.vps","message":{...},"createdAt":"2026-12-20T13:01:00Z","deliveryAttempt":1}

: ping
```
