"""Worker result classification for tools/worker_runner.py, using mocked subprocesses."""

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))

import worker_runner  # noqa: E402

AGY_DENIED_STDERR = (
    'jetski: no output produced — a tool required the "command" permission that headless '
    "mode cannot prompt for, so it was auto-denied. Add an allow-rule under permissions.allow"
)
CODEX_MODEL_ERROR = (
    'ERROR: {"type":"error","status":400,"error":{"type":"invalid_request_error","message":'
    '"The \'gpt-x\' model is not supported when using Codex with a ChatGPT account.",'
    '"code":"model_not_found"}}'
)


def agy_stream(response: str, denied: list[dict[str, str]] | None = None) -> str:
    events = [
        {"event": "system", "type": "system"},
        {
            "event": "result",
            "result": {
                "status": "SUCCESS",
                "response": response,
                "denied_actions": denied or [],
            },
        },
    ]
    return "\n".join(json.dumps(e) for e in events)


# ----------------------------------------------------------------- classify_result


@pytest.mark.parametrize(
    ("agent", "returncode", "stdout", "stderr", "expected"),
    [
        ("codex", 0, "CODEX_READY", "", "completed"),
        ("codex", 0, "   \n", "", "empty_output"),
        ("codex", 1, "", "boom", "failed"),
        ("codex", 1, "", CODEX_MODEL_ERROR, "unavailable"),
        ("codex", 1, "", "There is not enough space on the disk. (os error 112)", "unavailable"),
        ("antigravity", 0, agy_stream("ANTIGRAVITY_READY"), "", "completed"),
        ("antigravity", 0, agy_stream(""), "", "empty_output"),
        (
            "antigravity",
            0,
            agy_stream("", [{"action": "command", "display_name": "Bash"}]),
            AGY_DENIED_STDERR,
            "permission_denied",
        ),
        # Real failure seen on 2026-12-06: exit 0, text output, nothing but the denial notice.
        ("antigravity", 0, "", AGY_DENIED_STDERR, "permission_denied"),
    ],
)
def test_classify_result(
    agent: str, returncode: int, stdout: str, stderr: str, expected: str
) -> None:
    assert worker_runner.classify_result(agent, returncode, stdout, stderr)["status"] == expected


def test_empty_output_is_never_completed_even_with_exit_zero() -> None:
    result = worker_runner.classify_result("antigravity", 0, "", "")
    assert result["status"] == "empty_output"
    assert result["evidence"]


def test_completed_with_denials_keeps_the_answer_and_flags_it() -> None:
    stdout = agy_stream("Partial report", [{"action": "command", "display_name": "Bash"}])
    result = worker_runner.classify_result("antigravity", 0, stdout, "")
    assert result["status"] == "completed"
    assert result["answer"] == "Partial report"
    assert result["denied_actions"] == [{"action": "command", "display_name": "Bash"}]
    assert any("denied" in e for e in result["evidence"])


def test_successful_run_is_not_unavailable_when_transcript_mentions_markers() -> None:
    # Real case 2026-12-06: Codex finished (exit 0, full report) but its stderr transcript
    # contained source code such as error_response(401, "UNAUTHORIZED", ...).
    transcript = (
        'exec: rg -n "401" src\nreturn error_response(401, "UNAUTHORIZED", "Missing token.")\n'
        "test output mentions not enough space on the disk in a fixture\n145 passed"
    )
    result = worker_runner.classify_result("codex", 0, "M1.5.1-B implemented.", transcript)
    assert result["status"] == "completed"


def test_unavailable_wins_over_failed_exit_code() -> None:
    result = worker_runner.classify_result("codex", 1, "", CODEX_MODEL_ERROR)
    assert result["status"] == "unavailable"


def test_antigravity_answer_comes_from_result_event_not_raw_json() -> None:
    result = worker_runner.classify_result("antigravity", 0, agy_stream("Hello"), "")
    assert result["answer"] == "Hello"


# ------------------------------------------------------------------ build_command


def test_codex_command_keeps_sandbox_and_disables_approval_prompts() -> None:
    argv, stdin = worker_runner.build_command("codex", "codex.exe", "PROMPT", allow_edits=False)
    assert argv[argv.index("--sandbox") + 1] == "read-only"
    assert 'approval_policy="never"' in argv
    assert stdin == "PROMPT"

    argv, _ = worker_runner.build_command("codex", "codex.exe", "PROMPT", allow_edits=True)
    assert argv[argv.index("--sandbox") + 1] == "workspace-write"


@pytest.mark.parametrize("allow_edits", [False, True])
def test_no_permission_bypass_flags(allow_edits: bool) -> None:
    for agent in ("codex", "antigravity"):
        argv, _ = worker_runner.build_command(agent, "cli.exe", "PROMPT", allow_edits)
        joined = " ".join(argv)
        assert "dangerously" not in joined
        assert "danger-full-access" not in joined


def test_antigravity_command_is_sandboxed_and_structured() -> None:
    argv, stdin = worker_runner.build_command("antigravity", "agy.exe", "PROMPT", False)
    assert "--mode=plan" in argv
    assert "--sandbox" in argv
    assert argv[argv.index("--output-format") + 1] == "stream-json"
    assert stdin == ""
    argv, _ = worker_runner.build_command("antigravity", "agy.exe", "PROMPT", True)
    assert "--mode=accept-edits" in argv


