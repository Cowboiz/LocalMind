import logging
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest

from localmind.llm.ollama_client import (
    ChatMessage,
    LLMTimeoutError,
    LLMUnavailableError,
    ModelInfo,
    ModelNotFoundError,
    OllamaClient,
)
from localmind.storage.db import connect
from localmind.storage.repositories import ConversationRepository
from tests.conftest import FakeLLMClient, make_client

CHAT = "/api/v1/chat"
MODELS = "/api/v1/models"
DEFAULT_MODEL = "qwen2.5:7b-instruct"


@pytest.mark.parametrize("final_answer", ["LOCALMIND_OK", ""])
def test_chat_normalizes_ollama_output_before_persisting(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
    final_answer: str,
) -> None:
    model = "qwen3:4b"

    def get(url: str, **kwargs: Any) -> httpx.Response:
        return httpx.Response(
            200, json={"models": [{"name": model, "size": 1}]}, request=httpx.Request("GET", url)
        )

    def post(url: str, *, json: dict[str, Any], **kwargs: Any) -> httpx.Response:
        assert json["model"] == model
        assert json["stream"] is json["think"] is False
        return httpx.Response(
            200,
            json={
                "done": True,
                "message": {
                    "content": f"private reasoning prose\n</think>\n{final_answer}",
                    "thinking": "private structured reasoning",
                },
            },
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr(httpx, "get", get)
    monkeypatch.setattr(httpx, "post", post)
    caplog.set_level(logging.INFO)
    llm = OllamaClient("http://127.0.0.1:11434", 1.0)
    with make_client(llm, data_dir=tmp_path, chat_model=model) as client:
        response = client.post(CHAT, json={"message": "Hello"})

    with closing(connect(tmp_path / "localmind.db")) as connection:
        if final_answer:
            assert response.status_code == 200
            body = response.json()
            assert body["answer"] == "LOCALMIND_OK"
            stored = connection.execute(
                "SELECT id, content FROM messages WHERE role = 'assistant'"
            ).fetchall()
            assert [tuple(row) for row in stored] == [(body["message_id"], "LOCALMIND_OK")]
        else:
            assert response.status_code == 503
            assert response.json()["error"]["code"] == "LLM_UNAVAILABLE"
            assert connection.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0
            assert connection.execute("SELECT COUNT(*) FROM conversations").fetchone()[0] == 0
    assert "private reasoning prose" not in response.text
    assert "private structured reasoning" not in response.text
    assert "private" not in caplog.text
    assert "LOCALMIND_OK" not in caplog.text


def test_chat_and_conversation_lifecycle_across_restarts(tmp_path: Path) -> None:
    selected_model = "second:latest"
    llm = FakeLLMClient(models=[DEFAULT_MODEL, selected_model])
    with make_client(llm, data_dir=tmp_path) as client:
        response = client.post(CHAT, json={"message": "  Xin chào  "})
        assert response.status_code == 200
        first = response.json()
        assert set(first) == {
            "conversation_id",
            "message_id",
            "mode",
            "answer",
            "model",
            "grounded",
            "citations",
            "created_at",
        }
        assert first["model"] == DEFAULT_MODEL
        assert first["answer"] == "Answer 1"
        assert first["mode"] == "chat"
        assert first["grounded"] is False
        assert first["citations"] == []
        assert datetime.fromisoformat(first["created_at"]).tzinfo == UTC
        assert UUID(first["conversation_id"]).version == UUID(first["message_id"]).version == 4

    conversation_id = first["conversation_id"]
    with make_client(llm, data_dir=tmp_path) as client:
        followup = client.post(
            CHAT, json={"message": "Again", "conversation_id": conversation_id, "model": "second"}
        )
        assert followup.status_code == 200
        assert followup.json()["conversation_id"] == conversation_id
        assert followup.json()["model"] == "second"
        model, messages_sent = llm.chat_calls[-1]
        assert model == "second"
        assert messages_sent[1:] == [
            {"role": "user", "content": "Xin chào"},
            {"role": "assistant", "content": "Answer 1"},
            {"role": "user", "content": "Again"},
        ]
        items = ConversationRepository(tmp_path / "localmind.db").recent_messages(
            conversation_id, 4
        )
        assert [item.role for item in items] == ["user", "assistant", "user", "assistant"]
        assert [item.model for item in items] == [None, DEFAULT_MODEL, None, "second"]
        assert items[1].id == first["message_id"]
        assert items[3].id == followup.json()["message_id"]
        unseen = client.post(CHAT, json={"message": "Again", "conversation_id": str(uuid4())})
        assert unseen.status_code == 404
        assert unseen.json()["error"]["code"] == "NOT_FOUND"
        assert len(llm.chat_calls) == 2


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"message": ""},
        {"message": " \r\n "},
        {"message": "x" * 8001},
        {"message": 42},
        {"message": "hello", "mode": "unknown"},
        {"message": "hello", "model": "  "},
        {"message": "hello", "model": "a" * 101},
        {"message": "hello", "model": "model?private-value"},
        {"message": "hello", "conversation_id": "private-value"},
        {"message": "hello", "top_k": 5},
        {"message": "hello", "document_ids": []},
        {"message": "hello", "private-field": "private-value"},
    ],
)
def test_invalid_chat_is_rejected_without_echoing_user_input(body: dict[str, Any]) -> None:
    llm = FakeLLMClient(models=[DEFAULT_MODEL])
    with make_client(llm) as client:
        response = client.post(CHAT, json=body)
        assert response.status_code == 400
        assert response.json()["error"]["code"] == "VALIDATION_ERROR"
        assert "private-" not in response.text
        assert llm.chat_calls == []


