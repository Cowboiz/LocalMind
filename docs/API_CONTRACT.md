# LocalMind — REST API Contract (v1)

Base URL: `http://127.0.0.1:8000/api/v1` · Format: JSON (UTF-8) · Bound to loopback only.

## Conventions

- Requests with a body must send `Content-Type: application/json` (else `415`).
- Header `X-LocalMind-Token: <token>` — required if `LOCALMIND_API_TOKEN` is set (else `401`).
  An empty token disables auth (the server logs a startup warning); a whitespace-only token is a config error.
  **When `LOCALMIND_APPROVED_DIRS` is non-empty the token is mandatory**: the API does not start without it.
- Browser policy for state-changing methods (`POST`, `PUT`, `PATCH`, `DELETE`), on the API and on the
  frontend proxy: an `Origin` header, if present, must exactly equal a trusted origin (`null` never is);
  a `Sec-Fetch-Site` header, if present, must be `same-origin` or `none` (`same-site` and `cross-site`
  are rejected). Otherwise `403 FORBIDDEN_ORIGIN`, before the token check and before any route runs.
  Requests with neither header (CLI, the proxy after validation) are governed by the token alone.
  Trusted origins: API = `LOCALMIND_TRUSTED_ORIGINS` (empty by default); proxy = its own
  `http://127.0.0.1:<port>` and `http://localhost:<port>`. No CORS headers are ever sent.
- Frontend proxy (`frontend/server.mjs`): exactly one `Host: 127.0.0.1:<port>` or `localhost:<port>`
  (else `400 INVALID_HOST`, nothing forwarded); it forwards only `Accept`, `Content-Type`,
  `Content-Length` and `X-LocalMind-Token`. If the API sends nothing for 135 s the proxy abandons the
  call: `504 UPSTREAM_TIMEOUT` before response headers, otherwise the connection is cut. An unreachable
  or resetting API gives `502 BACKEND_UNREACHABLE` (or a cut connection after headers). Abandoning a
  call closes the HTTP connection only; it does not guarantee that a running generation stops.
- `/docs`, `/redoc` and `/openapi.json` are disabled (`404`) unless `LOCALMIND_ENABLE_API_DOCS=true`.
- Request bodies are limited to `LOCALMIND_MAX_REQUEST_BYTES` (default 262144 = 256 KiB). The limit is
  checked before parsing: a larger `Content-Length`, or a chunked body that grows past the limit,
  returns `413 PAYLOAD_TOO_LARGE` with `details.max_bytes`. An invalid `Content-Length` returns `400`.
- Guard order for `/api/v1/*`: Host (`400`, plain text from TrustedHost) → browser origin (`403`) → token (`401`) →
  body size (`400`/`413`) → content type (`415`) → validation (`400`).
  `415` applies only when the request actually carries body bytes, so `GET`/`DELETE` (and an empty
  chunked body) need no `Content-Type`; any non-empty body must be `application/json`.
- IDs are UUID4 strings. Timestamps are ISO-8601 UTC (`2026-12-05T08:30:00Z`).
- List endpoints: `?limit=` (1–100, default 20) and `?offset=` (≥ 0, default 0).
- Unknown fields in request bodies are rejected (`extra="forbid"`).

### Error format

```json
{ "error": { "code": "VALIDATION_ERROR", "message": "message must not be empty", "details": {} } }
```

| HTTP | code | When |
|------|------|------|
| 400 | `VALIDATION_ERROR` | Body/query invalid |
| 400 | `MODEL_NOT_FOUND` | Model named in the request is not installed in Ollama |
| 400 | `INVALID_HOST` | Frontend proxy: missing, duplicated or foreign `Host` header |
| 401 | `UNAUTHORIZED` | Token missing/wrong |
| 403 | `FORBIDDEN_ORIGIN` | State-changing request from an untrusted `Origin` or a cross-/same-site `Sec-Fetch-Site` |
| 502 | `BACKEND_UNREACHABLE` | Frontend proxy: API not reachable or connection reset before headers |
| 504 | `UPSTREAM_TIMEOUT` | Frontend proxy: API silent for 135 s before sending headers |
| 403 | `PATH_NOT_ALLOWED` | Path outside approved dirs, bad extension, symlink escape |
| 404 | `NOT_FOUND` | Resource id unknown |
| 409 | `JOB_ALREADY_RUNNING` | Index job already running for that directory |
| 413 | `PAYLOAD_TOO_LARGE` | Request body over `LOCALMIND_MAX_REQUEST_BYTES` (any endpoint); code/file over its limit (M5) |
| 415 | `UNSUPPORTED_MEDIA_TYPE` | Not JSON |
| 501 | `NOT_IMPLEMENTED` | Valid request for a feature not built yet (e.g. `mode="rag"` before M4) |
| 503 | `LLM_UNAVAILABLE` | Ollama unreachable, unexpected Ollama response, or the **configured default** model is missing |
| 504 | `LLM_TIMEOUT` | Ollama did not answer within `LOCALMIND_OLLAMA_CHAT_TIMEOUT_SECONDS` |
| 500 | `INTERNAL_ERROR` | Unexpected (no stack trace returned) |

