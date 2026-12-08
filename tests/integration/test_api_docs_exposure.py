"""Security Gate B, audit F8: FastAPI documentation routes are off unless explicitly enabled."""

import pytest

from tests.conftest import FakeLLMClient, make_client

DOC_ROUTES = ["/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"]


@pytest.mark.parametrize("route", DOC_ROUTES)
def test_api_docs_are_disabled_by_default(route: str) -> None:
    with make_client(FakeLLMClient()) as client:
        response = client.get(route)
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "NOT_FOUND"  # usual JSON error, no HTML


def test_api_docs_opt_in_for_development() -> None:
    with make_client(FakeLLMClient(), enable_api_docs=True) as client:
        assert client.get("/openapi.json").status_code == 200
        assert client.get("/docs").status_code == 200
        assert client.get("/redoc").status_code == 200


def test_api_docs_opt_in_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOCALMIND_ENABLE_API_DOCS", "true")
    with make_client(FakeLLMClient()) as client:
        assert client.get("/openapi.json").status_code == 200


def test_api_still_works_without_docs() -> None:
    with make_client(FakeLLMClient(models=["qwen2.5:7b-instruct"])) as client:
        assert client.get("/api/v1/health").status_code == 200
