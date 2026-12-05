from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from localmind.llm.ollama_client import ChatMessage, LLMTimeoutError, LLMUnavailableError
from tests.conftest import FakeLLMClient, make_client

CHAT = "/api/v1/chat"
CONVERSATIONS = "/api/v1/conversations"
MODELS = "/api/v1/models"
DEFAULT_MODEL = "qwen2.5:7b-instruct"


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
            "answer",
            "model",
            "grounded",
            "citations",
            "created_at",
        }
        assert first["model"] == DEFAULT_MODEL
        assert first["answer"] == "Answer 1"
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
        history_url = f"{CONVERSATIONS}/{conversation_id}/messages"
        history = client.get(history_url).json()
        assert history["conversation_id"] == conversation_id
        items = history["items"]
        assert [item["role"] for item in items] == ["user", "assistant", "user", "assistant"]
        assert [item["model"] for item in items] == [None, DEFAULT_MODEL, None, "second"]
        assert items[1]["id"] == first["message_id"]
        assert items[3]["id"] == followup.json()["message_id"]
        assert all(item["mode"] == "chat" and item["citations"] == [] for item in items)

        assert client.get(CONVERSATIONS).json() == {
            "items": [
                {
                    "id": conversation_id,
                    "title": "Xin chào",
                    "message_count": 4,
                    "created_at": first["created_at"],
                    "updated_at": followup.json()["created_at"],
                }
            ],
            "total": 1,
        }
        deleted = client.delete(f"{CONVERSATIONS}/{conversation_id}")
        assert deleted.status_code == 204
        assert deleted.content == b""
        assert client.get(CONVERSATIONS).json() == {"items": [], "total": 0}
        assert client.get(history_url).status_code == 404
        assert client.delete(f"{CONVERSATIONS}/{conversation_id}").status_code == 404
        assert (
            client.post(
                CHAT, json={"message": "Again", "conversation_id": conversation_id}
            ).status_code
            == 404
        )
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
        {"message": "hello", "mode": "rag"},
        {"message": "hello", "model": "  "},
        {"message": "hello", "conversation_id": "private-value"},
        {"message": "hello", "top_k": 0},
        {"message": "hello", "top_k": "5"},
        {"message": "hello", "document_ids": [str(uuid4())] * 51},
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


def test_models_and_conversation_pagination() -> None:
    with make_client(FakeLLMClient(models=[DEFAULT_MODEL, "bge-m3:latest"])) as client:
        assert client.get(MODELS).json() == {
            "models": [
                {"name": DEFAULT_MODEL, "size_bytes": 1},
                {"name": "bge-m3:latest", "size_bytes": 1},
            ],
            "default_chat_model": DEFAULT_MODEL,
            "embed_model": "bge-m3",
        }
        for title in ("First", "Second", "Third"):
            assert client.post(CHAT, json={"message": title}).status_code == 200
        page = client.get(CONVERSATIONS, params={"limit": 1, "offset": 1}).json()
        assert page["total"] == 3
        assert [item["title"] for item in page["items"]] == ["Second"]
        assert client.get(CONVERSATIONS, params={"limit": 101}).status_code == 400
        assert client.get(CONVERSATIONS, params={"offset": -1}).status_code == 400
        assert client.get(f"{CONVERSATIONS}/wrong/messages").status_code == 400


def test_chat_and_history_enforce_configured_local_token() -> None:
    llm = FakeLLMClient(models=[DEFAULT_MODEL])
    token = uuid4().hex
    with make_client(llm, api_token=token) as client:
        assert client.post(CHAT, json={"message": "Hello"}).status_code == 401
        denied = client.get(CONVERSATIONS, headers={"X-LocalMind-Token": "wrong-token"})
        assert denied.status_code == 401
        assert denied.json()["error"]["code"] == "UNAUTHORIZED"
        assert "wrong-token" not in denied.text
        assert token not in denied.text
        headers = {"X-LocalMind-Token": token}
        assert client.post(CHAT, json={"message": "Hello"}, headers=headers).status_code == 200
        assert client.get(CONVERSATIONS, headers=headers).status_code == 200


def test_missing_or_unreachable_model_returns_503() -> None:
    with make_client(FakeLLMClient(models=[DEFAULT_MODEL])) as client:
        response = client.post(CHAT, json={"message": "Hello", "model": "missing:latest"})
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "LLM_UNAVAILABLE"
        assert "Install" in response.json()["error"]["message"]
        assert client.get(CONVERSATIONS).json() == {"items": [], "total": 0}
    with make_client(FakeLLMClient(available=False)) as client:
        for response in (client.get(MODELS), client.post(CHAT, json={"message": "Hello"})):
            assert response.status_code == 503
            assert response.json()["error"]["code"] == "LLM_UNAVAILABLE"
            assert "running" in response.json()["error"]["message"]


@pytest.mark.parametrize(
    ("error_type", "hint"), [(LLMTimeoutError, "timed out"), (LLMUnavailableError, "running")]
)
def test_provider_failure_does_not_save_private_prompt(
    error_type: type[LLMUnavailableError], hint: str, caplog: pytest.LogCaptureFixture
) -> None:
    class FailingLLM(FakeLLMClient):
        def chat(self, model: str, messages: list[ChatMessage]) -> str:
            if len(messages) > 2 or messages[-1]["content"] == "private-prompt":
                raise error_type("private-provider-body")
            return super().chat(model, messages)

    with make_client(FailingLLM(models=[DEFAULT_MODEL])) as client:
        first = client.post(CHAT, json={"message": "private-prompt"})
        assert client.get(CONVERSATIONS).json() == {"items": [], "total": 0}
        successful = client.post(CHAT, json={"message": "Hello"}).json()
        conversation_id = successful["conversation_id"]
        followup = client.post(
            CHAT, json={"message": "private-prompt", "conversation_id": conversation_id}
        )
        for response in (first, followup):
            assert response.status_code == 503
            assert response.json()["error"]["code"] == "LLM_UNAVAILABLE"
            assert hint in response.json()["error"]["message"]
            assert "private-" not in response.text
        history = client.get(f"{CONVERSATIONS}/{conversation_id}/messages").json()
        assert [message["content"] for message in history["items"]] == ["Hello", "Answer 1"]
    assert "private-" not in caplog.text
