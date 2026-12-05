
import os
import shutil
import subprocess
import time
import threading

from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from mcp.server import MCPServer


# ==========================================
# 1. MCP SERVER
# ==========================================

mcp = MCPServer("localmind-multi-agent")


# ==========================================
# 2. AGENT CONFIGURATION
# ==========================================

AGENTS = {
    "codex": {
        "workspace": Path(r"D:\LocalMind-Codex"),
        "branch": "agent/codex-backend",
        "role": "Senior Backend Engineer",
        "scope": "Backend, API, database, RAG and backend tests",
    },
    "antigravity": {
        "workspace": Path(r"D:\LocalMind-Antigravity"),
        "branch": "agent/antigravity-frontend",
        "role": "Senior Frontend Engineer",
        "scope": "Frontend, UI/UX, components and frontend tests",
    },
}

TIMEOUT = 600

LOCKS = {
    name: threading.Lock()
    for name in AGENTS
}


# ==========================================
# 3. CLI DISCOVERY
# ==========================================

def find_cli(agent: str):
    if agent == "codex":
        return (
            shutil.which("codex.exe")
            or shutil.which("codex.cmd")
        )

    if agent == "antigravity":
        executable = shutil.which("agy.exe")

        if executable:
            return executable

        fallback = (
            Path(os.environ["LOCALAPPDATA"])
            / "agy" / "bin" / "agy.exe"
        )

        if fallback.is_file():
            return str(fallback)

    return None


# ==========================================
# 4. GIT UTILITIES
# ==========================================

def git_info(workspace: Path, *args):
    result = subprocess.run(
        ["git", *args],
        cwd=str(workspace),
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
        check=True,
    )

    return result.stdout.strip()


# ==========================================
# 5. PROMPT BUILDER
# ==========================================

def build_prompt(agent: str, task: str, allow_edits: bool):
    config = AGENTS[agent]

    permission = (
        "Implement the assigned task."
        if allow_edits
        else "Analyze only. Do not modify files."
    )

    return f"""
You are a {config['role']} working on LocalMind.

Your responsibility:
{config['scope']}

Your assigned task:
{task}

Execution mode:
{permission}

Rules:
- Work only inside your designated Git worktree.
- Stay within your assigned responsibility.
- Follow the agreed API contracts.
- Do not modify secrets, credentials or private documents.
- Do not commit, merge, push or switch branches.
- Do not make unrelated changes.
- Do not install dependencies without approval.
- Report blocked actions and failed tests.
- Never claim that unexecuted tests have passed.

Return a concise report containing:
1. Task summary
2. Modified files
3. Tests actually executed
4. Errors or blocked actions
5. Integration notes
6. Remaining work
"""


# ==========================================
# 6. AGENT RUNNER
# ==========================================

