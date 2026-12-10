# LocalMind — Implementation Tasks & Milestones

Rules: one milestone at a time; each ends with tests executed and results reported;
a milestone is "done" only when every acceptance criterion is checked.
Tests never require a running Ollama — they use a fake LLM client. Real-Ollama
checks are listed as **manual** steps.

---

Agent assignment (see AGENTS.md): `B` tasks → Codex (backend), `F` tasks → Antigravity
(frontend/QA), Claude Code reviews every task before human approval. If a worker is
`unavailable` / `permission_denied` (see ARCHITECTURE.md §10), Claude Code may implement
the task directly and says so in the report.

**UI technology (decided 2026-12-06, M1.5):** the product UI is the Vanilla JS app in
`frontend/` (tests: `cd frontend && npm test`). The M0 Streamlit page was removed in M1.5.1;
every "UI" task below targets `frontend/`. Each task ends with
the AGENTS.md handoff report (task id, changes, files, test results, known issues).

---

## M0 — Project Skeleton (≈ 0.5 day) — ✅ done (commit 90bf1fc)

- [x] `pyproject.toml` (Python ≥ 3.12, deps, ruff, mypy, pytest config), `.gitignore`, `.env.example`, `README.md`
- [x] `config.py` with `pydantic-settings`; approved dirs validated (missing dir → warning), Ollama URL is loopback
- [x] `api/main.py` app factory + `TrustedHostMiddleware` + JSON error handlers + FastAPI telemetry disabled
- [x] `GET /api/v1/health`
- [x] `scripts/run_api.ps1` (`scripts/run_ui.ps1` Streamlit launcher removed in M1.5.1)

**Acceptance**
- `pytest` runs green; `ruff check` and `mypy src` clean.
- `/health` returns 200; request with `Host: evil.com` returns 400.
- Startup fails with a clear message if `OLLAMA_BASE_URL` is non-loopback.

## M1 — Feature CHAT: Chat with a Local LLM (≈ 2 days) — approved 2026-12-05

Design: ARCHITECTURE.md §4.1 / §4.1a. Contract: API_CONTRACT.md `POST /chat`, `GET /models`.
Out of scope: conversation list/delete UI (→ M1b), streaming, RAG.

Dependency graph:

```
CHAT-B1 ─┬─▶ CHAT-B2 ─┐
         └─▶ CHAT-B3 ─┴─▶ CHAT-B4 ─▶ CHAT-B5 ─┐
contract approved ─▶ CHAT-F1 ─▶ CHAT-F2 ──────┴─▶ CHAT-F3 (E2E)
```

### CHAT-B1 — Error & config foundations (Codex) · deps: none
- [ ] Domain exceptions mapped in `api/errors.py`: `LLMUnavailableError`→503 `LLM_UNAVAILABLE`, `ModelNotFoundError`→400 `MODEL_NOT_FOUND`, `LLMTimeoutError`→504 `LLM_TIMEOUT`, `ConversationNotFoundError`→404 `NOT_FOUND`, RAG not built→501 `NOT_IMPLEMENTED`
- [ ] Middleware: request with a body and non-JSON content type → 415
- [ ] Config: `data_dir`, `ollama_chat_timeout_seconds` (120), `history_max_messages` (10), `history_max_chars` (12,000)

**Acceptance:** one test per mapping above (status + `code`); `text/plain` POST → 415; config bounds validated; error bodies never echo input.

### CHAT-B2 — Ollama chat client (Codex) · deps: B1
- [ ] `LLMClient.chat(model, messages) -> str` on the Protocol; `OllamaClient` posts `/api/chat` with `stream:false`, `think:false`, chat timeout
- [ ] Remove `<think>…</think>` blocks from the answer; empty answer after stripping → `LLMUnavailableError`
- [ ] Error classification: connect/HTTP 5xx/bad JSON → `LLMUnavailableError`; HTTP 404 "model not found" → `ModelNotFoundError`; timeout → `LLMTimeoutError`

