# LocalMind

Local-first AI assistant for document Q&A and coding support on Windows.
Everything runs on your machine: FastAPI backend, a Vanilla JS web UI (`frontend/`) and Ollama models.

See `docs/` for the [PRD](docs/PRD.md), [architecture](docs/ARCHITECTURE.md),
[API contract](docs/API_CONTRACT.md) and [milestones](docs/TASKS.md).

## Status

**M1 Chat** + **M1.5 hardening**: chat with a local Ollama model, conversations stored in SQLite,
web UI with explicit Live/Mock modes. **M1b**: conversation history — list, reopen, delete
(with confirmation), restored after a page reload.

**M2 Ingestion core (backend library, synthetic testing only):** secure file access, PDF/DOCX/TXT
text extraction and deterministic chunking are implemented and passed synthetic acceptance
(855 Python tests passed, 1 skipped; ingestion coverage 97 %), but are **not yet connected**
to the API or UI. There is no document indexing, embedding, search or document Q&A yet (M3–M4).
Do not point it at real personal documents: production gates are still open (see below).
Next: the real-document readiness gates (D1 bounded parser subprocess first), then M3
(embeddings and indexing jobs).

## Document ingestion (M2, developer preview)

What exists in `src/localmind/ingestion/` ([design](docs/DESIGN_M2.md)):
- **Formats:** `.pdf` (text layer via pypdf), `.docx` (body paragraphs and tables via
  python-docx), `.txt` (UTF-8 with or without BOM, UTF-16 with BOM, cp1258/cp1252 fallback).
- **Safe file access:** only files under approved directories; paths with traversal, UNC/device
  forms, alternate data streams, reserved, hidden, system or temporary names, links, junctions
  and hard links are refused; each file is read once through a validated handle and hashed.
- **Processing:** Unicode normalization (NFC), per-page PDF text, DOCX headings (including
  `Title`), deterministic ~1,000-character chunks with 150 overlap that never cross PDF pages, and
  stable chunk ids that change when content, path or pipeline versions change.
- **Errors:** every per-file problem becomes a typed code (for example `ENCRYPTED`,
  `CORRUPT_DOCUMENT`, `NO_TEXT`, `FILE_TOO_LARGE`) with a fixed message; no document text, file
  names or paths are logged.

Current limitations:
- No OCR: scanned or image-only PDFs give `NO_TEXT`. Multi-column layouts and tables are
  flattened. PDFs with AES or other non-RC4 encryption, or with a user password, are rejected.
- DOCX headers, footers, notes, comments and text boxes are not extracted (a warning is recorded).
  Legacy `.doc` files are rejected.
- Old Vietnamese 8-bit encodings (VNI, TCVN3, VISCII) are not detected and can produce garbled text.
- Large TXT files (near 20 MiB) are slow, about 7–14 s.
- Parsing runs in-process, without a timeout or memory cap. A bounded subprocess (D1), a
  filesystem race review (D4), a libxml2 check (L-4) and safe deletion handling in M3 are required
  before any real document is processed. These protections are not complete defences against
  malicious documents.

Parser dependencies are pinned in `pyproject.toml` and installed by `pip install -e ".[dev]"`:
`pypdf==7.2.0`, `python-docx==1.2.0`, `lxml==6.2.1`. `cryptography` is not required.

## Requirements

- Windows 10/11, Python 3.12+ (developed and tested on 3.13.3), Node.js 20+ (frontend dev
  server and tests; no npm packages)
- [Ollama](https://ollama.com) running locally

## Setup (PowerShell)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
Copy-Item .env.example .env   # chat works as is; approved dirs need an API token (below)
ollama pull qwen2.5:7b-instruct
ollama pull bge-m3
```

## Run

```powershell
.\scripts\run_api.ps1          # http://127.0.0.1:8000/api/v1/health
node frontend\server.mjs         # http://127.0.0.1:4173  (proxies /api/v1 to the API)
```

### Ollama crashes with a CUDA error?

If `ollama run qwen3:4b "hi"` fails with `CUDA error: device kernel image is invalid`
(seen with Ollama 0.40.19 on an RTX 3060 Laptop), quit the Ollama tray app and start it with
CUDA hidden for that process only — Ollama then uses Vulkan on the same GPU:

```powershell
.\scripts\run_ollama_vulkan.ps1                    # foreground, Ctrl+C stops it
.\scripts\run_ollama_vulkan.ps1 -LogFile "$env:LOCALAPPDATA\Ollama\localmind-serve.log"  # background
.\scripts\check_ollama.ps1                         # read-only: models, GPU %, actual backend DLL
# equivalent one-off, current PowerShell session only:
$env:CUDA_VISIBLE_DEVICES = "-1"; ollama serve
```

Nothing system-wide is changed. An existing `OLLAMA_MODELS` (e.g. models on another drive) is
respected, also from a terminal opened before it was set. `-Backend Cuda` re-tests CUDA after an
Ollama or driver update. Use models you already have (`ollama list`) and set them in
`.env`; LocalMind never downloads models.

## Development

```powershell
pytest                 # backend + tools tests (ingestion tests use synthetic files only)
ruff check .
mypy src
cd frontend; npm test  # frontend tests (node --test)
```

## Privacy

- The API and the frontend server bind to `127.0.0.1` only.
- The UI defaults to **Live API**; *Mock Responses* is an explicit opt-in for UI previews and is
  never used as a silent fallback.
- A non-loopback `OLLAMA_BASE_URL` is refused at startup unless explicitly allowed.
- Request bodies are capped (`LOCALMIND_MAX_REQUEST_BYTES`, default 256 KiB → HTTP 413).
- Set `LOCALMIND_API_TOKEN` to require `X-LocalMind-Token` (otherwise any local process can call the API).
  It is **mandatory** once `LOCALMIND_APPROVED_DIRS` is set: the API refuses to start without it.
- The frontend server answers only to `Host: 127.0.0.1:<port>` / `localhost:<port>` (DNS-rebinding
  protection), rejects state-changing API calls from any other page origin (`403`), and proxies
  only to a loopback `LOCALMIND_API_URL`. Open the UI as `http://127.0.0.1:4173` or
  `http://localhost:4173`. It serves only the UI's own files (an explicit allowlist) and abandons
  API calls that hang (`504`).
- FastAPI's `/docs`, `/redoc` and `/openapi.json` are off; for development set
  `LOCALMIND_ENABLE_API_DOCS=true` (Swagger UI then loads scripts from a public CDN).

### API token setup

```powershell
# 1. Generate a token (prints it once; nothing is stored by this command)
.\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(32))"
# 2. Put it in .env (git-ignored):  LOCALMIND_API_TOKEN=<the value>
# 3. Restart the API: .\scripts\run_api.ps1
# 4. In the UI: Connection Settings -> API token -> paste the same value
#    (kept in this tab's sessionStorage only; the proxy forwards it, never adds one itself)
# CLI check:
curl.exe -H "X-LocalMind-Token: <the value>" http://127.0.0.1:8000/api/v1/conversations
```

