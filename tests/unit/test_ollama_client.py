from typing import Any

import httpx
import pytest

from localmind.llm import ollama_client
from localmind.llm.ollama_client import (
    ChatMessage,
    LLMTimeoutError,
    LLMUnavailableError,
    ModelInfo,
    ModelNotFoundError,
    OllamaClient,
    model_is_available,
)
from tests.conftest import make_client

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
    def fake_get(url: str, timeout: float, *, trust_env: bool) -> httpx.Response:
        assert timeout == 1.0
        assert trust_env is False
        response.request = httpx.Request("GET", url)
        return response

    return fake_get


def test_list_models_parses_tags(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = {"models": [{"name": "bge-m3:latest", "size": 1200}]}
    monkeypatch.setattr(ollama_client.httpx, "get", _fake_get(httpx.Response(200, json=payload)))

    models = OllamaClient("http://127.0.0.1:11434", 1.0).list_models()

    assert models == [ModelInfo("bge-m3:latest", 1200)]


@pytest.mark.parametrize("failure", [httpx.ConnectError, httpx.ConnectTimeout])
def test_list_models_connection_error(
    monkeypatch: pytest.MonkeyPatch, failure: type[httpx.HTTPError]
) -> None:
    def refuse(url: str, timeout: float, *, trust_env: bool) -> httpx.Response:
        raise failure("refused")

    monkeypatch.setattr(ollama_client.httpx, "get", refuse)

    with pytest.raises(LLMUnavailableError) as caught:
        OllamaClient("http://127.0.0.1:11434", 1.0).list_models()
    assert type(caught.value) is LLMUnavailableError
    assert str(caught.value) == "Cannot reach Ollama. Is Ollama running?"


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(500, text="boom"),
        httpx.Response(200, text="not json"),
        httpx.Response(200, json={"unexpected": True}),
        httpx.Response(200, json={"models": [{"name": "broken", "size": None}]}),
    ],
)
def test_list_models_bad_responses(
    monkeypatch: pytest.MonkeyPatch, response: httpx.Response
) -> None:
    monkeypatch.setattr(ollama_client.httpx, "get", _fake_get(response))

    with pytest.raises(LLMUnavailableError):
        OllamaClient("http://127.0.0.1:11434", 1.0).list_models()


