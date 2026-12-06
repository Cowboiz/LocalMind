# LocalMind Frontend (`frontend/`)

Zero-dependency, local-first web chat and Document Q&A (RAG) interface for LocalMind.

## Run Locally

```powershell
node frontend/server.mjs
```

Open `http://127.0.0.1:4173`.

- Binds strictly to `127.0.0.1` for local privacy (`docs/ARCHITECTURE.md` §7).
- Proxies `/api/v1/*` requests to the FastAPI backend (`http://127.0.0.1:8000` by default, configurable via `LOCALMIND_API_URL`) so no permissive CORS headers are needed on the backend.
- **Live API** is the default. If the backend is down, the UI shows an actionable error with Retry and never invents an answer.
- **Mock Responses** (`src/mockBackend.js`) are used only when explicitly selected under *Backend Source*, for UI previews. Answers are simulated and labelled as such.
- If the backend does not expose `/conversations` yet (M1b), history is shown as empty — no fake data.

## Run Tests

```powershell
cd frontend
npm test   # runs every tests/*.test.mjs with node --test
```
