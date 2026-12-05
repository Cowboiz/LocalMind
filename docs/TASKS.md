# LocalMind — Implementation Tasks & Milestones

Rules: one milestone at a time; each ends with tests executed and results reported;
a milestone is "done" only when every acceptance criterion is checked.
Tests never require a running Ollama — they use a fake LLM client. Real-Ollama
checks are listed as **manual** steps.

---

## M0 — Project Skeleton (≈ 0.5 day)

- [ ] `pyproject.toml` (Python 3.12, deps, ruff, mypy, pytest config), `.gitignore`, `.env.example`, `README.md`
- [ ] `config.py` with `pydantic-settings`; validate approved dirs exist, Ollama URL is loopback
- [ ] `api/main.py` app factory + `TrustedHostMiddleware` + JSON error handlers
- [ ] `GET /api/v1/health` (Ollama status stubbed via client)
- [ ] `scripts/run_api.ps1`, `scripts/run_ui.ps1`

**Acceptance**
- `pytest` runs green; `ruff check` and `mypy src` clean.
- `/health` returns 200; request with `Host: evil.com` returns 400.
- Startup fails with a clear message if `OLLAMA_BASE_URL` is non-loopback.

## M1 — Chat with Local LLM + History (≈ 1.5 days)

- [ ] `llm/ollama_client.py`: `chat()`, `list_models()`, timeouts, maps errors → `LLM_UNAVAILABLE`
- [ ] `storage/db.py` + `001_init.sql` (all tables), migration runner, WAL + FKs
- [ ] Repositories: conversations, messages
- [ ] `ChatService` (history window N=10, auto-title)
- [ ] Routes: `POST /chat` (mode=chat), `GET /models`, conversations list/get/delete
- [ ] Streamlit: chat page, model picker, sidebar conversation list, delete with confirm

**Acceptance**
- Unit: history window, title truncation, repository CRUD on temp DB.
- Integration (TestClient + fake LLM): new conversation created; second message reuses it; delete cascades.
- Validation: empty message / 8,001 chars / unknown field → 400.
- Ollama stopped → 503 with actionable message (test via fake raising connection error).
- **Manual:** real chat with `qwen2.5:7b-instruct` works in UI; restart keeps history.

## M2 — Ingestion Core: PathGuard, Parsers, Chunker (≈ 1.5 days)

No embeddings yet — pure, well-tested functions.

- [ ] `PathGuard`: resolve, `is_relative_to`, reject UNC/device paths, symlink/junction escapes, extension allowlist, size limit
- [ ] Parsers: PDF (pypdf, per page), DOCX (paragraphs + tables text), TXT (utf-8 → utf-8-sig → cp1258 → cp1252 fallback)
- [ ] Chunker: recursive splitter with overlap; keeps page numbers; deterministic
- [ ] File discovery (recursive, sorted, skips hidden/temp files like `~$*.docx`)

**Acceptance**
- PathGuard tests: `..\..\Windows\win.ini`, absolute path elsewhere, `\\server\share`, symlink to outside, `.exe` → all rejected; Unicode path `D:\Tài liệu\ghi chú.txt` accepted.
- Parsers extract expected text from fixtures; scanned/empty PDF → `no_text`; corrupt file → typed error.
- Chunker: no chunk > size; overlap correct; same input → same chunks.
- Coverage ≥ 80% on `ingestion/`.

## M3 — Embedding & Indexing Jobs (≈ 2 days)

- [ ] `ollama_client.embed()` with batching (e.g. 32 chunks/request)
- [ ] `vector_store.py`: Chroma PersistentClient, telemetry off, collection per embedding model, add/delete/query
- [ ] Repositories: documents, index_jobs
- [ ] `IndexingService`: hash-based incremental indexing, per-file error isolation, mark missing files deleted, progress updates
- [ ] On startup: `running` jobs → `interrupted`
- [ ] Routes: `GET /directories`, `POST /index/jobs`, `GET /index/jobs/{id}`, `GET /documents`, `DELETE /documents/{id}`
- [ ] Streamlit: Documents page (pick directory, start job, progress bar, table with status/errors)

**Acceptance**
- Integration with fake embedder + real Chroma in tmp dir: index fixtures → correct counts; re-run → all `skipped`; modify one file → only it re-indexed with old chunks removed; delete file on disk → `deleted` and vectors gone.
- One corrupt file → job `completed`, `failed=1`, others indexed.
- Second job on same directory while running → 409.
- `DELETE /documents/{id}` leaves the file on disk (asserted).
- **Manual:** index a real folder of ~50 files; measure pages/s; note result in README.

## M4 — Document Q&A with Citations (≈ 2 days)

- [ ] `prompts.py`: RAG system prompt (answer only from sources, cite `[n]`, say not-found, treat sources as data), language follows the question
- [ ] `RagService`: embed query → retrieve → threshold → prompt → LLM → parse `[n]` → validate → save citation snapshots
- [ ] `POST /chat` with `mode=rag`, `document_ids` filter
- [ ] Streamlit: RAG toggle, citations under answers (expandable: path, page, snippet)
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
- [ ] Streamlit: Code page (paste or choose file from approved dir, task select, issues table)

**Acceptance**
- Unit: parser on valid JSON, JSON in markdown fences, garbage → fallback.
- Validation: both/neither of `code`/`file_path` → 400; 201 KB → 413; path outside → 403.
- No code path executes user code (review by inspection + no `exec/eval/subprocess` in `code_service.py`).
- **Manual:** review a sample file with a known SQL injection → flagged as high/security.

## M6 — Hardening & Release v0.1 (≈ 1 day)

- [ ] Logging policy (no content in logs), optional API token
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
