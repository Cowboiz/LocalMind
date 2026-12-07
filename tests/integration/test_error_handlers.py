import logging
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from localmind.api.main import create_app
from tests.conftest import TEST_TOKEN, FakeLLMClient, make_settings


def _app_with_test_routes() -> FastAPI:
    app = create_app(settings=make_settings(), llm_client=FakeLLMClient())

    @app.get("/api/v1/_test/items/{item_id}")
    def get_item(item_id: int) -> dict[str, int]:
        return {"item_id": item_id}

    @app.get("/api/v1/_test/crash")
    def crash() -> None:
        raise RuntimeError("secret document text must not leak")

    return app


def test_validation_error_is_400_without_echoing_input() -> None:
    client = TestClient(_app_with_test_routes(), base_url="http://localhost")

    response = client.get("/api/v1/_test/items/private-value")

    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == "VALIDATION_ERROR"
    assert error["details"]["errors"][0]["loc"] == ["path", "item_id"]
    assert "private-value" not in response.text


def test_unhandled_error_is_generic_500() -> None:
    client = TestClient(
        _app_with_test_routes(), base_url="http://localhost", raise_server_exceptions=False
    )

    response = client.get("/api/v1/_test/crash")

    assert response.status_code == 500
    assert response.json()["error"]["code"] == "INTERNAL_ERROR"
    assert "secret" not in response.text


def test_missing_approved_dir_logs_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    settings = make_settings(approved_dirs={"gone": tmp_path / "unplugged"}, api_token=TEST_TOKEN)

    with caplog.at_level(logging.WARNING):
        create_app(settings=settings, llm_client=FakeLLMClient())

    assert "'gone' does not exist" in caplog.text