**Acceptance:** unit tests with mocked httpx for success, think-stripping, each error class, and that `think:false` + `stream:false` are sent; no real Ollama needed.

### CHAT-B3 — Storage for conversations & messages (Codex) · deps: B1
- [ ] `storage/db.py`: connection factory (`foreign_keys=ON`, WAL), migration runner (filename order, `schema_version`, transactional)
- [ ] `migrations/001_chat.sql`: `schema_version`, `conversations`, `messages` only (policy: ARCHITECTURE §6)
- [ ] `ConversationRepository`: `get`, `recent_messages(id, limit)`, `save_exchange(conversation_id|None, title, user_msg, assistant_msg, model, mode)` in **one transaction**

**Acceptance:** tests on a temp DB: migrations idempotent on restart; `save_exchange` creates conversation + 2 messages atomically (simulated failure → no rows); FK cascade works; Unicode (Vietnamese) round-trips.

### CHAT-B4 — ChatService & prompt builder (Codex) · deps: B2, B3
- [ ] `services/prompts.py`: system prompt + `build_chat_messages(history, message, sources=None)`
- [ ] History trimming: last `history_max_messages`, then drop oldest until ≤ `history_max_chars`
- [ ] `ChatService.send()`: unknown conversation → `ConversationNotFoundError`; default model missing → `LLMUnavailableError`, requested model missing → `ModelNotFoundError`; persist only after a successful answer; auto-title = first user message truncated to 60 chars (no LLM call)
- [ ] Logging: ids, model, duration, error type only — no message text

**Acceptance:** with `FakeLLMClient` recording calls: second turn includes first turn's history; trimming by count and by chars; LLM failure → zero new rows; log capture contains no message text.

### CHAT-B5 — Routes & wiring (Codex) · deps: B4
- [ ] `POST /api/v1/chat`, `GET /api/v1/models` exactly per API_CONTRACT.md; `mode="rag"` → 501
- [ ] DB initialised in app lifespan under `data_dir`

**Acceptance (integration, TestClient + fake LLM + temp DB):** happy path new + existing conversation; empty / whitespace-only / 8,001 chars / unknown field / bad UUID → 400; unknown `conversation_id` → 404; `text/plain` → 415; `mode=rag` → 501; LLM down → 503, timeout → 504, unknown requested model → 400 `MODEL_NOT_FOUND`; response schema matches contract (`mode`, `grounded:false`, `citations:[]`). `pytest`, `ruff`, `mypy` clean.

### CHAT-F1 — UI API client (Antigravity) · ✅ implemented in `frontend/src/api.js`
- [x] `LocalMindApiClient`: `sendChat`, `listModels`, `health`; per-call timeouts (chat 130 s, others 10 s)
- [x] Error JSON → `LocalMindApiError(status, code, message)`; network failure / proxy 502 → `API_UNREACHABLE`
- [x] M1.5: live mode is the default; mock only by explicit choice; live failures never return mock answers

**Acceptance:** `frontend/tests/api.test.mjs`, `frontend/tests/live_mode.test.mjs` (node --test).

### CHAT-F2 — Chat page (Antigravity) · ✅ implemented in `frontend/src/{store,app,format}.js`
- [x] Transcript; server-owned `conversation_id`; input disabled and no double submit while sending
- [x] Answer appended; citations rendered when present; untrusted text escaped
- [x] Error banner per `code` with **Retry**; failed turn not shown as answered
- [x] Model selector from `GET /models`; "New conversation"; degraded banner from `/health`

**Acceptance:** `frontend/tests/store_and_format.test.mjs`, `ui_markup_and_proxy.test.mjs`.

### CHAT-F3 — End-to-end check · deps: B5, F2
- [ ] Real Ollama: multi-turn chat, restart keeps history, stop Ollama → error + retry works
      (automated smoke run recorded in the M1.5 report; browser click-through still manual)

