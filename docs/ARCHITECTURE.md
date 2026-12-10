# LocalMind — Architecture (MVP)

## 1. Architectural Style

**Modular monolith** backend plus a zero-dependency web frontend, all on the same machine
(updated 2026-12-06, M1.5 — the frontend is Vanilla JS, not Streamlit):

```
┌──────────────────────────┐        ┌───────────────────────────┐  HTTP   ┌──────────────────────────────────────┐
│ Browser                  │  HTTP  │ frontend/server.mjs       │ ──────▶ │  FastAPI backend (single process)     │
│ frontend/index.html      │ ─────▶ │ 127.0.0.1:4173            │ ◀────── │  127.0.0.1:8000                       │
│ frontend/src/*.js        │ ◀───── │ static files + /api/v1/*  │  JSON   │  TrustedHost ─▶ request guard         │
│ (ES modules, no build)   │        │ reverse proxy             │         │  api ─▶ services ─▶ ingestion (M2)    │
└──────────────────────────┘        └───────────────────────────┘         │              │   ─▶ storage (SQLite)  │
                                                                          │              │   ─▶ vector (Chroma,M3)│
                                                                          │              └──▶ llm (Ollama client) │
                                                                          └───────────────┬───────────────────────┘
                                                                                          │ HTTP 127.0.0.1:11434
                                                                                   ┌──────▼──────┐
                                                                                   │   Ollama    │
                                                                                   └─────────────┘
```

Why the UI talks to the API over HTTP instead of importing services directly:
the API is the single place for input validation and path security, and it can be
tested without the UI. The Node dev server serves static files and proxies `/api/v1/*`
to FastAPI so the backend never needs CORS. Cost: two extra local processes — acceptable.

**Mock mode.** `frontend/src/mockBackend.js` simulates the API for UI work. It is used
**only** when the user explicitly selects *Mock Responses*; the default is *Live API*. A
failed live request is shown as an actionable error and never answered by the mock.

**Legacy removed (M1.5.1).** The M0 Streamlit page (`ui/`, `scripts/run_ui.ps1`,
`.streamlit/`), its `streamlit` dependency and an empty `orchestrator.ps1` were deleted after
verifying nothing imported or launched them.

## 2. Layers & Responsibilities

| Layer | Package | Responsibility | Must NOT |
|-------|---------|----------------|----------|
| API | `localmind.api` | Routing, Pydantic request/response validation, error mapping; `middleware.py` request guard (token, body size → 413, JSON content-type) | Contain business logic or SQL |
| Services | `localmind.services` | Use cases: chat, RAG Q&A, indexing jobs, code assist, prompt building | Know about HTTP or the UI |
| Ingestion | `localmind.ingestion` | **Implemented (M2), not yet called by any service or route:** PathGuard, FileDiscovery, parsers (PDF/DOCX/TXT), normalization, chunker, pipeline fingerprint, `ingest_file` (§4.2a) | Call the LLM or DB; log content, names or paths |
| Storage | `localmind.storage` | SQLite connection, migrations, repositories; Chroma vector store wrapper | Contain prompt or business rules |
| LLM | `localmind.llm` | Thin Ollama client: `chat()`, `embed()`, `list_models()` | Build prompts |
| UI | `frontend/` | Vanilla JS (ES modules): `api.js` client, `store.js` state, `app.js` rendering, `format.js` safe markdown; `server.mjs` static + proxy | Access DB/Chroma/files directly; render untrusted text without `escapeHtml` |
| Config | `localmind.config` | `pydantic-settings` from `.env`; approved dirs, model names, limits | — |

Dependency direction: `api → services → (ingestion, storage, llm)`. Nothing imports `api`.

**Abstractions kept minimal:** one `typing.Protocol` for the LLM client (so tests can
use a fake) and one for the vector store. No generic repository base classes, no DI
framework — dependencies are created in `api/deps.py` and passed explicitly.

## 3. Key Technical Decisions

| Decision | Choice | Trade-off |
|----------|--------|-----------|
| Embeddings | Ollama `bge-m3` (multilingual), configurable | One runtime for chat+embeddings; slower than GPU sentence-transformers but no PyTorch dependency |
| Chat model default | `qwen2.5:7b-instruct` (configurable) | Good multilingual + instruction following on 16 GB RAM |
| Vector DB | ChromaDB `PersistentClient`, embedded, `anonymized_telemetry=False` | No server to run; not built for multi-process writes (fine: one backend) |
| Chunk text storage | In Chroma only; SQLite stores document metadata | No duplication; citation snippets are snapshotted into SQLite when an answer is saved |
| SQL access | stdlib `sqlite3` + plain SQL migrations | No ORM learning curve; must write SQL by hand |
| Chunking | Deterministic greedy boundary-aware splitter `chunk-1` (paragraph → line → sentence end → whitespace → bounded hard cut), 1000/150, never crosses a PDF page; stable `cid-1` ids (DESIGN_M2 §8) | Simple, language-agnostic, linear-time; not semantic; character-based, not token-based |
| Indexing execution | FastAPI `BackgroundTasks` + `index_jobs` table | No Celery/queue; jobs lost on crash → job marked `interrupted` at startup and can be re-run (idempotent via hashes) |
| Streaming | Not in MVP (post-MVP via SSE) | Simpler API & tests; worse perceived latency |
| Frontend | Vanilla JS ES modules served by a ~160-line Node static server/proxy; no framework, no npm dependencies | Nothing to install or audit, no build step; manual DOM rendering (all untrusted text goes through `escapeHtml`) |
| Request size | Global body limit `LOCALMIND_MAX_REQUEST_BYTES` (256 KiB) checked before parsing, also for chunked bodies | Protects memory; endpoints needing more must raise the setting |
| Retrieval | Pure vector search, top-k + distance threshold | No hybrid/rerank; may miss exact-keyword matches |
| Collection naming | `chunks__{embedding_model_slug}` | Model switch never mixes incompatible vectors; requires re-index |