def test_json_content_type_and_message_length_boundary() -> None:
    llm = FakeLLMClient(models=[DEFAULT_MODEL])
    with make_client(llm) as client:
        for media_type in ("text/plain", "application/vnd.example+json"):
            response = client.post(CHAT, content="{", headers={"Content-Type": media_type})
            assert response.status_code == 415
            assert response.json()["error"]["code"] == "UNSUPPORTED_MEDIA_TYPE"
        assert client.post(CHAT, content=b'{"message":"hello"}').status_code == 415
        headers = {"Content-Type": "application/json; charset=utf-8"}
        assert client.post(CHAT, content="{", headers=headers).status_code == 400
        message = "é" * 8000
        assert client.post(CHAT, json={"message": f" {message} "}, headers=headers).is_success
    assert llm.chat_calls[0][1][-1]["content"] == message


def test_models() -> None:
    with make_client(FakeLLMClient(models=[DEFAULT_MODEL, "bge-m3:latest"])) as client:
        assert client.get(MODELS).json() == {
            "models": [
                {"name": DEFAULT_MODEL, "size_bytes": 1},
                {"name": "bge-m3:latest", "size_bytes": 1},
            ],
            "default_chat_model": DEFAULT_MODEL,
            "embed_model": "bge-m3",
        }


def test_chat_and_models_enforce_configured_local_token() -> None:
    llm = FakeLLMClient(models=[DEFAULT_MODEL])
    token = uuid4().hex
    with make_client(llm, api_token=token) as client:
        assert client.post(CHAT, json={"message": "Hello"}).status_code == 401
        denied = client.get(MODELS, headers={"X-LocalMind-Token": "wrong-token"})
        assert denied.status_code == 401
        assert denied.json()["error"]["code"] == "UNAUTHORIZED"
        assert "wrong-token" not in denied.text
        assert token not in denied.text
        headers = {"X-LocalMind-Token": token}
        assert client.post(CHAT, json={"message": "Hello"}, headers=headers).status_code == 200
        assert client.get(MODELS, headers=headers).status_code == 200


def test_valid_rag_request_is_not_implemented() -> None:
    llm = FakeLLMClient(models=[DEFAULT_MODEL])
    with make_client(llm) as client:
        response = client.post(CHAT, json={"message": "Hello", "mode": "rag"})
        assert response.status_code == 501
        assert response.json()["error"]["code"] == "NOT_IMPLEMENTED"
    assert llm.chat_calls == []


def test_missing_requested_and_default_models_have_distinct_errors() -> None:
    with make_client(FakeLLMClient()) as client:
        requested = client.post(CHAT, json={"message": "Hello", "model": "missing:latest"})
        assert requested.status_code == 400
        assert requested.json()["error"]["code"] == "MODEL_NOT_FOUND"
        assert "Install" in requested.json()["error"]["message"]
        default = client.post(CHAT, json={"message": "Hello"})
        assert default.status_code == 503
        assert default.json()["error"]["code"] == "LLM_UNAVAILABLE"


def test_unreachable_ollama_returns_503() -> None:
    with make_client(FakeLLMClient(available=False)) as client:
        for response in (client.get(MODELS), client.post(CHAT, json={"message": "Hello"})):
            assert response.status_code == 503
            assert response.json()["error"]["code"] == "LLM_UNAVAILABLE"
            assert "running" in response.json()["error"]["message"]


def test_model_discovery_timeout_returns_504() -> None:
    class SlowLLM(FakeLLMClient):
        def list_models(self) -> list[ModelInfo]:
            raise LLMTimeoutError("private-provider-body")

    with make_client(SlowLLM()) as client:
        response = client.get(MODELS)
        assert response.status_code == 504
        assert response.json()["error"]["code"] == "LLM_TIMEOUT"
        assert "private-" not in response.text


@pytest.mark.parametrize(
    ("error_type", "status", "code", "hint"),
    [
        (LLMTimeoutError, 504, "LLM_TIMEOUT", "timed out"),
        (LLMUnavailableError, 503, "LLM_UNAVAILABLE", "running"),
        (ModelNotFoundError, 503, "LLM_UNAVAILABLE", "installed"),
    ],
)
def test_provider_failure_does_not_save_private_prompt(
    error_type: type[LLMUnavailableError],
    status: int,
    code: str,
    hint: str,
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
) -> None:
    class FailingLLM(FakeLLMClient):
        def chat(self, model: str, messages: list[ChatMessage]) -> str:
            if len(messages) > 2 or messages[-1]["content"] == "private-prompt":
                raise error_type("private-provider-body")
            return super().chat(model, messages)

    caplog.set_level(logging.INFO, logger="localmind.services.chat_service")
    with make_client(FailingLLM(models=[DEFAULT_MODEL]), data_dir=tmp_path) as client:
        first = client.post(CHAT, json={"message": "private-prompt"})
        successful = client.post(CHAT, json={"message": "Hello"}).json()
        conversation_id = successful["conversation_id"]
        followup = client.post(
            CHAT, json={"message": "private-prompt", "conversation_id": conversation_id}
        )
        for response in (first, followup):
            assert response.status_code == status
            assert response.json()["error"]["code"] == code
            assert hint in response.json()["error"]["message"]
            assert "private-" not in response.text
        repository = ConversationRepository(tmp_path / "localmind.db")
        history = repository.recent_messages(conversation_id, 10)
        assert [message.content for message in history] == ["Hello", "Answer 1"]
        with closing(connect(tmp_path / "localmind.db")) as connection:
            assert connection.execute("SELECT COUNT(*) FROM conversations").fetchone()[0] == 1
    assert "Chat stored" in caplog.text
    assert "Hello" not in caplog.text
    assert "private-" not in caplog.text