# ------------------------------------------------------------------ execute_agent


@pytest.fixture
def fake_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Point both agents at a tmp workspace and record subprocess calls."""
    calls: dict[str, Any] = {"run": []}
    for name in worker_runner.AGENTS:
        monkeypatch.setitem(worker_runner.AGENTS[name], "workspace", tmp_path)
    monkeypatch.setattr(worker_runner, "find_cli", lambda agent: f"{agent}.exe")

    def fake_git(_workspace: Path, *args: str) -> str:
        if args[:2] == ("branch", "--show-current"):
            return calls["branch"]
        return ""

    monkeypatch.setattr(worker_runner, "git_info", fake_git)
    calls["branch"] = worker_runner.AGENTS["codex"]["branch"]
    return calls


def _mock_run(monkeypatch: pytest.MonkeyPatch, calls: dict[str, Any], **result: Any) -> None:
    def fake_run(argv: list[str], **kwargs: Any) -> SimpleNamespace:
        calls["run"].append({"argv": argv, **kwargs})
        if "raise" in result:
            raise result["raise"]
        return SimpleNamespace(
            returncode=result.get("returncode", 0),
            stdout=result.get("stdout", ""),
            stderr=result.get("stderr", ""),
        )

    monkeypatch.setattr(worker_runner.subprocess, "run", fake_run)


def test_execute_agent_reports_empty_output(
    fake_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_run(monkeypatch, fake_env, returncode=0, stdout="")
    result = worker_runner.execute_agent("codex", "task")
    assert result["status"] == "empty_output"
    assert result["exit_code"] == 0


def test_execute_agent_reports_permission_denied(
    fake_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_env["branch"] = worker_runner.AGENTS["antigravity"]["branch"]
    _mock_run(monkeypatch, fake_env, returncode=0, stdout="", stderr=AGY_DENIED_STDERR)
    assert worker_runner.execute_agent("antigravity", "task")["status"] == "permission_denied"


def test_execute_agent_timeout(fake_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    _mock_run(monkeypatch, fake_env, **{"raise": subprocess.TimeoutExpired("codex", 600)})
    result = worker_runner.execute_agent("codex", "task")
    assert result["status"] == "timeout"
    assert not worker_runner.LOCKS["codex"].locked()


def test_execute_agent_missing_cli_is_unavailable(
    fake_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(worker_runner, "find_cli", lambda agent: None)
    assert worker_runner.execute_agent("codex", "task")["status"] == "unavailable"


def test_execute_agent_missing_workspace_is_unavailable(
    fake_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setitem(worker_runner.AGENTS["codex"], "workspace", tmp_path / "missing")
    assert worker_runner.execute_agent("codex", "task")["status"] == "unavailable"


def test_execute_agent_wrong_branch_is_error_and_cli_not_started(
    fake_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_env["branch"] = "main"
    _mock_run(monkeypatch, fake_env, returncode=0, stdout="x")
    result = worker_runner.execute_agent("codex", "task")
    assert result["status"] == "error"
    assert fake_env["run"] == []


def test_execute_agent_busy_when_worktree_locked(
    fake_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_run(monkeypatch, fake_env, returncode=0, stdout="x")
    worker_runner.LOCKS["codex"].acquire()
    try:
        assert worker_runner.execute_agent("codex", "task")["status"] == "busy"
    finally:
        worker_runner.LOCKS["codex"].release()


def test_execute_agent_strips_foreign_credentials(
    fake_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "synthetic-test-value")
    monkeypatch.setenv("GEMINI_API_KEY", "synthetic-test-value")
    _mock_run(monkeypatch, fake_env, returncode=0, stdout="ok")
    worker_runner.execute_agent("codex", "task")
    env = fake_env["run"][0]["env"]
    assert "ANTHROPIC_API_KEY" not in env
    assert "GEMINI_API_KEY" not in env
    assert fake_env["run"][0]["shell"] is False


# ------------------------------------------------------------------ configuration


def test_workspaces_can_be_overridden_by_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import importlib

    monkeypatch.setenv("LOCALMIND_CODEX_WORKSPACE", str(tmp_path / "codex"))
    monkeypatch.setenv("LOCALMIND_CODEX_BRANCH", "agent/test-branch")
    try:
        reloaded = importlib.reload(worker_runner)
        assert reloaded.AGENTS["codex"]["workspace"] == tmp_path / "codex"
        assert reloaded.AGENTS["codex"]["branch"] == "agent/test-branch"
    finally:
        monkeypatch.delenv("LOCALMIND_CODEX_WORKSPACE")
        monkeypatch.delenv("LOCALMIND_CODEX_BRANCH")
        importlib.reload(worker_runner)


def test_prompt_pins_pytest_temp_dir_per_agent() -> None:
    prompt = worker_runner.build_prompt("codex", "task", allow_edits=True)
    assert "--basetemp=.pytest_tmp/codex" in prompt