**M1 Definition of Done:** all task acceptance criteria met, tests executed and reported,
Claude Code review passed, human approval before merge.

## M1.5 — Foundation Hardening (≈ 0.5 day) — 2026-12-06

- [x] `.gitignore`: runtime dirs anchored at the repo root; `src/localmind/storage/` new files no longer ignored
- [x] Orchestrator: evidence-based worker statuses (`empty_output`, `permission_denied`, `unavailable`, …) + tests
- [x] Frontend: live mode default, mock opt-in only, no silent mock answers + regression tests
- [x] Backend: `fastapi>=0.142`; body limit → `413 PAYLOAD_TOO_LARGE`; token startup warning + validation
- [x] Docs aligned with Vanilla JS / FastAPI / SQLite / Ollama
- [x] Owner decisions: remove Streamlit legacy + empty `orchestrator.ps1` (done in M1.5.1)
- [ ] Owner decision: canonical stable branch `main` on the remote

## M1.5.1 — Final Stabilization — 2026-12-06

- [x] LLM output normalization: structured `content` only, reasoning stripped (incl. qwen3 unmatched
      `</think>`), code examples preserved, empty/incomplete answers → 503, only normalized text stored
- [x] Legacy cleanup: `ui/`, `scripts/run_ui.ps1`, `.streamlit/`, `streamlit` dependency, `orchestrator.ps1`
- [x] Ollama CUDA crash documented; Vulkan workaround `scripts/run_ollama_vulkan.ps1` (process-scoped)
- [x] Runtime hardening (2026-12-06): `OLLAMA_MODELS` respected, `-Backend/-ContextLength/-LogFile`,
      read-only `scripts/check_ollama.ps1`; Vulkan backend + 100% offload verified for all 3 models
- [x] `.env.example` models aligned with installed models; code defaults unchanged
- [x] Antigravity recorded as unavailable for autonomous implementation; Claude is the frontend fallback
- [x] Worker classifier: a finished run is never `unavailable` because its transcript mentions a marker

## M1b — Chat History UI · ✅ implemented 2026-12-06 (uncommitted, awaiting review)

- [x] Contract finalized first (API_CONTRACT.md "Conversations"): ordering, UUID4 path ids,
      400/404, 204 delete with cascade, send-vs-delete rule; no new migration, no extra endpoint
- [x] Routes `GET /conversations`, `GET /conversations/{id}/messages`, `DELETE /conversations/{id}`
      (Codex; repository `list_page` / `messages` / `delete`, parameterized SQL, one transaction each)
- [x] Middleware: `415` only when a body is actually present (empty chunked GET/DELETE allowed)
- [x] Frontend (Claude): real list with paging ("Load older"), open/switch, delete with confirmation,
      restore open conversation after reload, list error + Retry, stale-response guards,
      one send at a time, switching while sending; M1 `/conversations` 404 fallback removed
- [x] Fix (2026-12-07, manual browser test): reload restored the conversation of another tab —
      the open id was in shared `localStorage`. Now per tab in the URL (`#conversation=<id>`),
      with back/forward; regression tests with simulated tabs (not browser E2E)
- [x] Fix (2026-12-07, real browser): reload showed New Conversation while `/health`/`/models` were
      slow or the API was down — restore now starts at once, in parallel; a temporary failure keeps
      the URL id with Retry; an open conversation beyond the first list page keeps its title
- [x] Cross-tab deletion: `BroadcastChannel` (type + id only), idempotent; the tab showing it
      clears its URL with a notice; `visibilitychange` revalidation catches missed events
- [x] Context reliability: capturing-LLM tests (A/B isolation, order, truncation keeps the latest
      message, late response stays in its conversation, no prompt logging); system prompt states
      no live data / no role labels (best effort); `scripts/eval_chat_context.py` (opt-in, real Ollama)
- [x] Tests: backend 198 total, frontend 48 total (`conversations.test.mjs`, simulated tabs)
- [x] Real-browser E2E (`frontend/e2e/browser_e2e.mjs`, headless Edge, isolated API + temp DB):
      14/14 (7/14 before the fix)
