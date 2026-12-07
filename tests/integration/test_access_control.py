"""Security Gate A: browser-origin policy (F2) and mandatory token for document access (F3).

Synthetic data only: temporary approved directories and databases, fake LLM.
"""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from localmind.api.main import create_app
from tests.conftest import TEST_TOKEN as TOKEN
from tests.conftest import FakeLLMClient, make_client, make_settings

MISSING_ID = "3f0e6a1c-2b4d-4c8e-9f10-123456789abc"
TRUSTED = "http://127.0.0.1:4173"


def client_with(**settings: object) -> TestClient:
    return make_client(FakeLLMClient(models=["qwen2.5:7b-instruct"]), **settings)


def chat(client: TestClient, headers: dict[str, str]) -> int:
    return client.post("/api/v1/chat", json={"message": "hi"}, headers=headers).status_code


# ------------------------------------------------------------------------------ F2


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "http://evil.example"},
        {"Origin": "null"},
        {"Origin": "http://127.0.0.1:9999"},  # same site, different application
        {"Origin": "http://127.0.0.1:4173.evil.example"},
        {"Sec-Fetch-Site": "cross-site"},
        {"Sec-Fetch-Site": "same-site"},
        {"Sec-Fetch-Site": "bogus"},
        {"Origin": TRUSTED, "Sec-Fetch-Site": "cross-site"},
    ],
)
def test_untrusted_browser_requests_are_rejected_with_403(headers: dict[str, str]) -> None:
    with client_with(trusted_origins=[TRUSTED]) as client:
        response = client.post("/api/v1/chat", json={"message": "hi"}, headers=headers)
        assert response.status_code == 403
        assert response.json() == {
            "error": {
                "code": "FORBIDDEN_ORIGIN",
                "message": "Cross-origin request rejected. Use the LocalMind page on this machine.",
                "details": {},
            }
        }


def test_bodyless_cross_site_delete_is_rejected_before_routing() -> None:
    with client_with() as client:
        response = client.delete(
            f"/api/v1/conversations/{MISSING_ID}", headers={"Origin": "http://evil.example"}
        )
        assert response.status_code == 403  # not 404: rejected before the route runs
        response = client.delete(
            f"/api/v1/conversations/{MISSING_ID}", headers={"Sec-Fetch-Site": "cross-site"}
        )
        assert response.status_code == 403


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": TRUSTED, "Sec-Fetch-Site": "same-origin"},
        {"Origin": "HTTP://127.0.0.1:4173"},  # origins compare case-insensitively
        {"Sec-Fetch-Site": "same-origin"},
        {"Sec-Fetch-Site": "none"},  # user-initiated navigation
        {},  # non-browser client (curl, proxy after validation)
    ],
)
def test_trusted_or_non_browser_requests_pass(headers: dict[str, str]) -> None:
    with client_with(trusted_origins=[TRUSTED]) as client:
        assert chat(client, headers) == 200


def test_no_origin_is_trusted_by_default() -> None:
    with client_with() as client:
        assert chat(client, {"Origin": TRUSTED}) == 403


def test_safe_methods_are_not_subject_to_the_origin_policy() -> None:
    with client_with() as client:
        response = client.get(
            "/api/v1/health",
            headers={"Origin": "http://evil.example", "Sec-Fetch-Site": "cross-site"},
        )
        assert response.status_code == 200  # read-only; the browser's same-origin policy hides it
        assert "access-control-allow-origin" not in response.headers  # never any CORS


def test_missing_origin_does_not_bypass_the_token() -> None:
    with client_with(api_token=TOKEN) as client:
        assert chat(client, {}) == 401
        assert chat(client, {"X-LocalMind-Token": TOKEN}) == 200


def test_origin_policy_runs_before_the_token_check() -> None:
    with client_with(api_token=TOKEN) as client:
        assert chat(client, {"Origin": "http://evil.example", "X-LocalMind-Token": TOKEN}) == 403


@pytest.mark.parametrize(
    "origins",
    [
        ["*"],
        ["null"],
        ["http://evil.example:4173"],
        ["https://127.0.0.1:4173"],
        ["http://127.0.0.1"],
        ["http://127.0.0.1:4173/"],
        ["http://127.0.0.1:4173/path"],
        ["http://user:pw@127.0.0.1:4173"],
    ],
)
def test_trusted_origins_must_be_exact_loopback_origins(origins: list[str]) -> None:
    with pytest.raises(ValidationError, match="LOCALMIND_TRUSTED_ORIGINS"):
        make_settings(trusted_origins=origins)


# ------------------------------------------------------------------------------ F3


def test_chat_only_mode_without_token_still_starts() -> None:
    settings = make_settings()
    assert settings.approved_dirs == {}
    app = create_app(settings=settings, llm_client=FakeLLMClient())
    with TestClient(app, base_url="http://localhost") as client:
        assert client.get("/api/v1/health").status_code == 200


@pytest.mark.parametrize("token", ["", None])
def test_approved_dirs_without_token_fail_before_startup(tmp_path: Path, token: str | None) -> None:
    docs = tmp_path / "synthetic-docs"
    docs.mkdir()
    data = tmp_path / "data"
    extra = {} if token is None else {"api_token": token}
    with pytest.raises(ValidationError, match="LOCALMIND_API_TOKEN is required") as error:
        make_settings(approved_dirs={"notes": docs}, data_dir=data, **extra)
    assert "synthetic" not in str(error.value)  # no configured values echoed
    assert not data.exists()  # nothing was opened or created


def test_approved_dirs_from_environment_without_token_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LOCALMIND_APPROVED_DIRS", '{"notes": "' + tmp_path.as_posix() + '"}')
    with pytest.raises(ValidationError, match="LOCALMIND_API_TOKEN is required"):
        make_settings()


def test_approved_dirs_with_token_require_it_on_every_api_call(tmp_path: Path) -> None:
    docs = tmp_path / "synthetic-docs"
    docs.mkdir()
    with client_with(approved_dirs={"notes": docs}, api_token=TOKEN) as client:
        url = "/api/v1/conversations"
        assert client.get(url).status_code == 401
        assert client.get(url, headers={"X-LocalMind-Token": "wrong-token"}).status_code == 401
        assert client.get(url, headers={"X-LocalMind-Token": TOKEN[:-1]}).status_code == 401
        response = client.get(url, headers={"X-LocalMind-Token": TOKEN})
        assert response.status_code == 200
        unauthorized = client.get(url, headers={"X-LocalMind-Token": "wrong-token"})
        assert TOKEN not in unauthorized.text and "wrong-token" not in unauthorized.text


def test_token_is_not_logged_at_startup(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level("DEBUG"), client_with(
        approved_dirs={"notes": tmp_path}, api_token=TOKEN
    ) as client:
        client.get("/api/v1/health")
    assert TOKEN not in caplog.text
