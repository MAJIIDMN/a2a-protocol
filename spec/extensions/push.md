# Extension: push

- **URI:** `https://github.com/MAJIIDMN/a2a-protocol/ext/push/v1`
- **Kind:** method
- **Status:** draft for v0.6.0

## Purpose

Tells an owner's browser that an approval request waits, with the page closed. A phone becomes a
device like any other: it enrolls with an invite link, keeps its key in the browser, and decides
requests with `approval/Decide`. This extension adds the notifications, using Web Push
([RFC 8030](https://www.rfc-editor.org/rfc/rfc8030)), message encryption
([RFC 8291](https://www.rfc-editor.org/rfc/rfc8291)) and VAPID
([RFC 8292](https://www.rfc-editor.org/rfc/rfc8292)). No third-party account is needed: the
browser's own push service carries the message.

## Declaration

```json
{
  "uri": "https://github.com/MAJIIDMN/a2a-protocol/ext/push/v1",
  "description": "Web Push to a device's browser for approval requests",
  "required": false,
  "params": { "enabled": true }
}
```

`enabled` is false when the hub has no VAPID key.

## Rules

- A subscription belongs to the device that made it. A device has at most 10; a new one beyond
  that replaces its oldest. Subscribing an endpoint again moves it to the caller.
- The endpoint must be an `https` URL on a host name. IP addresses and `localhost` are refused,
  since the hub posts to the endpoint.
- When a device asks for an approval and no grant lets the request through, the hub sends a note
  to every subscription of the owner's other devices that are not disabled. The device that asks
  is never told about its own request.
- The note is encrypted for the browser (`aes128gcm`), so the push service cannot read it. The hub
  signs each request with its VAPID key; the token's `sub` is the hub URL.
- A push service answer of 404 or 410 removes the subscription. Other failures are logged and do
  not affect the approval request.

## Note

The decrypted payload, as the service worker receives it:

```json
{
  "type": "approval",
  "requestId": "req_1",
  "title": "Approve git.push?",
  "body": "Push 2 commits to main (alice.vps-claude, alice/website)",
  "url": "/app"
}
```

## Methods

### `push/Key` (`tasks:read`)

- Request: `{}`
- Response: `{ "publicKey": "BEl6..." }`, the VAPID public key as an uncompressed P-256 point in
  base64url, for `PushManager.subscribe({ applicationServerKey })`.

### `push/Subscribe` (`tasks:send`)

- Request: what `PushSubscription.toJSON()` returns:
  `{ "endpoint": "https://...", "keys": { "p256dh": "...", "auth": "..." } }`
- Response: `{ "endpoint": "https://..." }`

### `push/Unsubscribe` (`tasks:send`)

- Request: `{ "endpoint": "https://..." }`
- Response: `{ "removed": 1 }`; 0 when the caller has no subscription with that endpoint.

## The approval app

The hub serves a small web app at `/app`, and at `/enroll` so an invite link opened in a browser
can enroll that browser:

- It makes a P-256 key with WebCrypto, not extractable, and keeps it in IndexedDB. It enrolls
  with the invite code from the link's fragment, which the browser never sends to the hub.
- It signs a `private_key_jwt` client assertion with that key for each access token, as any other
  device does.
- It lists pending requests with `approval/List`, decides them with `approval/Decide`, and
  subscribes with `push/Subscribe`. Its service worker shows the note and opens `/app` on a tap.
- Its pages carry a content security policy that allows scripts from the hub only.

Safari on iPhone and iPad delivers Web Push only to a page added to the Home Screen (iOS 16.4 or
later).

## Errors

| Code | HTTP | Meaning |
|---|---|---|
| 4400 | 409 | Push notifications are turned off on this hub |
| 4401 | 400 | Not a push subscription: bad endpoint or keys |