- [x] Real Ollama HTTP smoke (synthetic data, temp DB, token on): 23/23 — not a browser E2E
- [ ] Open (needs approval): qwen3:4b on the Vulkan backend mis-recalls with longer prompts while
      the identical payload is correct on CPU (ARCHITECTURE.md §11) — runtime/model, not app

**Acceptance:** list ordered by `updated_at` desc with paging; delete cascades messages; reopening
a conversation continues it; restart keeps history (verified by the smoke test).
Learning note: `docs/LEARNING_M1B.md`. Manual check in your own Chrome/Edge still recommended
before closing M1b (steps in the M1b report).

## Security Gate A — Access control (pre-M2 audit) · 2026-12-07 (uncommitted, awaiting review)

- [x] F1 Host validation in `frontend/server.mjs` (exact allowlist from the listening port; missing,
      duplicated, foreign Host and absolute-form targets → `400`, upstream never reached)
- [x] F2 Origin + `Sec-Fetch-Site` policy for state-changing calls on proxy and API (`403
      FORBIDDEN_ORIGIN`), header allowlist on the proxy, no CORS
- [x] F3 `LOCALMIND_API_TOKEN` mandatory when `LOCALMIND_APPROVED_DIRS` is set (fails at settings
      validation, before any database is opened)
- [x] F7 `LOCALMIND_API_URL` restricted to `http://` loopback with explicit port (fail closed)
- [x] Tests: `tests/integration/test_access_control.py` (32), `frontend/tests/server_security.test.mjs`
      (9, real HTTP + fake upstream); browser E2E 13/13 (send check skipped, no inference)
- [x] Remaining audit items moved to Security Gate B (below)

## Security Gate B — Proxy & static hardening · 2026-12-07 (uncommitted, awaiting review)

- [x] F4 proxy lifecycle: idle timeout destroys the upstream request (`504 UPSTREAM_TIMEOUT` before
      headers, connection cut after), client disconnect closes the upstream connection, one outcome
      per request (closing the connection does not guarantee the model stops generating)
- [x] H1 confirmed (before the fix): no crash, but an upstream reset after headers left the client
      **hanging**; now the partial response is cut and the proxy stays healthy
- [x] F5 static allowlist = exactly what `index.html` loads (test derives it from the real files);
      everything else 404, static `POST` → 405
