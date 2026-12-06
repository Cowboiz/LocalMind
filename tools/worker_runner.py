"""Run Codex / Antigravity worker CLIs and classify their outcome.

Kept free of MCP imports so it can be unit-tested with a mocked subprocess.

Worker statuses (``result["status"]``):

- ``completed``          exit 0 and the worker produced a non-empty answer.
- ``empty_output``       exit 0 but no answer text; never treat this as success.
- ``permission_denied``  the CLI auto-denied a tool call and produced no answer.
- ``unavailable``        the worker cannot run: CLI or workspace missing, model or
                         account rejected, not logged in, disk full.
- ``failed``             non-zero exit for any other reason.
- ``timeout``            the CLI exceeded ``TIMEOUT`` seconds.
- ``busy``               another task already holds this worktree.
- ``error``              orchestration error (e.g. git failed, wrong branch).

A ``completed`` result may still carry ``denied_actions`` when some tool calls
were refused; the caller must read them before trusting the report.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

# Worktree locations are machine-specific; override them without code changes, e.g. in the
# MCP server's "env" block (see docs/ARCHITECTURE.md §10).
CODEX_WORKSPACE = os.environ.get("LOCALMIND_CODEX_WORKSPACE", r"D:\LocalMind-Codex-M23")
CODEX_BRANCH = os.environ.get("LOCALMIND_CODEX_BRANCH", "agent/codex-m2-m3")
ANTIGRAVITY_WORKSPACE = os.environ.get(
    "LOCALMIND_ANTIGRAVITY_WORKSPACE", r"D:\LocalMind-Antigravity"
)
ANTIGRAVITY_BRANCH = os.environ.get("LOCALMIND_ANTIGRAVITY_BRANCH", "agent/antigravity-frontend")

AGENTS: dict[str, dict[str, Any]] = {
    "codex": {
        "workspace": Path(CODEX_WORKSPACE),
        "branch": CODEX_BRANCH,
        "role": "Senior Backend Engineer",
        "scope": "Backend, API, database, RAG and backend tests",
    },
    "antigravity": {
        "workspace": Path(ANTIGRAVITY_WORKSPACE),
        "branch": ANTIGRAVITY_BRANCH,
        "role": "Senior Frontend Engineer",
        "scope": "Frontend, UI/UX, components and frontend tests",
    },
}

TIMEOUT = 600
OUTPUT_LIMIT = 6000
STDERR_LIMIT = 2000

LOCKS = {name: threading.Lock() for name in AGENTS}

# Evidence-based markers seen in real worker runs (see docs/ARCHITECTURE.md §10).
UNAVAILABLE_MARKERS = (
    re.compile(r"model_not_found|model_not_in_accessible_catalog", re.I),
    re.compile(r"is not supported when using Codex with a ChatGPT account", re.I),
    re.compile(r"not enough space on the disk|os error 112", re.I),
    re.compile(r"\b401\b.*unauthori[sz]ed|not logged in|please log ?in|login required", re.I),
)
PERMISSION_DENIED_MARKERS = (
    re.compile(r"cannot prompt for, so it was auto-denied", re.I),
    re.compile(r"permission check failed for command", re.I),
)

# Credentials that belong to the other provider (or to Claude) are never passed on.
EXCLUDED_ENV = {
    "codex": ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "GEMINI_API_KEY", "GOOGLE_API_KEY"),
    "antigravity": ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY", "CODEX_API_KEY"),
}


# ------------------------------------------------------------------ discovery


def find_cli(agent: str) -> str | None:
    if agent == "codex":
        return shutil.which("codex.exe") or shutil.which("codex.cmd")
    if agent == "antigravity":
        executable = shutil.which("agy.exe")
        if executable:
            return executable
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            fallback = Path(local_app_data) / "agy" / "bin" / "agy.exe"
            if fallback.is_file():
                return str(fallback)
    return None


def git_info(workspace: Path, *args: str) -> str:
    result = subprocess.run(  # noqa: S603 - fixed argv, shell=False
        ["git", *args],  # noqa: S607 - git resolved from PATH like the user's shell
        cwd=str(workspace),
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
        check=True,
    )
    return result.stdout.strip()


# --------------------------------------------------------------------- prompt


def build_prompt(agent: str, task: str, allow_edits: bool) -> str:
    config = AGENTS[agent]
    permission = (
        "Implement the assigned task." if allow_edits else "Analyze only. Do not modify files."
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
- Run pytest with --basetemp=.pytest_tmp/{agent} (create .pytest_tmp first if missing);
  never create temporary folders elsewhere in the worktree.

Return a concise report containing:
1. Task summary
2. Modified files
3. Tests actually executed
4. Errors or blocked actions
5. Integration notes
6. Remaining work
"""


