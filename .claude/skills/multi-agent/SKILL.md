---
name: multi-agent
description: Coordinate Claude Code, Codex and Antigravity for LocalMind engineering tasks through the localmind-agents MCP server.
disable-model-invocation: true
---

# Multi-Agent Engineering Workflow

User request: $ARGUMENTS

Follow the multi-agent engineering rules defined in CLAUDE.md.

## Workflow

1. Inspect the project and call workspace_status.
2. Identify the required agents.
3. Define task boundaries and API contracts.
4. Select run_codex, run_antigravity or run_parallel.
5. Use allow_edits=true only when the request authorizes implementation.
6. Inspect actual changes and test results.
7. Perform architecture and security review.
8. Return an engineering report in Vietnamese.

Never automatically commit, merge or push changes.

Use the minimum number of agents needed.