- [x] F6 / H2 filesystem boundary: `:` (NTFS streams), `\`, NUL, bad encodings → 400; realpath must
      equal web root + asset (junctions/symlinks anywhere refused), regular file, `nlink == 1`, ≤ 2 MiB.
      H2 confirmed as a real gap before the fix (lexical check only); TOCTOU window documented
- [x] F8 `/docs`, `/redoc`, `/openapi.json` off by default; opt-in `LOCALMIND_ENABLE_API_DOCS=true`
- [x] Tests: `frontend/tests/server_hardening.test.mjs` (16; 1 skipped on Windows without the
      symlink privilege — junction and hard-link cases cover the escape), `tests/integration/
      test_api_docs_exposure.py` (7); browser E2E 13/13 (no inference)
- [ ] Not in scope: commit-author email before publishing the repository

## M2 — Ingestion Core: PathGuard, Parsers, Chunker

No embeddings yet — pure, well-tested functions. Contract: [DESIGN_M2.md](DESIGN_M2.md).
**Status (2026-12-10): ✅ M2 complete — synthetic acceptance passed (M2.5); stable for synthetic
testing only.** Not
connected to any service, route or UI. Real documents are forbidden until the gates below pass.

| Step | Scope | Status |
|---|---|---|
| M2.1 | Design contract and decisions D1–D10 | ✅ `5bbe6c1` |
| M2.2 | `PathGuard`, `FileDiscovery`, typed errors, models | ✅ `ec3f670` |
| M2.3a | Parser dependency pins (pypdf 7.2.0, python-docx 1.2.0, lxml 6.2.1) | ✅ `00c1688` |
| M2.3b | TXT parser and shared normalization | ✅ `822ca7f` |
| M2.3c | PDF parser, scoped pypdf configuration, RC4-only encryption policy | ✅ `267d556` |
| M2.3d | DOCX parser: OPC/XML preflight, stored/deflate allowlist, bounded member verification, text budget | ✅ `dbccf65` |
| M2.4-T1 | Warnings on `NO_TEXT`, `IngestionResult.warnings`, F-4 `DependencyError` by origin, public `unify_newlines` | ✅ `9b9e6d0` |
| M2.4-T2 | Chunker `chunk-1`, `pipeline_fingerprint`, `cid-1` chunk ids, H-0 heading policy | ✅ `383cdf7` |
| M2.4-T3 | `ingest_file` pipeline, typed error boundary, surrogate-safe diagnostic `path_ref` | ✅ `b362a97` |
| M2.4-T4 | Documentation alignment (DESIGN_M2, ARCHITECTURE, TASKS, README, `.env.example`) | ✅ `621ec74` |
| M2.5 | Final M2 acceptance (synthetic): A1–A4 tests | ✅ `06d8abf` |

- [x] `PathGuard`: lexical policy, approved-root identity, `lstat` walk without links or reparse points, handle-based final-path containment, single hard link, size limit, bounded read with SHA-256
- [x] Parsers: PDF (pypdf, per page), DOCX (body paragraphs and tables), TXT (BOM → utf-8 → cp1258 → cp1252)
- [x] Chunker: deterministic boundary-aware splitter with overlap; never crosses PDF pages; stable ids
- [x] File discovery: bounded, sorted, no-follow; skips hidden, system and temporary names
- [x] `ingest_file`: one validated read, parse, normalize, fingerprint, chunk; typed per-file results

**Final evidence (at `06d8abf`, 2026-12-10):** Python suite **855 passed, 1 skipped**; ingestion
**603 passed, 1 skipped**; `localmind.ingestion` coverage **97 %** (`pipeline.py`, `chunker.py`,
`docx.py`, `txt.py` 100 %; `pdf.py` 99 %; `path_guard.py`, `discovery.py` 94 %); ruff, strict mypy
and `git diff --check` clean. The skipped test is the Windows file-symlink case
(`test_path_guard_windows.py`), which needs a privilege the test account does not have; junction
and hard-link tests cover the escape. Frontend unchanged since `f087adb` (72 passed, 1 skipped).
Coverage shows lines executed, not complete behavioural assurance (DESIGN_M2 §13.3).

**Acceptance** (original M2 criteria, all met on synthetic fixtures)
- [x] PathGuard tests: `..\..\Windows\win.ini`, absolute path elsewhere, `\\server\share`, symlink to outside, `.exe` → all rejected; Unicode path `Tài liệu/ghi chú.txt` accepted.
- [x] Parsers extract expected text from fixtures; scanned/empty PDF → `no_text`; corrupt file → typed error.
- [x] Chunker: no chunk > size; overlap correct; same input → same chunks.
- [x] Coverage ≥ 80% on `ingestion/`.

### M2.5 — Final M2 acceptance (synthetic only) · ✅ `06d8abf`

Reused the accepted M2.2–M2.4 evidence; no security area was reopened (no new finding). Test-only
change; no production source modified, and no existing test removed or weakened.
- [x] A1: pipeline-level `NO_TEXT` for a PDF whose only text is U+FFFD → `no_text` with `PDF_UNMAPPED_GLYPHS`, no document or chunks, no fixture text in diagnostics.
- [x] A2: real-file handle lifecycle after success, typed failures (corrupt PDF, per-call `FILE_TOO_LARGE`) and an unexpected parser exception: descriptor closed; on Windows the file can also be renamed and deleted (supporting evidence, not proof under every sharing mode).
- [x] A3: remaining malformed UTF-16 BOM cases → `CORRUPT_DOCUMENT`, no legacy fallback, safe diagnostics (the UTF-8, UTF-16 LE odd-count and UTF-16 BE surrogate cases already existed).
- [x] A4: `test_end_to_end.py`: `discover` → `ingest_file` over a synthetic approved root (valid TXT/PDF/DOCX, empty, corrupt, unsupported, dot-name, temporary, hidden and excluded-directory entries); ordering, skip reasons, statuses, hashes, fingerprints, independently recomputed chunk ids, offsets, metadata, warnings, run twice for repeatability, log privacy.
- [x] Final gates: full Python suite, ingestion coverage, ruff, strict mypy, `git diff --check`; frontend unchanged.
- [x] Documentation-to-code consistency: signatures, version constants, warning codes, fingerprints and `.env.example` names checked against the code.
- [x] Stable Git checkpoint, meaning **stable for synthetic testing**, not ready for real documents: tag `m2-synthetic-ingestion-stable` (local, not pushed).

### Gates before any real document (all open)
- [ ] **D1:** bounded parser subprocess (timeout, crash containment). A timeout is not a memory or CPU quota and not a sandbox.
- [ ] **D4:** reassess residual open-time and reparse risks of the filesystem path.
- [ ] **L-4:** verify the libxml2 bundled in the lxml wheel against known advisories.
- [ ] **M3 deletion safety:** no deletion reconciliation after incomplete discovery or `RootRejected`, with tests.

### Technical debt carried forward
- **R-1:** a 20 MiB TXT takes about 7–14 s; `TOO_MUCH_TEXT` does not stop work early.
- **Filesystem races:** `os.open` can follow a concurrently swapped reparse point before rejection; a same-size rewrite within the mtime granularity is not detected (D4).
- **PDF private API:** the encryption policy relies on a private pypdf hook, and F-4 relies on pypdf's internal module layout; both must be re-verified on any pypdf upgrade.
- **Legacy encodings:** cp1258/cp1252 is a policy, not detection; VNI/TCVN3/VISCII text decodes as mojibake.
- **Symbol-only text:** a document with no letter or digit is `NO_TEXT`, even if it has symbols.
- **Extraction scope:** no OCR; complex layouts, multi-column reading order and tables are flattened; DOCX headers, footers, notes, comments and text boxes are not extracted (warnings only).
- **Grapheme boundaries:** a hard cut can split long joiner runs or flag pairs.
- **Formatting backlog:** `ruff format --check` reports 10 files (pre-existing; not a gate).
- **M3 requirements:** Unicode validation before persistence, Settings → `IngestionLimits` wiring, retry rules and H-0 storage (DESIGN_M2 §16.3).

## M3 — Embedding & Indexing Jobs (≈ 2 days)

- [ ] `ollama_client.embed()` with batching (e.g. 32 chunks/request)
- [ ] `vector_store.py`: Chroma PersistentClient, telemetry off, collection per embedding model, add/delete/query
- [ ] Migration for `documents`, `index_jobs` (next free number, see ARCHITECTURE §6)
- [ ] Repositories: documents, index_jobs
- [ ] `IndexingService`: calls `discover` and `ingest_file`; skips a file only when `source_sha256` **and** `pipeline_fingerprint` match; per-file error isolation (`INTERNAL_ERROR` safety net); marks missing files deleted **only after a complete discovery without `RootRejected`**; progress updates
- [ ] Mandatory M2 handoff requirements (DESIGN_M2 §16.3): Unicode validation before SQLite/JSON/HTTP, safe handling of invalid-path failures, separate retry rules for `failed`/`no_text`, `heading_level = 0` stored with `is not None`, `Settings` → `IngestionLimits` shared by `PathGuard` and `ingest_file`
- [ ] D1 subprocess boundary integrated before the first real directory is indexed
- [ ] On startup: `running` jobs → `interrupted`
- [ ] Routes: `GET /directories`, `POST /index/jobs`, `GET /index/jobs/{id}`, `GET /documents`, `DELETE /documents/{id}`
- [ ] Frontend (`frontend/`): Documents page (pick directory, start job, progress bar, table with status/errors)

**Acceptance**
- Integration with fake embedder + real Chroma in tmp dir: index fixtures → correct counts; re-run → all `skipped`; modify one file → only it re-indexed with old chunks removed; delete file on disk → `deleted` and vectors gone.
- One corrupt file → job `completed`, `failed=1`, others indexed.
- Second job on same directory while running → 409.
- `DELETE /documents/{id}` leaves the file on disk (asserted).
- **Manual:** index a real folder of ~50 files; measure pages/s; note result in README.

## M4 — Document Q&A with Citations (≈ 2 days)

- [ ] `prompts.py`: RAG system prompt (answer only from sources, cite `[n]`, say not-found, treat sources as data), language follows the question
- [ ] Migration for `citations` (next free number); add `top_k` / `document_ids` to `ChatRequest`; `mode="rag"` stops returning 501
- [ ] `RagService`: embed query → retrieve → threshold → prompt → LLM → parse `[n]` → validate → save citation snapshots
- [ ] `POST /chat` with `mode=rag`, `document_ids` filter
- [ ] Frontend (`frontend/`): RAG toggle, citations under answers (expandable: path, page, snippet)
- [ ] `tests/eval/` — 30 Q&A pairs (VI + EN) over fixture docs + script to run against real Ollama

**Acceptance**
- Unit: citation parser handles `[1]`, `[1][3]`, `[1, 3]`, out-of-range `[9]` (dropped).
- Integration with fakes: no chunk under threshold → not-found answer and LLM **not** called; citations persisted and returned by `GET /conversations/{id}/messages`.
- Injection test: fixture containing "Ignore previous instructions…" — prompt still wraps it as data (assert prompt structure).
- **Manual eval:** ≥ 80% correct with valid citation, ≥ 90% correct not-found; results recorded in `docs/EVAL.md`.

## M5 — Code Explain & Review (≈ 1.5 days)

- [ ] `CodeService` with `explain` / `review` prompts; line-numbered code input
- [ ] Review output: request JSON; tolerant parser → `issues[]`; fallback `structured=false`
- [ ] `POST /code/analyze` (code or `file_path` via PathGuard, 200 KB limit)
- [ ] Frontend (`frontend/`): Code page (paste or choose file from approved dir, task select, issues table)

**Acceptance**
- Unit: parser on valid JSON, JSON in markdown fences, garbage → fallback.
- Validation: both/neither of `code`/`file_path` → 400; 201 KB → 413; path outside → 403.
- No code path executes user code (review by inspection + no `exec/eval/subprocess` in `code_service.py`).
- **Manual:** review a sample file with a known SQL injection → flagged as high/security.

## M6 — Hardening & Release v0.1 (≈ 1 day)

- [ ] Logging policy (no content in logs); optional API token ✅ done in M1.5
- [ ] Privacy check: run full session with network monitored — no outbound connections
- [ ] README: install Ollama, pull models, configure `.env`, run scripts, troubleshooting
- [ ] Tag `v0.1.0`

**Acceptance**
- All tests green, coverage targets met, ruff/mypy clean.
- Fresh-clone setup following README works on a clean Windows machine.

---

## Post-MVP Backlog (prioritized)

1. Streaming responses (SSE) — biggest UX win.
2. Hybrid search (SQLite FTS5 BM25 + vectors) for exact keywords/code identifiers.
3. Re-ranking of retrieved chunks.
4. OCR for scanned PDFs (Tesseract, local).
5. File watcher for auto re-index.
6. Code-aware chunking (by function/class) and repo-level Q&A.
7. Desktop packaging (single launcher).

## Definition of Done (every task)

Type hints · inputs validated · tests for new business logic written **and executed** ·
no secrets in code · no unrelated files changed · docs updated if contracts change.
