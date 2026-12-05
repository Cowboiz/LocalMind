# LocalMind Frontend (`frontend/`)

Zero-dependency, local-first web chat and Document Q&A (RAG) interface for LocalMind.

## Run Locally

```powershell
node frontend/server.mjs
```

Open `http://127.0.0.1:4173`.

- Binds strictly to `127.0.0.1` for local privacy (`docs/ARCHITECTURE.md` §7).
- Proxies `/api/v1/*` requests to the FastAPI backend (`http://127.0.0.1:8000` by default, configurable via `LOCALMIND_API_URL`) so no permissive CORS headers are needed on the backend.
- Automatically falls back to deterministic mock responses (`src/mockBackend.js`) when backend Milestone M1 routes (`/models`, `/conversations`, `/chat`) are unavailable.

## Run Tests

```powershell
node --test frontend/tests/api.test.mjs frontend/tests/store_and_format.test.mjs
```
