# LocalMind

Local-first AI assistant for document Q&A and coding support on Windows.
Everything runs on your machine: FastAPI backend, a Vanilla JS web UI (`frontend/`) and Ollama models.

See `docs/` for the [PRD](docs/PRD.md), [architecture](docs/ARCHITECTURE.md),
[API contract](docs/API_CONTRACT.md) and [milestones](docs/TASKS.md).

## Status

**M1 Chat** + **M1.5 hardening**: chat with a local Ollama model, conversations stored in SQLite,
web UI with explicit Live/Mock modes. **M1b**: conversation history — list, reopen, delete
(with confirmation), restored after a page reload. Next: M2 (document ingestion).

## Requirements

- Windows 10/11, Python 3.12+, Node.js 20+ (frontend dev server and tests; no npm packages)
- [Ollama](https://ollama.com) running locally

## Setup (PowerShell)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
Copy-Item .env.example .env   # then edit LOCALMIND_APPROVED_DIRS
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
pytest                 # backend + tools tests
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

