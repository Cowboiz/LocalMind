
# LocalMind - Multi-Agent Development Rules

## Project Overview
LocalMind is an internal AI assistant for coding,
local document processing and knowledge retrieval.

## Shared Context
Before starting a task, read the relevant files:
- docs/PROJECT_CONTEXT.md
- docs/ARCHITECTURE.md
- docs/REQUIREMENTS.md
- docs/API_CONTRACT.md
- docs/TASKS.md
- docs/HANDOFF.md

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