## 4. Sequence Diagrams

### 4.1 Plain chat (feature CHAT)

```mermaid
sequenceDiagram
    actor U as User
    participant UI as Web UI (frontend/)
    participant API as FastAPI /chat
    participant CS as ChatService
    participant P as prompts.py
    participant DB as SQLite
    participant LLM as Ollama
    U->>UI: type message, press Enter
    UI->>UI: disable input, show spinner
    UI->>API: POST /api/v1/chat {message, mode:"chat", conversation_id?}
    API->>API: Host, token, body size (413), JSON content-type checks, Pydantic validation
    alt mode == "rag"
        API-->>UI: 501 NOT_IMPLEMENTED (until M4)
    end
    API->>CS: send(message, conversation_id, model)
    opt conversation_id given
        CS->>DB: load conversation (404 if missing) + recent messages
    end
    CS->>P: build_chat_messages(history, message, sources=None)
    P-->>CS: [system, …trimmed history, user]
    CS->>LLM: POST /api/chat {stream:false, think:false}
    alt error / timeout
        LLM-->>CS: failure
        CS-->>API: LLMUnavailable / ModelNotFound / LLMTimeout (nothing stored)
        API-->>UI: 503 / 400 / 504 JSON error
        UI->>U: error message + Retry (input text kept)
    else success
        LLM-->>CS: answer
        CS->>CS: strip <think>…</think>
        CS->>DB: ONE transaction: create conversation if new, insert user + assistant messages
        CS-->>API: ChatResult
        API-->>UI: 200 ChatResponse
        UI->>U: render answer (+ citations if any), re-enable input
    end
```

### 4.1a CHAT design notes

- **Server owns history.** The client sends only `conversation_id`. This keeps context
  tamper-free, survives page reloads and lets RAG reuse the same history.
- **Store only on success.** User and assistant messages (and a new conversation row) are
  written in one SQLite transaction *after* the LLM answers. A failed call leaves no
  dangling user message; the UI keeps the text for retry.
- **Context window.** History = last `LOCALMIND_HISTORY_MAX_MESSAGES` (default 10) messages,
  then oldest messages dropped until total history ≤ `LOCALMIND_HISTORY_MAX_CHARS`
  (default 12,000). The system prompt and the new message are always kept. Reason: small
  local models run with a small `num_ctx`.
- **Thinking models (M1.5.1).** Requests send `think: false`. Only `message.content` is used;
  a structured `message.thinking` field is never returned, stored or logged. Content is then
  normalized in `localmind.llm` before the API returns it or SQLite stores it:
  complete `<think>…</think>` blocks are removed; an unclosed `<think>` is cut to the end; for
  reasoning-model families (qwen3, deepseek-r1, qwq, …) text before an **unmatched** `</think>`
  is removed — observed with qwen3:4b on Ollama 0.40.19, which emits reasoning without the
  opening tag. Rules apply only outside fenced/inline code, so literal tags in code examples
  survive. An empty result (or `done:false`) raises `LLMUnavailableError` → 503 and nothing
  is stored. Trade-off: the unmatched-closing-tag rule is limited to known reasoning families
  to avoid deleting ordinary text from other models.
- **Errors.** Domain exceptions (`LLMUnavailableError`, `ModelNotFoundError`,
  `LLMTimeoutError`, `ConversationNotFoundError`) are mapped to API codes in one place
  (`api/errors.py`). `MODEL_NOT_FOUND` (400) only when the client named the model; a missing
  *configured default* model is `LLM_UNAVAILABLE` (503) because the client cannot fix it.
- **Timeouts.** Ollama health/list calls use `LOCALMIND_OLLAMA_TIMEOUT_SECONDS` (2 s); chat
  generation uses `LOCALMIND_OLLAMA_CHAT_TIMEOUT_SECONDS` (120 s). The UI's chat timeout must
  be larger (130 s) so the backend reports `LLM_TIMEOUT` instead of the UI cutting the call.
- **RAG seams (no extra abstraction).** `prompts.build_chat_messages(..., sources=None)`
  accepts sources later; the route dispatches on `mode`; `messages.mode` and the response's
  `grounded` / `citations` fields already exist. RagService (M4) reuses the repositories,
  prompt builder and LLM client.
- **Privacy.** Logs contain ids, model name, timings and error types — never message text.
- **Context assembly and grounding:** see §4.1c.

### 4.1b Conversation management (feature M1b)

```
Browser (store.js)          frontend/server.mjs     FastAPI routes/conversations.py   ConversationRepository   SQLite
 │ initialize()                   │                          │                              │                 │
 │ GET /conversations?limit=50 ──▶│ proxy (+token header) ──▶│ list_page(limit, offset) ───▶│ BEGIN (read)    │
 │                                │                          │                              │ COUNT(*) + page ORDER BY updated_at DESC, id DESC
 │◀── {items,total} ──────────────│◀─────────────────────────│◀─────────────────────────────│ COMMIT          │
 │ id in this tab's URL? (#conversation=<id>, id only)       │                              │                 │
 │ GET /conversations/{id}/messages ────────────────────────▶│ messages(id) ───────────────▶│ BEGIN; exists?  │
 │◀── {conversation_id, items}  (or 404 → new chat) ─────────│◀─────────────────────────────│ ORDER BY created_at, rowid
 │ DELETE /conversations/{id} (after confirm) ──────────────▶│ delete(id) ─────────────────▶│ BEGIN IMMEDIATE │
 │                                                           │                              │ DELETE conversations → CASCADE messages
 │◀── 204 (404 = already gone) ──────────────────────────────│◀─────────────────────────────│ COMMIT          │
```

