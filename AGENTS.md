
# LocalMind - Multi-Agent Development Rules

## Project Overview
LocalMind is an internal AI assistant for coding,
local document processing and knowledge retrieval.

## Shared Context
Before starting a task, read the relevant files:
- docs/PRD.md — product context and requirements
- docs/ARCHITECTURE.md — architecture, security design, repository layout
- docs/API_CONTRACT.md — REST API contract (source of truth for frontend and backend)
- docs/TASKS.md — milestones, task ids and acceptance criteria

Handoff reports go in your final answer (see "Handoff" below); there is no separate handoff file.

## Stack
- Backend: Python 3.12+, FastAPI (>= 0.142), SQLite, Ollama on 127.0.0.1 — `src/localmind/`
- Frontend: Vanilla JS ES modules, no build step, no npm dependencies — `frontend/`
- Tests: backend `D:\LocalMind\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider`;
  frontend `cd frontend && npm test`

## Agent Responsibilities

### Claude Code
- System architecture and technical planning
- Requirement analysis
- Code review and security audit
- Architecture documentation

### Codex
- Backend development
- API and database implementation
- RAG pipeline
- Backend testing and debugging

### Antigravity
- Frontend development
- UI/UX implementation
- Browser testing
- End-to-end testing

## Development Rules
1. Work only on the assigned task.
2. Do not modify files outside the approved scope.
3. Do not change API contracts without approval.
4. Reuse existing components and functions.
5. Do not install dependencies without justification.
6. Do not overwrite another agent's changes.
7. Run relevant tests before reporting completion.
8. Report actual test results, not assumed results.
9. Request approval before destructive commands.
10. Never expose secrets or private documents.

## Handoff
After completing a task, report:
- Task ID
- Summary of changes
- Modified files
- Test results
- Known issues
- Recommended next steps

## Definition of Done
- Acceptance criteria satisfied
- Relevant tests passed
- No unrelated changes
- Documentation updated when necessary
- Human approval before merge