def test_list_models_excludes_remote_models(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = {
        "models": [
            {"name": "local:latest", "size": 100},
            {"name": "remote:latest", "size": 0, "remote_host": "https://ollama.com"},
            {"name": "alias:latest", "size": 0, "remote_model": "remote"},
            {"name": "example:7b-cloud", "size": 0},
        ]
    }
    monkeypatch.setattr(ollama_client.httpx, "get", _fake_get(httpx.Response(200, json=payload)))

    assert OllamaClient("http://127.0.0.1:11434", 1.0).list_models() == [
        ModelInfo("local:latest", 100)
    ]


def test_chat_uses_local_nonstreaming_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    messages: list[ChatMessage] = [{"role": "user", "content": "Xin chào"}]

    def post(url: str, *, json: dict[str, Any], timeout: float, trust_env: bool) -> httpx.Response:
        assert url == "http://127.0.0.1:11434/api/chat"
        assert json == {"model": "local", "messages": messages, "stream": False, "think": False}
        assert timeout == 120
        assert trust_env is False
        return httpx.Response(
            200,
            json={
                "done": True,
                "message": {
                    "content": "<think>private\nreasoning</think>Chào bạn",
                    "thinking": "Private structured reasoning.",
                },
            },
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr(ollama_client.httpx, "post", post)
    client = OllamaClient("http://127.0.0.1:11434/", 1, chat_timeout_seconds=120)

    assert client.chat("local", messages) == "Chào bạn"


@pytest.mark.parametrize(
    ("failure", "expected", "message"),
    [
        (httpx.ConnectError, LLMUnavailableError, "Cannot reach Ollama. Is Ollama running?"),
        (httpx.ConnectTimeout, LLMUnavailableError, "Cannot reach Ollama. Is Ollama running?"),
        (httpx.ReadTimeout, LLMTimeoutError, "Ollama timed out generating an answer."),
    ],
)
def test_chat_transport_errors_are_redacted(
    monkeypatch: pytest.MonkeyPatch,
    failure: type[httpx.HTTPError],
    expected: type[LLMUnavailableError],
    message: str,
) -> None:
    def post(*args: Any, **kwargs: Any) -> httpx.Response:
        raise failure("private provider details")

    monkeypatch.setattr(ollama_client.httpx, "post", post)
    with pytest.raises(expected) as caught:
        OllamaClient("http://127.0.0.1:11434", 1).chat("local", [])
    assert type(caught.value) is expected
    assert str(caught.value) == message


def test_chat_api_returns_503_on_ollama_connect_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = {"models": [{"name": "local:latest", "size": 1}]}
    monkeypatch.setattr(ollama_client.httpx, "get", _fake_get(httpx.Response(200, json=payload)))

    def post(*args: Any, **kwargs: Any) -> httpx.Response:
        raise httpx.ConnectTimeout("private provider details")

    monkeypatch.setattr(ollama_client.httpx, "post", post)
    with make_client(OllamaClient("http://127.0.0.1:11434", 1.0), chat_model="local") as client:
        response = client.post("/api/v1/chat", json={"message": "Hello"})

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "LLM_UNAVAILABLE"


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(404, json={"error": "private provider details"}),
        httpx.Response(500, json={"error": "private provider details"}),
        httpx.Response(200, text="private invalid JSON"),
        httpx.Response(200, json={"message": {"content": ["private"]}}),
    ],
)
def test_chat_rejects_bad_provider_responses(
    monkeypatch: pytest.MonkeyPatch, response: httpx.Response
) -> None:
    def post(url: str, **kwargs: Any) -> httpx.Response:
        response.request = httpx.Request("POST", url)
        return response

    monkeypatch.setattr(ollama_client.httpx, "post", post)
    with pytest.raises(LLMUnavailableError) as caught:
        OllamaClient("http://127.0.0.1:11434", 1).chat("local", [])
    assert str(caught.value) == "Ollama could not generate an answer."


@pytest.mark.parametrize(
    ("content", "done", "error_message"),
    [
        ("  ", True, "The model returned no final answer."),
        ("<think>private</think>", True, "The model returned no final answer."),
        ("Partial answer", False, "The model returned an incomplete answer."),
    ],
)
def test_chat_rejects_empty_or_incomplete_answers(
    monkeypatch: pytest.MonkeyPatch, content: str, done: bool, error_message: str
) -> None:
    def post(url: str, **kwargs: Any) -> httpx.Response:
        return httpx.Response(
            200,
            json={"message": {"content": content, "thinking": "private"}, "done": done},
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr(ollama_client.httpx, "post", post)
    with pytest.raises(LLMUnavailableError) as caught:
        OllamaClient("http://127.0.0.1:11434", 1).chat("local", [])
    assert type(caught.value) is LLMUnavailableError
    assert str(caught.value) == error_message


def test_chat_rejects_cloud_model_before_sending_prompt(monkeypatch: pytest.MonkeyPatch) -> None:
    def post(*args: Any, **kwargs: Any) -> httpx.Response:
        pytest.fail("Cloud prompts must not be sent to Ollama.")

    monkeypatch.setattr(ollama_client.httpx, "post", post)
    with pytest.raises(LLMUnavailableError, match="Cloud models"):
        OllamaClient("http://127.0.0.1:11434", 1).chat("example:cloud", [])


def test_chat_classifies_ollama_model_not_found(monkeypatch: pytest.MonkeyPatch) -> None:
    def post(url: str, **kwargs: Any) -> httpx.Response:
        return httpx.Response(
            404,
            json={"error": "model 'private-model' not found"},
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr(ollama_client.httpx, "post", post)
    with pytest.raises(ModelNotFoundError) as caught:
        OllamaClient("http://127.0.0.1:11434", 1).chat("local", [])
    assert "private-model" not in str(caught.value)