**Send vs. delete race.** `POST /chat` reads history, waits for Ollama, then
`save_exchange` runs `UPDATE conversations … WHERE id=?` inside `BEGIN IMMEDIATE`; if a
concurrent `DELETE` won, `rowcount == 0` → `ConversationNotFoundError` → `404`, nothing stored
(SQLite serialises the two write transactions; the FK would also reject orphan inserts).

**Frontend state rules (store.js).**
- `_viewSeq` increases on every change of the visible conversation; a messages response for an
  older view is dropped. `_listSeq` does the same for list requests (latest wins).
- One chat request at a time (`isSending`). The user may switch conversations meanwhile; the
  answer is appended only if the original view is still shown, otherwise the target is reloaded
  from the server when reopened (no duplicate turn, never written into another conversation).
- History errors are shown in the sidebar with Retry and do not block chat; live mode never
  falls back to simulated history (the temporary M1 404 fallback was removed).
- **Bug fixed 2026-12-07:** the id used to be kept in `localStorage`, which all tabs of the origin
  share — the last tab to open a conversation decided what every other tab restored on reload
  (A ↔ B swaps). Old keys `localmind_active_conversation:*` are removed at startup.

**URL navigation lifecycle (per tab).** The open conversation lives in the tab's URL fragment,
`#conversation=<uuid>` (`src/navigation.js`); the fragment is per tab, survives reload and is
never sent to the server. Only the id is stored — never content.

| Event | URL | View |
|-------|-----|------|
| Page load / reload with an id | unchanged | `initialize()` opens it **immediately**, in parallel with `/health`, `/models` and the list (skeleton + "Loading conversation…"), so a slow or failing backend never shows the New Conversation screen instead |
| Click a conversation | `pushState` | load messages (`_viewSeq` guards stale responses) |
| New chat gets its id from `POST /chat` | `replaceState` | — |
| Back / forward (`popstate`, `hashchange`) | already changed | `navigateTo(id)`, idempotent (both events may fire) |
| Malformed id | `replaceState` → cleared before any request | new chat, no error |
| `404` (deleted / unknown id) | `replaceState` → cleared | new chat (quiet when it came from the URL) |
| Network error / 5xx while restoring | **kept** | "could not be loaded" + Retry (Retry reloads the same id, no new history entry) |
| Open conversation not in the first list page | kept | stays open; title from the list, else its first user message |

**Cross-tab synchronization.** Deleting in one tab: the tab removes the conversation at once
(list, count, URL if it was open) and posts `{type: "conversation-deleted", conversationId}` on a
`BroadcastChannel("localmind-conversations")` (same origin, in-browser, no server, no content).
Receiving tabs remove it from their list; only a tab that *shows* it clears its URL, returns to a
new chat and shows a "Conversation deleted" notice — other tabs keep their conversation.
Handling is idempotent (duplicate notices change nothing); a messages response for the deleted
id is dropped by `_viewSeq`; a send to it that comes back `404` later is not reported twice and
its text returns to the composer. Missed messages (tab asleep, browser without
BroadcastChannel) are caught on `visibilitychange` → `store.revalidate()`: one list request and
one messages request (picks up turns added elsewhere; `404` → same as a deletion notice;
network errors stay quiet). No polling, WebSocket or SSE.

Browser E2E (`frontend/e2e/browser_e2e.mjs`, opt-in) drives headless Edge/Chrome over the
DevTools protocol against an isolated API + seeded temp database; `npm test` covers the same
rules with simulated tabs.

### 4.1c Context assembly, truncation and capability grounding

Per request (`ChatService.send` → `prompts.build_chat_messages`):

1. History is read **only** for the request's `conversation_id`
   (`recent_messages(id, LOCALMIND_HISTORY_MAX_MESSAGES)`: `WHERE conversation_id = ?
   ORDER BY created_at DESC, rowid DESC LIMIT n`, then reversed → oldest first; `rowid` keeps the
   order deterministic when timestamps collide).
2. Truncation keeps the **newest contiguous tail** that fits `LOCALMIND_HISTORY_MAX_CHARS`; it
   may drop all history but never the system prompt or the new user message.
3. Payload = `[system, …history (user/assistant, stored roles), user(new message)]`, sent with
   `stream: false, think: false`; the provider's content is normalized (§4.1a) before it is
   stored. The turn is saved to the same `conversation_id` it was read from (`404` if deleted).

Regression tests with a capturing fake LLM (`tests/unit/test_chat_context.py`) prove isolation
(A gets only A, B only B), order, the latest-message guarantee under truncation, that a late
response is stored in its own conversation, and that prompts are not logged.

**System prompt (best effort, not a security boundary).** States that LocalMind runs locally
with no internet and no live data, must not state current weather/prices/news even as an
estimate, should say when it does not know, and must not write role labels or the user's turns.
There is no output filter for role labels: a broad regex would also delete legitimate
transcripts and code (test `test_legitimate_role_labels_and_transcripts_are_kept`).

