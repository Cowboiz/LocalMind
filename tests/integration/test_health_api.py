import pytest
from fastapi.testclient import TestClient

from localmind import __version__
from localmind.api.main import create_app
from tests.conftest import FakeLLMClient, make_client, make_settings


def test_health_ok(client: TestClient) -> None:
    response = client.get("/api/v1/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "ollama": "up",
        "chat_model_available": True,
        "embed_model_available": True,
        "version": __version__,
    }


def test_health_reports_missing_model() -> None:
    with make_client(FakeLLMClient(models=["qwen2.5:7b-instruct"])) as client:
        body = client.get("/api/v1/health").json()

    assert body["status"] == "ok"
    assert body["chat_model_available"] is True
    assert body["embed_model_available"] is False


def test_health_degraded_when_ollama_down() -> None:
    with make_client(FakeLLMClient(available=False)) as client:
        response = client.get("/api/v1/health")

    assert response.status_code == 200
    assert response.json()["status"] == "degraded"
    assert response.json()["ollama"] == "down"


def test_foreign_host_header_rejected(client: TestClient) -> None:
    response = client.get("/api/v1/health", headers={"Host": "evil.com"})

    assert response.status_code == 400


def test_loopback_ip_host_header_accepted(client: TestClient) -> None:
    response = client.get("/api/v1/health", headers={"Host": "127.0.0.1:8000"})

    assert response.status_code == 200


def test_unknown_route_uses_json_error_format(client: TestClient) -> None:
    response = client.get("/api/v1/does-not-exist")

    assert response.status_code == 404
    assert response.json() == {
        "error": {"code": "NOT_FOUND", "message": "Not Found", "details": {}}
    }


def test_fastapi_telemetry_disabled_even_if_env_requests_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FASTAPI_OTEL_AUTO_CONFIGURE", "true")
    app = create_app(settings=make_settings(), llm_client=FakeLLMClient())

    assert app._native_telemetry.enabled() is False
    assert app._telemetry["auto_configure"] is False


def test_wrong_method_uses_json_error_format(client: TestClient) -> None:
    response = client.post("/api/v1/health", json={})

    assert response.status_code == 405
    assert response.json()["error"]["code"] == "METHOD_NOT_ALLOWED"