def build_command(
    agent: str, executable: str, prompt: str, allow_edits: bool
) -> tuple[list[str], str]:
    """Return (argv, stdin_text). Sandboxes stay on; no permission bypass flags."""
    if agent == "codex":
        sandbox = "workspace-write" if allow_edits else "read-only"
        # approval_policy=never: a command blocked by the sandbox fails instead of
        # waiting for an approval nobody can give in a headless run.
        argv = [
            executable,
            "exec",
            "--sandbox",
            sandbox,
            "-c",
            'approval_policy="never"',
            "-",
        ]
        return argv, prompt  # prompt via stdin avoids Windows command-line quoting limits

    # Antigravity: plan = read-only; accept-edits auto-accepts file edits only.
    # --sandbox keeps terminal restrictions; stream-json exposes denied_actions.
    mode = "accept-edits" if allow_edits else "plan"
    argv = [
        executable,
        f"--mode={mode}",
        "--sandbox",
        "--output-format",
        "stream-json",
        "--print-timeout",
        f"{TIMEOUT - 30}s",  # let agy stop cleanly before the hard subprocess timeout
        "-p",
        prompt,
    ]
    return argv, ""


# ------------------------------------------------------------- classification


def parse_antigravity_stream(stdout: str) -> tuple[str, list[dict[str, Any]], bool]:
    """Extract (response_text, denied_actions, parsed) from agy stream-json output."""
    response = ""
    denied: list[dict[str, Any]] = []
    parsed = False
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get("event") == "result" and isinstance(event.get("result"), dict):
            parsed = True
            result = event["result"]
            text = result.get("response")
            response = text if isinstance(text, str) else ""
            actions = result.get("denied_actions")
            if isinstance(actions, list):
                denied = [a for a in actions if isinstance(a, dict)]
    return response, denied, parsed


def classify_result(
    agent: str, returncode: int, stdout: str, stderr: str
) -> dict[str, Any]:
    """Map a finished CLI run to a status, answer text and evidence."""
    answer = stdout.strip()
    denied: list[dict[str, Any]] = []

    if agent == "antigravity":
        response, denied, parsed = parse_antigravity_stream(stdout)
        if parsed:
            answer = response.strip()

    combined = f"{stdout}\n{stderr}"
    evidence: list[str] = []
    # stderr also carries the worker's transcript (files it read, test output), so markers
    # are only trusted when the run did not succeed — a finished answer outranks them.
    run_failed = returncode != 0 or not answer

    if run_failed and any(p.search(combined) for p in UNAVAILABLE_MARKERS):
        status = "unavailable"
        evidence.append("worker CLI reported model/account/disk unavailability")
    elif not answer and (denied or any(p.search(combined) for p in PERMISSION_DENIED_MARKERS)):
        status = "permission_denied"
        evidence.append("tool call auto-denied in headless mode and no answer produced")
    elif returncode != 0:
        status = "failed"
        evidence.append(f"non-zero exit code {returncode}")
    elif not answer:
        status = "empty_output"
        evidence.append("exit code 0 but the worker produced no answer")
    else:
        status = "completed"

    if denied and status == "completed":
        evidence.append(f"{len(denied)} tool call(s) were denied; verify the report")

    return {"status": status, "answer": answer, "denied_actions": denied, "evidence": evidence}


# --------------------------------------------------------------------- runner


def _unavailable(agent: str, error: str) -> dict[str, Any]:
    return {"agent": agent, "status": "unavailable", "error": error}


def execute_agent(agent: str, task: str, allow_edits: bool = False) -> dict[str, Any]:
    config = AGENTS[agent]
    workspace: Path = config["workspace"]
    executable = find_cli(agent)

    if not executable:
        return _unavailable(agent, "CLI executable not found")
    if not workspace.is_dir():
        return _unavailable(agent, f"Workspace not found: {workspace}")

    if not LOCKS[agent].acquire(blocking=False):
        return {"agent": agent, "status": "busy"}

    started = time.monotonic()
    try:
        branch = git_info(workspace, "branch", "--show-current")
        if branch != config["branch"]:
            return {"agent": agent, "status": "error", "error": f"Unexpected branch: {branch}"}

        argv, stdin_text = build_command(
            agent, executable, build_prompt(agent, task, allow_edits), allow_edits
        )
        env = os.environ.copy()
        for key in EXCLUDED_ENV[agent]:
            env.pop(key, None)

        try:
            proc = subprocess.run(  # noqa: S603 - argv built here, shell=False
                argv,
                cwd=str(workspace),
                input=stdin_text,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=TIMEOUT,
                shell=False,
                env=env,
            )
        except subprocess.TimeoutExpired:
            return {
                "agent": agent,
                "status": "timeout",
                "error": f"Exceeded {TIMEOUT} seconds",
                "duration_seconds": round(time.monotonic() - started, 2),
            }

        classified = classify_result(agent, proc.returncode, proc.stdout or "", proc.stderr or "")
        return {
            "agent": agent,
            "status": classified["status"],
            "evidence": classified["evidence"],
            "denied_actions": classified["denied_actions"],
            "workspace": str(workspace),
            "branch": branch,
            "exit_code": proc.returncode,
            "duration_seconds": round(time.monotonic() - started, 2),
            "output": classified["answer"][-OUTPUT_LIMIT:],
            "stderr": (proc.stderr or "").strip()[-STDERR_LIMIT:],
            "git_status": git_info(workspace, "status", "--short"),
            "diff_stat": git_info(workspace, "diff", "--stat", "HEAD"),
        }
    except Exception as error:  # noqa: BLE001 - reported to the orchestrator, never raised
        return {"agent": agent, "status": "error", "error": f"{type(error).__name__}: {error}"}
    finally:
        LOCKS[agent].release()