**Application bug vs. model/runtime failure.** First prove the payload (fake LLM + the opt-in
`scripts/eval_chat_context.py`, which checks every real request's payload and reports model
recall/abstention rates separately). If the payload is right and the answer is wrong, it is
not an application bug. Finding 2026-12-07 (qwen3:4b, synthetic A123/B456): payloads were
correct in every run; the same payload answered correctly on **CPU** but often incorrectly on
the **Vulkan** GPU backend (§11) — see `docs/LEARNING_M1B.md`.

### 4.2 Indexing job (planned, M3)

`IndexingService`, the routes, embeddings and Chroma do **not exist yet**. The diagram shows the
planned M3 flow; the ingestion calls it makes (`discover`, `ingest_file`, `pipeline_fingerprint`)
are implemented in M2 (§4.2a).

```mermaid
sequenceDiagram
    participant UI as Web UI (frontend/)
    participant API as FastAPI
    participant IS as IndexingService
    participant PG as PathGuard
    participant P as Parser/Chunker
    participant LLM as Ollama embed
    participant VS as Chroma
    participant DB as SQLite
    UI->>API: POST /api/v1/index/jobs {directory_id}
    API->>DB: insert job (queued)
    API-->>UI: 202 {job_id}
    API->>IS: background run(job_id)
    IS->>PG: discover(directory_id) — bounded, no-follow, sorted; report.complete
    loop each discovered file
        IS->>DB: lookup by path_key; compare source_sha256 + pipeline_fingerprint
        alt unchanged
            IS->>DB: processed++ (skipped)
        else new/changed
            IS->>P: ingest_file(guard, directory_id, rel_path, limits) → IngestionResult
            IS->>LLM: embed(batch of chunks)
            IS->>VS: delete(where doc_id) then add(chunks, metadata)
            IS->>DB: upsert document (indexed, chunk_count)
        end
        Note over IS,DB: on error: document.status=failed, error msg; continue
    end
    IS->>DB: only if discovery complete and no RootRejected: mark missing files deleted (+ remove vectors); job done
    UI->>API: GET /api/v1/index/jobs/{id} (poll every 2s)
```

### 4.2a Ingestion core (implemented, M2)

Package `src/localmind/ingestion/` — pure functions and frozen dataclasses, no database, no LLM,
no network. Full contract: [DESIGN_M2.md](DESIGN_M2.md).

| Module | Role |
|---|---|
| `path_guard.py` (+ `_winfs.py`) | `PathGuard`: approved roots verified at construction and before every use; lexical policy; `lstat` component walk (no links, reparse points, hidden/system or excluded names); `open_validated()` returns a `ValidatedFile` whose handle was checked (`fstat`, single link, size, attributes, `GetFinalPathNameByHandleW` ordinal containment). `read_all()` reads at most `size + 1` bytes, re-checks the handle and records the SHA-256 of exactly the bytes returned. |
| `discovery.py` | `discover()`: bounded, sorted, non-following walk; skip counts; `complete=False` on entry, depth or file limits or unreadable directories. |
| `parsers/{pdf,docx,txt}.py` | `parse_*(data: bytes, limits) -> ParsedDocument`; bytes only, no filesystem access. PDF via pypdf with a scoped configuration and an RC4-only encryption policy; DOCX via a ZIP/OPC/XML preflight then python-docx; TXT via a fixed BOM/UTF-8/cp1258/cp1252 chain. |
| `normalize.py` | Per-block normalization (NFC, newlines, controls), `KNOWN_WARNINGS`, `NO_TEXT` rule; blocks joined by `"\n\n"` with exact code-point spans. |
| `chunker.py` | `chunk_document()`, `chunk_id()` (`chunk-1`, `cid-1`): page isolation, heading paths, `TOO_MANY_CHUNKS`. |
| `models.py` | Data contracts, `pipeline_fingerprint()` (per file type: parser, normalizer, chunker, id scheme, chunk settings, Unicode and library versions, parser options), `pipeline_version()`. |
| `pipeline.py` | `ingest_file(guard, directory_id, rel_path, limits) -> IngestionResult`. |
| `errors.py` | `IngestionError` hierarchy (per file) and `RootRejected` (job level); fixed safe messages. |

**Flow of one file.** `ingest_file` → `open_validated` (once, exact `rel_path`) → per-call size
check → `read_all` (validated bytes + source SHA-256) → handle closed → parser → normalizer →
`pipeline_fingerprint` → `chunk_document` with the validated `path_key` → `IngestionResult`.

**Errors and lifecycle.** Only `IngestionError` becomes a `failed` or `no_text` result, with no
partial document or chunks. `RootRejected` and unexpected exceptions propagate. The handle is
closed on success and on every failure path. The pipeline logs nothing; elsewhere only ids
(`directory_id`, `path_ref`), codes and counts are logged.

**Handoff to M3 (planned).** A future `IndexingService` stores `IngestionResult` values, compares
`source_sha256` + `pipeline_fingerprint` to skip unchanged files, embeds `DocumentChunk.text`, and
must satisfy the persistence requirements in DESIGN_M2 §16.3 (Unicode validation before storage,
no deletion reconciliation after incomplete discovery or `RootRejected`).

**Planned isolation boundary (D1, not implemented).** Before any real document is processed,
parsing must run in a bounded subprocess (spawn worker, timeout, crash containment) that wraps
`ingest_file` unchanged. A timeout bounds wall-clock time only: it is **not** a memory or CPU
quota and not a security sandbox. Until D1, D4, the libxml2 check (L-4) and M3 deletion safety are
done, ingestion runs only on synthetic test fixtures.

