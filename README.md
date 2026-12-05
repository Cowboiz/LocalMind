# LocalMind

Local-first AI assistant for document Q&A and coding support on Windows.
Everything runs on your machine: FastAPI backend, Streamlit UI, Ollama models.

See `docs/` for the [PRD](docs/PRD.md), [architecture](docs/ARCHITECTURE.md),
[API contract](docs/API_CONTRACT.md) and [milestones](docs/TASKS.md).

## Status

Milestone **M0 — project skeleton**: configuration, `/api/v1/health`, minimal UI.

## Requirements

- Windows 10/11, Python 3.12+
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
.\scripts\run_api.ps1   # http://127.0.0.1:8000/api/v1/health
.\scripts\run_ui.ps1    # http://127.0.0.1:8501
```

## Development

```powershell
pytest
ruff check .
mypy src
```

## Privacy

- The API and UI bind to `127.0.0.1` only.
- A non-loopback `OLLAMA_BASE_URL` is refused at startup unless explicitly allowed.
- Streamlit usage statistics are disabled in `.streamlit/config.toml`.
