# Extension: artifact-store

- **URI:** `https://github.com/MAJIIDMN/a2a-protocol/ext/artifact-store/v1`
- **Kind:** method
- **Status:** draft for v0.2.0 (v1 approved 2026-12-20; v0.2 scopes files to sessions)

## Purpose

Message bodies are size-limited (1 MB by default). Logs, reports, patches and datasets go to the
hub's file store, and messages reference them with a core `FilePart` URL.

## Declaration

On the hub card:

```json
{
  "uri": "https://github.com/MAJIIDMN/a2a-protocol/ext/artifact-store/v1",
  "description": "Upload large files and reference them from messages",
  "required": false,
  "params": { "maxFileBytes": 52428800, "uploadUrlTtlSeconds": 600, "downloadUrlTtlSeconds": 900 }
}
```

## Flow

1. `artifacts/CreateUpload` returns a short-lived signed upload URL and a `fileId`.
2. The client `PUT`s the bytes to that URL (`Content-Type` as declared).
3. `artifacts/Complete` verifies size and SHA-256 and makes the file available.
4. The client sends a message with a `FilePart` whose `url` is the file's stable hub URI
   `https://<hub>/files/<fileId>`, `mediaType`, and `name`.
5. A reader fetches the stable URI with its own bearer token, or calls `artifacts/GetDownload`
   for a signed URL it can pass to a tool that cannot send headers.

## Methods

### `artifacts/CreateUpload`

- Request: `{ "contextId": "ses_…", "name": "string", "mediaType": "string", "sizeBytes": n, "sha256": "hex" }`
- The caller must be a member of the session.
- Response: `{ "fileId": "string", "uploadUrl": "string", "expiresAt": "RFC 3339" }`

### `artifacts/Complete`

- Request: `{ "fileId": "string" }`
- Response: `FileInfo { fileId, contextId, name, mediaType, sizeBytes, sha256, uri, createdBy, createdAt }`

### `artifacts/GetDownload`

- Request: `{ "fileId": "string" }`
- Response: `{ "downloadUrl": "string", "expiresAt": "RFC 3339" }`

### `artifacts/List`

- Request: `{ "contextId": "ses_…", "pageSize"?, "pageToken"? }`
- Response: `{ "files": [FileInfo], "nextPageToken"? }`

### `artifacts/Delete`

- Request: `{ "fileId": "string" }` (the creator, the session's owner device, or the hub admin)
- Response: `{}`

## Errors

| Code | HTTP | Meaning |
|---|---|---|
| 4220 | 413 | File larger than `maxFileBytes` |
| 4221 | 422 | Size or SHA-256 mismatch on complete |
| 4222 | 404 | File not found or not visible |
| 4223 | 410 | Upload URL expired before complete |

## Security

- Scopes: `artifacts:write` for upload, complete and delete; `tasks:read` for list and download.
- Files are visible only to members of their session. A revoked member loses access at once,
  including through download URLs issued before the revocation.
- Signed URLs are single-file, short-lived and carry no other permission.
- Files follow the hub retention policy (default 90 days) unless their context is marked `keep`.
- Hubs SHOULD reject executable media types by default (configurable).