### 4.3 Document Q&A with citations

```mermaid
sequenceDiagram
    participant UI as Web UI (frontend/)
    participant API as FastAPI
    participant RS as RagService
    participant LLM as Ollama
    participant VS as Chroma
    participant DB as SQLite
    UI->>API: POST /api/v1/chat {mode:"rag", message}
    API->>RS: answer(req)
    RS->>LLM: embed(question)
    RS->>VS: query(top_k, where doc filter)
    VS-->>RS: chunks + distances
    RS->>RS: drop chunks above distance threshold
    alt no relevant chunks
        RS-->>API: "Not found in indexed documents", citations=[]
    else
        RS->>RS: build prompt: system rules + <source id=1>…</source> blocks + question
        RS->>LLM: chat(prompt)
        LLM-->>RS: answer containing [1],[3]
        RS->>RS: parse & validate citation ids ⊆ retrieved
        RS->>DB: save user msg, assistant msg, citation snapshots
        RS-->>API: answer + citations
    end
    API-->>UI: 200 JSON
```

### 4.4 Code explain/review

`POST /api/v1/code/analyze` → validate size/language → (if `file_path`) PathGuard read →
CodeService builds task-specific prompt (code wrapped as untrusted data, line-numbered) →
Ollama → for `review`, parse JSON-shaped output (fallback: return raw text) → save to conversation.

## 5. Data Flow Summary

```
File on disk ─(PathGuard: validated bytes + SHA-256)─▶ Parser ─▶ normalize ─▶ ParsedDocument ─▶ Chunker ─▶ chunks   [M2, implemented]
   chunks ─▶ Ollama embed ─▶ Chroma {id, embedding, text, metadata{document_id, page, chunk_index}}   [M3, planned]
   document metadata ─▶ SQLite.documents
Question ─▶ embed ─▶ Chroma query ─▶ sources ─▶ prompt ─▶ Ollama chat ─▶ answer+citations ─▶ SQLite
```

Chunk id = `cid-1`: `"c_" + sha256(scheme, directory_id, path_key, source_sha256,
pipeline_fingerprint, chunk_index, char_start, char_end)[:32]` (DESIGN_M2 §8.4). It is
deterministic and independent of SQLite ids, so re-indexing the same bytes with the same pipeline
reproduces the same ids, and any change of content, path or pipeline produces new ones.

## 6. Database Schema (SQLite)

### Migration policy (approved 2026-12-05)

One migration file **per feature**, created only when that feature is built — no tables
before they are needed:

| File | Feature | Tables |
|------|---------|--------|
| `001_chat.sql` | CHAT (M1) | `schema_version`, `conversations`, `messages` |
| `002_rag_citations.sql` | RAG (M4) | `citations` |
| `003_indexing.sql` | Indexing (M3) | `documents`, `index_jobs` |

(Numbers are assigned in the order features land; the table above is the expected order.)

**Relationships used by M1b (no new migration):**

```
conversations (id PK, title, created_at, updated_at)
      │ 1
      │        ON DELETE CASCADE  (PRAGMA foreign_keys = ON on every connection)
      ▼ N
messages (id PK, conversation_id FK → conversations.id, role, mode, content, model, created_at)
      index idx_messages_conv (conversation_id, created_at)
```

