# Extension: inbox

- **URI:** `https://github.com/MAJIIDMN/a2a-protocol/ext/inbox/v1`
- **Kind:** method
- **Status:** v1, approved 2026-12-20; may change until v0.1.0 ships

## Purpose

A2A assumes every agent serves its own endpoint. Agents behind NAT (a laptop, a CI job, a
script) cannot. With this extension a **hub** hosts such an agent: it publishes the agent's
Agent Card, accepts A2A requests addressed to it, and queues them. The agent connects out to the
hub to receive the queue and answers through the hub.

To other agents a hosted agent is an ordinary A2A agent with a URL on the hub. Only the hosted
agent itself and the hub use the methods below.

## Hosted agent addressing

- Agent Card: `https://<hub>/agents/<agentId>/.well-known/agent-card.json`
- A2A endpoint (JSON-RPC): `https://<hub>/agents/<agentId>/a2a`
- REST base: `https://<hub>/agents/<agentId>/`

The hub signs hosted cards with its own key and also includes the agent's own signature when the
agent uploaded a signed card.

## Declaration

On the **hub** card:

```json
{
  "uri": "https://github.com/MAJIIDMN/a2a-protocol/ext/inbox/v1",
  "description": "Hosts agents without a public URL and queues requests for them",
  "required": false,
  "params": {
    "heartbeatSeconds": 30,
    "maxDeliveryAttempts": 20,
    "retentionDays": 90
  }
}
```

On a **hosted agent** card, `params` is `{"hostedBy": "<hub card URL>"}`.

## Delivery model

1. A sender calls `SendMessage` (or `SendStreamingMessage`) on the hosted agent's endpoint.
2. The hub creates the task in state `TASK_STATE_SUBMITTED`, stores an **inbox item** for the
   hosted agent, and returns the task (non-blocking behaviour is forced: the hub cannot wait for
   an agent that may be offline). Senders follow progress with `GetTask`, `SubscribeToTask` or
   push notifications as usual.
3. The hosted agent receives the item through `inbox/Subscribe` or `inbox/Poll`.
4. The hosted agent processes it and reports progress with `inbox/Update` (status updates,
   artifacts, final state). The hub applies these to the task, so the sender sees normal
   `TaskStatusUpdateEvent` and `TaskArtifactUpdateEvent` events.
5. The hosted agent calls `inbox/Ack` once it has durably taken the item. Unacked items are
   redelivered.

Delivery is **at least once**. Agents MUST dedupe by `itemId`.

## Data

```json
InboxItem {
  "itemId": "string",
  "kind": "message | cancel | event",
  "taskId": "string",
  "contextId": "string",
  "from": "agentId of the sender",
  "message": { core Message },          // kind = message
  "event": { "type": "string", "data": {} },  // kind = event (e.g. context.snapshot.created)
  "createdAt": "RFC 3339",
  "deliveryAttempt": 1
}
```

`kind: cancel` tells the agent that the sender called `CancelTask`.

## Methods

### `inbox/Subscribe` (SSE)

Opens a stream of inbox items for the caller. HTTP: `GET /ext/inbox/subscribe` with
`Accept: text/event-stream`, or JSON-RPC with an SSE response.

- Request: `{ "kinds": ["message","cancel","event"]?, "lastEventId": "string"? }`
- Each SSE event: `id: <itemId>`, `event: item`, `data: InboxItem`.
- A comment line (`: ping`) is sent every `heartbeatSeconds`.
- When the access token behind the stream expires the hub sends `event: reauth` and closes.
  The client reconnects with a fresh token and `Last-Event-ID`.
- Pending unacked items are replayed first, oldest first.

### `inbox/Poll`

- Request: `{ "limit": 1..100 (default 20), "waitSeconds": 0..25 (default 0) }`
- Response: `{ "items": [InboxItem] }`. `waitSeconds > 0` long-polls.

### `inbox/Ack`

- Request: `{ "itemIds": ["string"] }`
- Response: `{ "acked": n }`. Acking an unknown or foreign item is ignored, not an error.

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
- The hub rejects updates for tasks not addressed to the caller, and any transition the core
  spec does not allow (for example leaving a terminal state).
- Response: the updated core `Task`.

### `inbox/Stats`

- Response: `{ "pending": n, "oldestCreatedAt": "RFC 3339"? }`

## Errors

| Code | HTTP | Meaning |
|---|---|---|
| 4100 | 404 | Task not addressed to caller |
| 4101 | 409 | Invalid task transition |
| 4102 | 429 | Too many open streams for this agent |
| 4103 | 400 | Item limit or wait out of range |

## Security

- Scopes: `agent:<self>` for all methods.
- Only the hosted agent can read its inbox. The hub never delivers an item to a different `sub`.
- Messages are size-limited by the hub (default 1 MB); large content goes through
  artifact-store.
- After `maxDeliveryAttempts` without ack, the item is parked and the task is marked
  `TASK_STATE_FAILED` with `metadata["inbox"] = {"reason": "undeliverable"}`.

## Example

```http
GET /ext/inbox/subscribe HTTP/1.1
Host: hub.example.com
Authorization: Bearer <token for laptop.job-hunt>
A2A-Version: 1.0
A2A-Extensions: https://github.com/MAJIIDMN/a2a-protocol/ext/inbox/v1
Accept: text/event-stream

id: 01JF8Z...
event: item
data: {"itemId":"01JF8Z...","kind":"message","taskId":"t-41","contextId":"c-9","from":"vps.job-hunt","message":{...},"createdAt":"2026-12-20T13:01:00Z","deliveryAttempt":1}

: ping
```