Error `message` texts are safe to show to the user; they never contain request
content, prompts, document text or stack traces. Clients branch on `code`, never on `message`.

---

## Health & Models

### `GET /health`
```json
{ "status": "ok", "ollama": "up", "chat_model_available": true, "embed_model_available": true,
  "indexed_documents": 42, "version": "0.1.0" }
```
`status` is `"degraded"` if Ollama is down (still HTTP 200).
`indexed_documents` is added with indexing (M3); until then the response omits it — clients
must treat it as optional.

### `GET /models`
```json
{ "models": [ { "name": "qwen2.5:7b-instruct", "size_bytes": 4683087332 } ],
  "default_chat_model": "qwen2.5:7b-instruct", "embed_model": "bge-m3" }
```
Errors: `503 LLM_UNAVAILABLE` if Ollama is down, `504 LLM_TIMEOUT` if it does not answer
within `LOCALMIND_OLLAMA_TIMEOUT_SECONDS`.

---

## Chat & Document Q&A

### `POST /chat` — feature CHAT (approved 2026-12-05)

Sends one user message and returns the assistant's answer (non-streaming). The server
owns conversation history: clients send only `conversation_id`, never previous messages.

Request (CHAT scope):

| Field | Type | Rules |
|-------|------|-------|
| `message` | string | required; trimmed; 1–8,000 chars after trim (whitespace-only → 400) |
| `mode` | `"chat"` \| `"rag"` | default `"chat"`; `"rag"` → `501 NOT_IMPLEMENTED` until M4 |
| `conversation_id` | uuid \| null | null → a new conversation is created; unknown id → `404 NOT_FOUND` |
| `model` | string \| null | ≤ 100 chars, pattern `^[\w.\-:/]+$`; null → `LOCALMIND_CHAT_MODEL` |

Unknown fields → `400 VALIDATION_ERROR`. Validation error details give the field location
and message only — never the submitted values or unknown field names.

```json
{ "message": "Giải thích khác nhau giữa list và tuple trong Python", "mode": "chat",
  "conversation_id": null, "model": null }
```

Response `200`:
```json
{
  "conversation_id": "1d6c…",
  "message_id": "a9f0…",
  "mode": "chat",
  "answer": "List có thể thay đổi (mutable), tuple thì không…",
  "model": "qwen3:4b",
  "grounded": false,
  "citations": [],
  "created_at": "2026-12-05T08:30:00Z"
}
```

- `message_id` is the id of the stored **assistant** message.
- `answer` never contains model "thinking" output (`<think>…</think>` is removed).
- In CHAT scope `grounded` is always `false` and `citations` always `[]`. Clients must still
  render `citations` generically so RAG needs no client change.

Errors:

| HTTP | code | When |
|------|------|------|
| 400 | `VALIDATION_ERROR` | Invalid body (see rules above) |
| 400 | `MODEL_NOT_FOUND` | `model` given in the request is not installed |
| 404 | `NOT_FOUND` | `conversation_id` does not exist |
| 415 | `UNSUPPORTED_MEDIA_TYPE` | Body is not `application/json` |
| 501 | `NOT_IMPLEMENTED` | `mode="rag"` before the RAG feature ships |
| 503 | `LLM_UNAVAILABLE` | Ollama down / bad response / configured default model missing |
| 504 | `LLM_TIMEOUT` | Generation exceeded the chat timeout |

**Atomicity:** on any error nothing is stored — no conversation is created and neither the
user nor the assistant message is saved. The client keeps the user's text for retry.

#### RAG extension (M4, additive — not accepted yet)

The RAG feature will add optional request fields `top_k` (int 1–20, default 5) and
`document_ids` (uuid[] ≤ 50), and responses with `mode="rag"` may have `grounded: true`
and non-empty `citations`:

```json
"citations": [
  { "source_index": 1, "document_id": "7b2e…", "document_path": "D:/Docs/Notes/hop_dong.pdf",
    "page": 4, "chunk_id": "7b2e…:12", "score": 0.82,
    "snippet": "Bên B chịu phạt 0,05% mỗi ngày trên số tiền chậm thanh toán…" }
]
```

`mode="rag"` with no relevant chunks → `answer` is the fixed "not found" message,
`grounded: false`, `citations: []`.

---

## Conversations — feature M1b (finalized 2026-12-06)

Conversations are created only by `POST /chat` (no `POST /conversations`). No schema migration:
`conversations` 1 ─< `messages` with `ON DELETE CASCADE` (migration 001).