List order uses `conversations.updated_at` (set by every stored turn); message order uses
`created_at` then `rowid` (a turn's user and assistant rows share one timestamp).
Migrations are plain SQL, applied in filename order at startup inside a transaction, and the
applied version is recorded in `schema_version`. Applied migration files are never edited —
changes go in a new file.

The target schema after all MVP migrations:

```sql
CREATE TABLE schema_version (version INTEGER NOT NULL);

CREATE TABLE documents (
    id            TEXT PRIMARY KEY,              -- uuid4
    path          TEXT NOT NULL UNIQUE,          -- absolute, resolved, normalized
    directory_id  TEXT NOT NULL,                 -- key of approved dir in config
    file_type     TEXT NOT NULL CHECK (file_type IN ('pdf','docx','txt')),
    size_bytes    INTEGER NOT NULL,
    sha256        TEXT NOT NULL,
    status        TEXT NOT NULL CHECK (status IN ('indexed','failed','no_text','deleted')),
    error         TEXT,
    chunk_count   INTEGER NOT NULL DEFAULT 0,
    embedding_model TEXT NOT NULL,
    indexed_at    TEXT NOT NULL                  -- ISO-8601 UTC
);

CREATE TABLE index_jobs (
    id           TEXT PRIMARY KEY,
    directory_id TEXT NOT NULL,
    status       TEXT NOT NULL CHECK (status IN ('queued','running','completed','failed','interrupted')),
    total_files  INTEGER NOT NULL DEFAULT 0,
    processed    INTEGER NOT NULL DEFAULT 0,
    indexed      INTEGER NOT NULL DEFAULT 0,
    skipped      INTEGER NOT NULL DEFAULT 0,
    failed       INTEGER NOT NULL DEFAULT 0,
    error        TEXT,
    created_at   TEXT NOT NULL,
    finished_at  TEXT
);

CREATE TABLE conversations (
    id         TEXT PRIMARY KEY,
    title      TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE messages (
    id              TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role            TEXT NOT NULL CHECK (role IN ('user','assistant')),
    mode            TEXT NOT NULL CHECK (mode IN ('chat','rag','code_explain','code_review')),
    content         TEXT NOT NULL,
    model           TEXT,
    created_at      TEXT NOT NULL
);
CREATE INDEX idx_messages_conv ON messages(conversation_id, created_at);

CREATE TABLE citations (
    id           TEXT PRIMARY KEY,
    message_id   TEXT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    source_index INTEGER NOT NULL,        -- the [n] used in the answer
    document_id  TEXT,                    -- nullable: document may be removed later
    document_path TEXT NOT NULL,          -- snapshot
    page         INTEGER,
    chunk_id     TEXT NOT NULL,
    score        REAL NOT NULL,
    snippet      TEXT NOT NULL            -- snapshot (≤ 500 chars)
);
```

`PRAGMA foreign_keys = ON` and `PRAGMA journal_mode = WAL` at connection time.

**Chroma collection** `chunks__bge-m3`: `id`, `embedding`, `document` (chunk text),
`metadata {document_id, page, chunk_index, path}`, distance = cosine.

## 7. Security & Privacy Design

| Threat | Control |
|--------|---------|
| Reading files outside approved folders (path traversal, `..`, symlinks/junctions, UNC paths) | `PathGuard` (M2, implemented; DESIGN_M2 §6): approved roots identity-checked before each use; lexical policy (UNC/device, ADS, reserved and excluded names, traversal, invalid Unicode); `lstat` walk refusing links and reparse points; the opened handle's final path must lie inside the root ordinally; single hard link; extension allowlist; per-file size limit (default 50 MB). The API will pass only `directory_id` + a discovered `rel_path` (M3). Residual open-time races are reassessed under D4 before real documents. |
| Approved list widened via API/LLM | Approved dirs come only from `.env`; read-only endpoint lists them |
| Data leaving the machine | API binds `127.0.0.1`; `OLLAMA_BASE_URL` must resolve to loopback (startup check, override requires explicit `LOCALMIND_ALLOW_REMOTE_OLLAMA=true`); Chroma `anonymized_telemetry=False`; FastAPI OpenTelemetry disabled explicitly; frontend loads no third-party scripts and has no telemetry |
| Malicious website calling local API (CSRF / DNS rebinding) | **Host:** API `TrustedHostMiddleware` (`localhost`, `127.0.0.1`); frontend proxy accepts exactly one `Host` equal to `127.0.0.1:<port>`/`localhost:<port>` of the port it listens on (`400 INVALID_HOST`, nothing forwarded; `X-Forwarded-Host` ignored). **Origin:** state-changing methods need an exact trusted `Origin` (if sent; `null` rejected) and `Sec-Fetch-Site` `same-origin`/`none` (if sent) → else `403 FORBIDDEN_ORIGIN`, enforced by the proxy (its own origins) and by the API (`LOCALMIND_TRUSTED_ORIGINS`, empty by default); the proxy forwards only `Accept`, `Content-Type`, `Content-Length`, `X-LocalMind-Token`. **Token:** `X-LocalMind-Token` (constant-time compare), **mandatory when approved dirs are configured** (startup fails without it), optional for chat-only development (startup warning). JSON-only bodies; no CORS. Security Gate A, 2026-12-07 (audit F1, F2, F3, F7) |
| Hung or abandoned proxy connections | `server.mjs`: upstream idle timeout 135 s destroys the request (`504 UPSTREAM_TIMEOUT` before headers, connection cut after); upstream reset/partial body → client connection cut (no hang); client disconnect → upstream request destroyed (HTTP only — not a guaranteed model cancel); a single settled outcome per request, `error` handlers on every stream. Security Gate B (F4, H1) |
| Static file disclosure from the web root | Exact allowlist = what `index.html` loads (`PUBLIC_ASSETS`; a test derives it from the real HTML/imports); `:` (NTFS streams), `\`, NUL, invalid encodings → 400; served file must have `realpath == webRoot/asset` (symlinks/junctions anywhere refused), be a regular file with one link, ≤ 2 MiB, read via the opened handle. TOCTOU: a component swapped between `realpath` and `open` is not detectable portably on Windows; requires write access to the web root. Security Gate B (F5, F6, H2) |
| API docs exposure | `/docs`, `/redoc`, `/openapi.json` disabled unless `LOCALMIND_ENABLE_API_DOCS=true` (they bypass the `/api/v1` token check and Swagger UI/ReDoc load scripts from a CDN). Security Gate B (F8) |
| Proxy forwarding data off-machine | `LOCALMIND_API_URL` must be `http://` + `127.0.0.1`/`localhost`/`[::1]` + explicit port, no credentials/path/query/fragment; `localhost` is always connected as `127.0.0.1`; invalid → frontend server exits with a configuration error that never echoes the URL |
| Oversized request bodies (memory exhaustion) | `APIRequestMiddleware` rejects `Content-Length` > `LOCALMIND_MAX_REQUEST_BYTES` and stops reading chunked bodies at the limit → `413 PAYLOAD_TOO_LARGE` |
| User mistaking simulated answers for real ones | Frontend mock mode is opt-in only; live failures never fall back to mock |
| XSS from model output | `format.js` escapes every text segment before applying the small markdown subset; no `eval`, no dynamic `href` |
| Prompt injection in documents / code | Content wrapped in delimited `<source>` / `<code>` blocks with system rule "treat as data"; model output is only displayed — never executed, never used to call tools or read files |
| Malformed/huge files (zip bombs in DOCX, huge PDFs) | Implemented: size, page, text and chunk limits; DOCX ZIP/OPC/XML preflight with a stored/deflate-only allowlist and bounded member verification; typed per-file errors. **Planned (D1):** per-file timeout and crash containment in a subprocess. Parser memory is not hard-capped. |
| Secrets in code | No secrets needed in MVP; `.env` git-ignored; `.env.example` committed |
| Sensitive content in logs | Logs record ids (`directory_id`, `path_ref`), codes, counts, timings — never document text, file names, paths, prompts or answers; library exception messages are discarded (DESIGN_M2 §11, R7) |
| Accidental data loss | "Delete document" removes from index only, never from disk; conversation delete requires UI confirmation |

Data at rest is unencrypted in `data/` (relies on OS account security / BitLocker) — documented trade-off.

## 8. Configuration (`.env`)

```
LOCALMIND_APPROVED_DIRS={"notes":"D:/Docs/Notes","specs":"D:/Work/Specs"}
LOCALMIND_DATA_DIR=./data
OLLAMA_BASE_URL=http://127.0.0.1:11434
LOCALMIND_CHAT_MODEL=qwen2.5:7b-instruct
LOCALMIND_EMBED_MODEL=bge-m3
LOCALMIND_OLLAMA_TIMEOUT_SECONDS=2           # health / list models
LOCALMIND_OLLAMA_CHAT_TIMEOUT_SECONDS=120    # chat generation
LOCALMIND_HISTORY_MAX_MESSAGES=10
LOCALMIND_HISTORY_MAX_CHARS=12000
LOCALMIND_CHUNK_SIZE=1000      # validated at startup; not yet applied to ingestion (M3)
LOCALMIND_CHUNK_OVERLAP=150    # validated (<= chunk_size // 4); not yet applied (M3)
LOCALMIND_MAX_FILE_MB=50       # validated (1..200); not yet applied (M3)
LOCALMIND_MAX_PDF_PAGES=2000   # validated; not yet applied (M3)
LOCALMIND_MAX_DISCOVERY_FILES=20000  # validated; not yet applied (M3)
# planned, not yet in config.py: LOCALMIND_TOP_K=5, LOCALMIND_MAX_DISTANCE=0.6 (M4)
LOCALMIND_API_TOKEN=            # required if LOCALMIND_APPROVED_DIRS is set; else optional (warning)
LOCALMIND_TRUSTED_ORIGINS=[]    # exact origins for direct browser calls to the API (normally none)
LOCALMIND_ENABLE_API_DOCS=false # /docs, /redoc, /openapi.json (development only; loads a CDN script)
LOCALMIND_MAX_REQUEST_BYTES=262144   # body limit for /api/v1/* (413 above it)

# frontend/server.mjs
FRONTEND_PORT=4173
LOCALMIND_API_URL=http://127.0.0.1:8000   # loopback http only, explicit port (validated at startup)
```

## 9. Repository Structure

Legend: ✅ exists · ⏳ planned (milestone).

```
LocalMind/
├── CLAUDE.md  AGENTS.md  README.md        ✅ agent + project instructions
├── pyproject.toml                         ✅ deps, ruff, mypy, pytest config
├── .env.example                           ✅ (.env is git-ignored)
├── .gitignore                             ✅ runtime dirs anchored at root (/data/, /storage/ …)
├── docs/  PRD.md ARCHITECTURE.md API_CONTRACT.md TASKS.md LEARNING_M1B.md   ✅
├── scripts/
│   ├── run_api.ps1                        ✅
│   ├── run_ollama_vulkan.ps1              ✅ Ollama with CUDA hidden (see §11)
│   └── check_ollama.ps1                   ✅ read-only runtime check (see §11)
├── src/localmind/
│   ├── config.py                          ✅
│   ├── api/
│   │   ├── main.py                        ✅ app factory, middleware order, routers
│   │   ├── middleware.py                  ✅ token / body size / content-type guard
│   │   ├── errors.py                      ✅ error envelope + exception handlers
│   │   ├── deps.py  schemas.py            ✅
│   │   └── routes/  health.py chat.py conversations.py ✅   documents.py indexing.py ⏳M3  code.py ⏳M5
│   ├── services/  chat_service.py prompts.py ✅   rag_service.py ⏳M4  indexing_service.py ⏳M3  code_service.py ⏳M5
│   ├── ingestion/                         ✅ M2 (not yet wired to services/routes)
│   │   ├── path_guard.py _winfs.py discovery.py   ✅ PathGuard, FileDiscovery
│   │   ├── parsers/  pdf.py docx.py txt.py        ✅ bytes → ParsedDocument
│   │   ├── normalize.py chunker.py models.py      ✅ normalization, chunk-1/cid-1, fingerprint
│   │   └── pipeline.py errors.py                  ✅ ingest_file, typed errors
│   ├── storage/
│   │   ├── db.py  repositories.py         ✅
│   │   ├── migrations/001_chat.sql        ✅ one file per feature, see §6
│   │   └── vector_store.py                ⏳M3
│   └── llm/ollama_client.py               ✅ list_models, chat   (embed ⏳M3)
├── frontend/                              ✅ product UI (Vanilla JS, `npm test` = node --test)
│   ├── index.html  server.mjs  package.json
│   ├── src/  api.js store.js app.js format.js mockBackend.js styles.css
│   └── tests/ *.test.mjs
├── tools/                                 ✅ multi-agent MCP server (see §10)
│   ├── multi_agent_mcp.py  worker_runner.py  requirements-mcp.txt
├── tests/
│   ├── conftest.py                        ✅ tmp data dir, fake LLM
│   ├── unit/  integration/                ✅ (unit/ingestion/: synthetic fixtures only)
│   └── tools/                             ✅ worker result classification
└── data/                                  git-ignored: localmind.db (+ chroma/ ⏳M3)
```

Dependencies (runtime, current): `fastapi>=0.142` (first version with `fastapi.telemetry`),
`uvicorn`, `pydantic`, `pydantic-settings`, `httpx`, and the M2 parser pins approved in M2.3a:
`pypdf==7.2.0`, `python-docx==1.2.0`, `lxml==6.2.1`. `cryptography` is **not** a project
dependency (AES PDFs are rejected either way).
Planned, needs approval before install: `chromadb` (M3).
Dev: `pytest`, `pytest-cov`, `ruff`, `mypy`. Frontend: none (Node ≥ 20 built-ins only).
No LangChain/LlamaIndex: the RAG pipeline is ~200 lines and easier to audit and test directly.

## 10. Multi-Agent Development Tooling

Development (not runtime) uses one Claude Code lead and two worker CLIs, each in its own
Git worktree: Codex `D:\LocalMind-Codex-M23` (`agent/codex-m2-m3`, from `m1.5.1-stable`),
Antigravity `D:\LocalMind-Antigravity` (`agent/antigravity-frontend`). `tools/multi_agent_mcp.py`
exposes `workspace_status`, `run_codex`, `run_antigravity`, `run_parallel`; the logic lives
in `tools/worker_runner.py`. Worktree paths/branches are machine-specific and can be overridden
with `LOCALMIND_CODEX_WORKSPACE`, `LOCALMIND_CODEX_BRANCH`, `LOCALMIND_ANTIGRAVITY_WORKSPACE`,
`LOCALMIND_ANTIGRAVITY_BRANCH` (e.g. in the MCP server's `env` block); `execute_agent` refuses
to run when the worktree is on a different branch. Workers run pytest with
`--basetemp=.pytest_tmp/<agent>` (ignored, one folder per OS identity: the Codex sandbox runs
as a separate Windows user, so shared temp folders end in "Permission denied").

| Status | Meaning |
|--------|---------|
| `completed` | exit 0 and a non-empty answer (may still list `denied_actions` — read them) |
| `empty_output` | exit 0 but no answer — never success |
| `permission_denied` | the CLI auto-denied a tool call and produced no answer |
| `unavailable` | CLI/workspace missing, model or account rejected, disk full — only when the run failed (exit ≠ 0 or no answer), because stderr also carries the worker's transcript of files it read |
| `failed` / `timeout` / `busy` / `error` | non-zero exit / > 600 s / worktree locked / orchestration error |

Sandboxes stay on: Codex `--sandbox read-only|workspace-write -c approval_policy="never"`;
Antigravity `--mode=plan|accept-edits --sandbox --output-format stream-json`. Permission
bypass flags are never used. Known limitation (2026-12-06): Antigravity headless runs deny
every shell command even with `--settings` allow-rules, so it cannot run tests unattended.

## 11. Local Ollama Runtime (dev machine notes)

| Item | Value (2026-12-06) |
|------|--------------------|
| Ollama | 0.40.19, `127.0.0.1:11434`, models in the user's `OLLAMA_MODELS` folder (machine-specific, not in the repo) |
| Installed models | `qwen3:4b` (chat), `qwen2.5-coder:3b` (coding, not used by LocalMind), `qwen3-embedding:0.6b` (embeddings, 1024-dim, M3) |
| GPU | NVIDIA RTX 3060 Laptop (6 GB, driver 546.33 / CUDA 12.3) + Intel UHD (ignored by Ollama) |
| Verified | runner loads `ggml-vulkan.dll`; 100% GPU offload, ctx 4096 (VRAM default); qwen3:4b ≈ 70 tok/s, qwen2.5-coder:3b ≈ 84 tok/s |
| Check | `scripts\check_ollama.ps1` (read-only): installed vs configured models, GPU %, backend DLL of the running runner |
| Known issue | CUDA backend crashes on model load: `0xc0000409 … CUDA error: device kernel image is invalid` |
| Workaround | Hide CUDA for the Ollama process only → Ollama uses **Vulkan** on the same GPU: `scripts\run_ollama_vulkan.ps1` |

`run_ollama_vulkan.ps1` sets everything for its own process only (`OLLAMA_HOST` loopback,
`CUDA_VISIBLE_DEVICES=-1`, optional `-ContextLength`), never overrides `OLLAMA_MODELS` (it reads
the persisted User/Machine value when the terminal predates it), refuses to start when 11434 is
already taken, and offers `-Backend Cuda|Auto` to re-test after updates.

**Known quality issue on Vulkan (2026-12-07).** With identical payloads (205 prompt tokens,
synthetic), qwen3:4b on the Vulkan backend often answered off-topic or garbled a code it had
just been given (`A123` → `A122`; 0/4 at default sampling, off-topic at `temperature: 0`),
while the **same request on CPU** (`options.num_gpu: 0`) was correct 4/4 and at `temperature: 0`
(≈ 4× slower). Short prompts (85 tokens) were correct on both. This points at the Vulkan
runtime on this machine, not at LocalMind's context assembly. Not changed without approval:
options are testing a newer Ollama / NVIDIA driver (CUDA), CPU-only for quality-sensitive use,
or another model.

LocalMind needs no change for either backend; the model names are configuration
(`LOCALMIND_CHAT_MODEL`, `LOCALMIND_EMBED_MODEL`) and LocalMind never pulls models. Remove the
workaround when a plain `ollama run qwen3:4b "hi"` succeeds (newer Ollama or NVIDIA driver).

