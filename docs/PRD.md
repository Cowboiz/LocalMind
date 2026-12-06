# LocalMind — Product Requirements Document (MVP)

Status: Draft v0.1 · Owner: project maintainer · Last updated: 2026-12-05

## 1. Problem & Vision

Developers and knowledge workers want an AI assistant that can read their private
documents and code **without sending anything to the cloud**. LocalMind is a
local-first assistant running on a single Windows machine: a local LLM via Ollama,
a local vector index (ChromaDB) and local storage (SQLite).

**MVP goal:** one user on one machine can chat with a local model, ask questions
about documents in approved folders and get answers with verifiable citations,
review/explain code, and find past conversations.

## 2. Target User

- **Primary persona — "Solo developer / power user"**: runs Windows 10/11, has
  16 GB+ RAM, is comfortable installing Python and Ollama, cares about privacy.
- Single user, single machine. No accounts, no multi-tenancy.

## 3. User Stories

| ID | As a user, I want to… | So that… | Priority |
|----|------------------------|----------|----------|
| US-01 | chat with a local LLM | I get help without internet/cloud | Must |
| US-02 | choose which installed Ollama model to use | I can trade speed for quality | Should |
| US-03 | index PDF, DOCX, TXT files from a folder I approved | the assistant can use my documents | Must |
| US-04 | see indexing progress and per-file errors | I know what was (not) indexed | Must |
| US-05 | re-index a folder and have only changed files reprocessed | re-indexing is fast | Should |
| US-06 | ask questions about my documents | I don't have to read everything | Must |
| US-07 | see citations (file, page, snippet) for each answer | I can verify the answer | Must |
| US-08 | be told clearly when the documents don't contain the answer | I don't trust hallucinations | Must |
| US-09 | have conversations saved and listed | I can continue later | Must |
| US-10 | delete a conversation | I control my data | Must |
| US-11 | paste code and get an explanation | I understand unfamiliar code | Must |
| US-12 | ask for a code review (bugs, security, readability) | I improve code quality | Must |
| US-13 | pick a source file from an approved folder for review | I don't have to copy-paste | Could |
| US-14 | remove a document from the index | stale content stops appearing | Should |

## 4. Functional Requirements

### 4.1 Chat (FR-CHAT)
- FR-CHAT-1: Send a message and receive an answer from the configured Ollama model.
- FR-CHAT-2: Multi-turn context: include the last *N* messages (default 10) of the conversation.
- FR-CHAT-3: List available local models (`ollama list`) and allow selecting one per request.
- FR-CHAT-4: Show a clear error when Ollama is not running or the model is missing.

### 4.2 Document Indexing (FR-IDX)
- FR-IDX-1: Approved directories are defined **only in local config** (`.env`), never via API/UI.
- FR-IDX-2: Supported types: `.pdf`, `.docx`, `.txt` (extension allowlist). Others are skipped.
- FR-IDX-3: Extract text; keep page numbers for PDFs.
- FR-IDX-4: Split text into overlapping chunks (default 1,000 chars, 150 overlap).
- FR-IDX-5: Embed chunks with a local Ollama embedding model; store in ChromaDB.
- FR-IDX-6: Track each document (path, hash, status, chunk count, error) in SQLite.
- FR-IDX-7: Skip unchanged files (same SHA-256); replace chunks of changed files; mark deleted files.
- FR-IDX-8: Indexing runs as a background job with pollable progress.
- FR-IDX-9: Scanned PDFs with no extractable text are marked `no_text` (no OCR in MVP).

### 4.3 Document Q&A (FR-RAG)
- FR-RAG-1: Retrieve top-*k* (default 5) chunks by vector similarity, filtered by a relevance threshold.
- FR-RAG-2: Build a prompt with numbered sources `[1]..[k]`; the model must cite them.
- FR-RAG-3: Return citations: document path, page (if any), chunk id, score, snippet.
- FR-RAG-4: Citations referenced by the answer are validated against retrieved sources; invalid ones are dropped.
- FR-RAG-5: If no chunk passes the threshold, answer "not found in indexed documents" without calling the LLM for free-form generation.
- FR-RAG-6: Optional filter to restrict retrieval to selected documents.

### 4.4 Chat History (FR-HIST)
- FR-HIST-1: Persist conversations, messages and citation snapshots in SQLite.
- FR-HIST-2: List conversations (newest first), open one, delete one.
- FR-HIST-3: Auto-title a conversation from the first user message (truncated, no LLM call).

### 4.5 Code Assistance (FR-CODE)
- FR-CODE-1: `explain` and `review` tasks on pasted code (max 200 KB) or a file inside an approved directory.
- FR-CODE-2: Review output is structured: summary, issues (severity, line, description, suggestion).
- FR-CODE-3: LocalMind never executes user code.

## 5. Non-Functional Requirements

| Category | Requirement |
|----------|-------------|
| Privacy | No network traffic leaves the machine at runtime. Telemetry of ChromaDB and FastAPI disabled; the web UI loads no third-party scripts. |
| Platform | Windows 10/11, Python 3.12. Paths with spaces and Unicode (e.g. Vietnamese) filenames work. |
| Performance | Retrieval (embed query + vector search) p95 < 1 s for 20k chunks. Indexing ≥ 1 page/s on a 16 GB CPU-only reference machine with default embedding model. |
| Reliability | One failing file never aborts a job; errors are recorded per file. Restart-safe: SQLite + Chroma persist on disk. |
| Usability | Ollama-down / model-missing errors shown with actionable text. |
| Maintainability | Modular monolith, type hints, ≥ 80% line coverage on `services/` and `ingestion/`. |
| Security | See ARCHITECTURE.md §7. API bound to `127.0.0.1` only. |
| Multilingual | Vietnamese and English documents & questions supported (multilingual embedding model). |

## 6. Out of Scope (MVP)

OCR, images/tables understanding, file-system watching, multi-user/auth, cloud LLM
providers, agents/tool execution, hybrid (BM25) search & re-ranking, streaming
responses (planned post-MVP), installer/packaging, mobile.

## 7. Success Metrics

- On a 30-question evaluation set over sample docs: ≥ 80% answers judged correct
  with at least one valid citation; ≥ 90% correct "not found" on unanswerable questions.
- Zero outbound network connections observed during a full session (checked with
  `netstat` / firewall log).

## 8. Key Assumptions & Risks

| Risk | Mitigation |
|------|-----------|
| Small local models produce weak answers / ignore citation format | Strict prompt, citation validation, recommend 7–8B instruct models |
| Prompt injection inside documents | Treat chunks as untrusted data; no tools/actions driven by model output |
| Embedding model change invalidates index | Collection name includes embedding model; switching requires re-index |
| Large folders slow to index on CPU | Incremental hashing, background job, progress reporting |