**Path id:** `{id}` must be a UUID4 string, otherwise `400 VALIDATION_ERROR` (same rule as
`conversation_id` in `POST /chat`); a well-formed but unknown id → `404 NOT_FOUND`.

### `GET /conversations?limit=20&offset=0`
```json
{ "items": [ { "id": "1d6c…", "title": "Hợp đồng có điều khoản phạt…", "message_count": 6,
               "created_at": "…", "updated_at": "…" } ],
  "total": 1 }
```
- Order: `updated_at` DESC, then `id` DESC (deterministic tie-break). `updated_at` changes
  whenever a chat turn is stored, so the last-used conversation comes first.
- `limit` 1–100 (default 20), `offset` ≥ 0 (default 0); out of range / not an integer → `400`.
- `total` = number of conversations; `items` and `total` come from one read transaction.
- `title` = the first user message truncated to 60 characters (set by `POST /chat`).

### `GET /conversations/{id}/messages`
```json
{ "conversation_id": "1d6c…",
  "items": [ { "id": "…", "role": "user", "mode": "chat", "content": "…", "model": null,
               "citations": [], "created_at": "…" } ] }
```
- All messages of the conversation, oldest first: `created_at` ASC, then insertion order
  (a stored turn is always user → assistant). `model` is `null` for user messages.
- `citations` is always `[]` until RAG (M4). Content is the normalized answer actually stored.
- Errors: `400` bad id, `404` unknown id.

### `DELETE /conversations/{id}` → `204` (no body)
- Deletes the conversation and, by foreign-key cascade, all its messages (and citations, M4)
  in one transaction. Unknown id → `404` (so a second delete returns `404`); bad id → `400`.

### Concurrency rules (send vs. delete)
- `POST /chat` with a `conversation_id` that is deleted **while the answer is generated** returns
  `404 NOT_FOUND` and stores nothing: the conversation is never re-created and no orphan
  messages exist. The check happens in the same write transaction that stores the turn.
- Deleting a conversation never affects other conversations (isolation by `conversation_id`).

---

## Documents & Indexing

### `GET /directories`
Read-only list of approved directories from config (cannot be changed via API).
```json
{ "items": [ { "id": "notes", "path": "D:/Docs/Notes", "exists": true } ] }
```

### `POST /index/jobs`
```json
{ "directory_id": "notes", "force": false }
```
`force=true` re-embeds even unchanged files. Response `202`:
```json
{ "job_id": "c31a…", "status": "queued" }
```
Errors: `404` unknown directory_id, `409` job running.

### `GET /index/jobs/{job_id}`
```json
{ "id": "c31a…", "directory_id": "notes", "status": "running",
  "total_files": 120, "processed": 37, "indexed": 30, "skipped": 5, "failed": 2,
  "error": null, "created_at": "…", "finished_at": null }
```

### `GET /documents?status=indexed&directory_id=notes&limit=20&offset=0`
```json
{ "items": [ { "id": "7b2e…", "path": "D:/Docs/Notes/hop_dong.pdf", "directory_id": "notes",
               "file_type": "pdf", "size_bytes": 182233, "status": "indexed",
               "chunk_count": 48, "error": null, "indexed_at": "…" } ],
  "total": 1 }
```
`status` filter ∈ `indexed | failed | no_text | deleted`.

### `DELETE /documents/{id}` → `204`
Removes vectors and marks the record `deleted`. **Never deletes the file on disk.**

---

## Code Assistance

### `POST /code/analyze`

| Field | Type | Rules |
|-------|------|-------|
| `task` | `"explain"` \| `"review"` | required |
| `code` | string \| null | ≤ 200 KB; exactly one of `code` / `file_path` |
| `file_path` | string \| null | must pass PathGuard; extension in code allowlist (`.py .js .ts .java .cs .go .rs .sql .md …`) |
| `language` | string \| null | ≤ 30 chars; auto-detected from extension if null |
| `question` | string \| null | ≤ 2,000 chars, extra instruction |
| `conversation_id` | uuid \| null | to save in a conversation |
| `model` | string \| null | |

Response `200` (`review`):
```json
{
  "conversation_id": "…", "message_id": "…", "task": "review",
  "summary": "Function works but has an SQL injection risk.",
  "issues": [
    { "severity": "high", "line": 14, "category": "security",
      "description": "User input concatenated into SQL.",
      "suggestion": "Use parameterized query: cursor.execute(sql, (name,))" }
  ],
  "raw_text": "…full model output…",
  "structured": true
}
```
For `explain`: `summary` holds the explanation, `issues: []`. If the model output
cannot be parsed into issues, `structured: false` and the client shows `raw_text`.

`severity` ∈ `low | medium | high`; `category` ∈ `bug | security | performance | readability | style`.

---

## Post-MVP (reserved, not implemented)

- `POST /chat/stream` — Server-Sent Events token streaming.
- `GET /documents/{id}/chunks` — inspect chunks for debugging retrieval.