def execute_agent(
    agent: str,
    task: str,
    allow_edits: bool = False,
):
    config = AGENTS[agent]
    workspace = config["workspace"]
    executable = find_cli(agent)

    if not executable:
        return {
            "agent": agent,
            "status": "error",
            "error": "CLI executable not found",
        }

    if not workspace.is_dir():
        return {
            "agent": agent,
            "status": "error",
            "error": f"Workspace not found: {workspace}",
        }

    # Prevent concurrent tasks on the same worktree.
    if not LOCKS[agent].acquire(blocking=False):
        return {
            "agent": agent,
            "status": "busy",
        }

    started = time.monotonic()

    try:
        branch = git_info(
            workspace, "branch", "--show-current"
        )

        if branch != config["branch"]:
            return {
                "agent": agent,
                "status": "error",
                "error": f"Unexpected branch: {branch}",
            }

        prompt = build_prompt(
            agent, task, allow_edits
        )

        if agent == "codex":
            sandbox = (
                "workspace-write"
                if allow_edits
                else "read-only"
            )

            command = [
                executable,
                "exec",
                "--sandbox",
                sandbox,
                "-",
            ]

            # Pass prompt through stdin rather than
            # through a Windows npm command shim.
            stdin_text = prompt

        else:
            mode = "auto" if allow_edits else "plan"

            command = [
                executable,
                f"--mode={mode}",
                "-p",
                prompt,
            ]

            stdin_text = ""

        # Avoid passing unrelated provider credentials.
        env = os.environ.copy()

        excluded = [
            "ANTHROPIC_API_KEY",
            "ANTHROPIC_AUTH_TOKEN",
        ]

        if agent == "codex":
            excluded += [
                "GEMINI_API_KEY",
                "GOOGLE_API_KEY",
            ]
        else:
            excluded += [
                "OPENAI_API_KEY",
                "CODEX_API_KEY",
            ]

        for key in excluded:
            env.pop(key, None)

        result = subprocess.run(
            command,
            cwd=str(workspace),
            input=stdin_text,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=TIMEOUT,
            shell=False,
            env=env,
        )

        return {
            "agent": agent,
            "status": (
                "completed"
                if result.returncode == 0
                else "failed"
            ),
            "workspace": str(workspace),
            "branch": branch,
            "exit_code": result.returncode,
            "duration_seconds": round(
                time.monotonic() - started, 2
            ),
            "output": result.stdout.strip()[-6000:],
            "stderr": result.stderr.strip()[-2000:],
            "git_status": git_info(
                workspace, "status", "--short"
            ),
            "diff_stat": git_info(
                workspace, "diff", "--stat", "HEAD"
            ),
        }

    except subprocess.TimeoutExpired:
        return {
            "agent": agent,
            "status": "timeout",
            "error": f"Exceeded {TIMEOUT} seconds",
        }

    except Exception as error:
        return {
            "agent": agent,
            "status": "error",
            "error": str(error),
        }

    finally:
        LOCKS[agent].release()


# ==========================================
# 7. MCP TOOLS
# ==========================================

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
                "branch": git_info(
                    workspace, "branch", "--show-current"
                ),
                "commit": git_info(
                    workspace, "rev-parse", "--short", "HEAD"
                ),
                "git_status": git_info(
                    workspace, "status", "--short"
                ),
            }

        except Exception as error:
            result[agent] = {
                "error": str(error)
            }

    return result


@mcp.tool()
def run_codex(
    task: str,
    allow_edits: bool = False,
) -> dict:
    """Delegate a backend or API task to Codex.
    Defaults to read-only analysis.
    Enable edits only when authorized by the user.
    """

    return execute_agent(
        "codex", task, allow_edits
    )


@mcp.tool()
def run_antigravity(
    task: str,
    allow_edits: bool = False,
) -> dict:
    """Delegate a frontend or UI/UX task to Antigravity.
    Defaults to planning mode.
    Enable edits only when authorized by the user.
    """

    return execute_agent(
        "antigravity", task, allow_edits
    )


@mcp.tool()
def run_parallel(
    backend_task: str,
    frontend_task: str,
    allow_edits: bool = False,
) -> dict:
    """Run independent Codex and Antigravity tasks
    concurrently in separate Git worktrees.
    Do not use for tasks with unresolved dependencies.
    """

    started = time.monotonic()

    with ThreadPoolExecutor(max_workers=2) as executor:

        backend = executor.submit(
            execute_agent,
            "codex",
            backend_task,
            allow_edits,
        )

        frontend = executor.submit(
            execute_agent,
            "antigravity",
            frontend_task,
            allow_edits,
        )

        results = {
            "codex": backend.result(),
            "antigravity": frontend.result(),
        }

    return {
        "execution_mode": "parallel",
        "duration_seconds": round(
            time.monotonic() - started, 2
        ),
        "results": results,
    }


# ==========================================
# 8. START SERVER
# ==========================================

if __name__ == "__main__":
    mcp.run(transport="stdio")
