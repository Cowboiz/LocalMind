"""MCP server that delegates LocalMind tasks to worker CLIs in separate Git worktrees.

Worker execution and result classification live in worker_runner.py (testable
without MCP). Started by Claude Code as:  .venv\\Scripts\\python.exe tools\\multi_agent_mcp.py
"""

import time
from concurrent.futures import ThreadPoolExecutor

from mcp.server import MCPServer

from worker_runner import AGENTS, execute_agent, find_cli, git_info

mcp = MCPServer("localmind-multi-agent")


@mcp.tool()
def workspace_status() -> dict:
    """Inspect worker CLI paths, branches and commits.
    This tool does not invoke AI models or edit files.
    """
    result = {}
    for agent, config in AGENTS.items():
        workspace = config["workspace"]
        try:
            result[agent] = {
                "cli": find_cli(agent),
                "workspace": str(workspace),
                "branch": git_info(workspace, "branch", "--show-current"),
                "commit": git_info(workspace, "rev-parse", "--short", "HEAD"),
                "git_status": git_info(workspace, "status", "--short"),
            }
        except Exception as error:
            result[agent] = {"error": str(error)}
    return result


@mcp.tool()
def run_codex(task: str, allow_edits: bool = False) -> dict:
    """Delegate a backend or API task to Codex.
    Defaults to read-only analysis.
    Enable edits only when authorized by the user.
    Status is one of: completed, empty_output, permission_denied, unavailable,
    failed, timeout, busy, error. Only 'completed' means an answer was produced.
    """
    return execute_agent("codex", task, allow_edits)


@mcp.tool()
def run_antigravity(task: str, allow_edits: bool = False) -> dict:
    """Delegate a frontend or UI/UX task to Antigravity.
    Defaults to planning mode.
    Enable edits only when authorized by the user.
    Status is one of: completed, empty_output, permission_denied, unavailable,
    failed, timeout, busy, error. Only 'completed' means an answer was produced.
    """
    return execute_agent("antigravity", task, allow_edits)


@mcp.tool()
def run_parallel(backend_task: str, frontend_task: str, allow_edits: bool = False) -> dict:
    """Run independent Codex and Antigravity tasks
    concurrently in separate Git worktrees.
    Do not use for tasks with unresolved dependencies.
    """
    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=2) as executor:
        backend = executor.submit(execute_agent, "codex", backend_task, allow_edits)
        frontend = executor.submit(execute_agent, "antigravity", frontend_task, allow_edits)
        results = {"codex": backend.result(), "antigravity": frontend.result()}
    return {
        "execution_mode": "parallel",
        "duration_seconds": round(time.monotonic() - started, 2),
        "results": results,
    }


if __name__ == "__main__":
    mcp.run(transport="stdio")
