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
- History comes from `/conversations` (M1b). If it fails, the sidebar shows the error with Retry — never fake data.
- The open conversation is in the tab's URL (`#conversation=<id>`): each tab keeps its own, reload restores it,
  back/forward switch conversations. Nothing but the id is kept in the browser.
- Deleting a conversation tells the other tabs (`BroadcastChannel`, id only); a tab that shows it returns to a
  new chat with a notice. A tab coming back to the foreground re-checks its list and open conversation.

## Run Tests

```powershell
cd frontend
npm test   # runs every tests/*.test.mjs with node --test (store logic; browser tabs are simulated)
```

`server.mjs` serves only the files listed in `PUBLIC_ASSETS` (what `index.html` loads). When you add
a module or stylesheet, add it there; `tests/server_hardening.test.mjs` fails until the list matches.

Real-browser E2E (opt-in, not part of `npm test`): drives an installed Edge/Chrome headless over
the DevTools protocol, with its own API on port 8765 (temporary database with synthetic data),
its own frontend on 4180 and a temporary browser profile. Your running app and data are untouched.

```powershell
cd frontend
node e2e/browser_e2e.mjs   # needs Node >= 22, the repo .venv, Edge or Chrome; the send check needs Ollama
```
