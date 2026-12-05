from typing import Any

import httpx
import pytest

from localmind.llm import ollama_client
from localmind.llm.ollama_client import (
    LLMUnavailableError,
    ModelInfo,
    OllamaClient,
    model_is_available,
)

INSTALLED = [ModelInfo("qwen2.5:7b-instruct", 1), ModelInfo("bge-m3:latest", 1)]


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("qwen2.5:7b-instruct", True),
        ("bge-m3", True),
        ("bge-m3:latest", True),
        ("qwen2.5", False),
        ("llama3.1:8b", False),
    ],
)
def test_model_is_available(model: str, expected: bool) -> None:
    assert model_is_available(model, INSTALLED) is expected


def _fake_get(response: httpx.Response) -> Any:
    def fake_get(url: str, timeout: float) -> httpx.Response:
        response.request = httpx.Request("GET", url)
        return response

    return fake_get


def test_list_models_parses_tags(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = {"models": [{"name": "bge-m3:latest", "size": 1200}]}
    monkeypatch.setattr(ollama_client.httpx, "get", _fake_get(httpx.Response(200, json=payload)))

    models = OllamaClient("http://127.0.0.1:11434", 1.0).list_models()

    assert models == [ModelInfo("bge-m3:latest", 1200)]


def test_list_models_connection_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(url: str, timeout: float) -> httpx.Response:
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(ollama_client.httpx, "get", refuse)

    with pytest.raises(LLMUnavailableError, match="Is Ollama running"):
        OllamaClient("http://127.0.0.1:11434", 1.0).list_models()


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(500, text="boom"),
        httpx.Response(200, text="not json"),
        httpx.Response(200, json={"unexpected": True}),
    ],
)
def test_list_models_bad_responses(
    monkeypatch: pytest.MonkeyPatch, response: httpx.Response
) -> None:
    monkeypatch.setattr(ollama_client.httpx, "get", _fake_get(response))

    with pytest.raises(LLMUnavailableError):
        OllamaClient("http://127.0.0.1:11434", 1.0).list_models()
