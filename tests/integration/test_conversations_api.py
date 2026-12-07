import logging
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime, tzinfo
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from localmind.llm.normalize import normalize_model_output
from localmind.llm.ollama_client import ChatMessage
from localmind.storage import repositories
from localmind.storage.db import connect
from localmind.storage.repositories import ConversationRepository
from tests.conftest import FakeLLMClient, make_client

CHAT = "/api/v1/chat"
CONVERSATIONS = "/api/v1/conversations"
MODEL = "qwen2.5:7b-instruct"


def send_chat(client: TestClient, message: str, **fields: str) -> dict[str, Any]:
    response = client.post(CHAT, json={"message": message, **fields})
    assert response.status_code == 200
    return response.json()


def assert_error(response: httpx.Response, status: int, code: str) -> None:
    assert response.status_code == status
    assert response.json()["error"]["code"] == code


def test_conversation_list_is_initially_empty(client: TestClient) -> None:
    response = client.get(CONVERSATIONS)
    assert response.status_code == 200
    assert response.json() == {"items": [], "total": 0}


def test_list_recency_and_paging(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    turns = iter(datetime(2026, 1, day, tzinfo=UTC) for day in (1, 2, 3))

    class TurnClock(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> datetime:
            return next(turns)

    monkeypatch.setattr(repositories, "datetime", TurnClock)
    older = send_chat(client, "Xin chào")
    newer = send_chat(client, "Second conversation")
    older_id, newer_id = older["conversation_id"], newer["conversation_id"]
    before = client.get(CONVERSATIONS)
    assert before.status_code == 200
    assert [item["id"] for item in before.json()["items"]] == [newer_id, older_id]

    followup = send_chat(client, "Follow-up", conversation_id=older_id)
    first_page = client.get(CONVERSATIONS, params={"limit": 1, "offset": 0})
    assert first_page.status_code == 200
    assert first_page.json() == {
        "items": [
            {
                "id": older_id,
                "title": "Xin chào",
                "message_count": 4,
                "created_at": older["created_at"],
                "updated_at": followup["created_at"],
            }
        ],
        "total": 2,
    }
    second_page = client.get(CONVERSATIONS, params={"limit": 1, "offset": 1})
    assert second_page.status_code == 200
    assert second_page.json() == {"items": before.json()["items"][:1], "total": 2}
    past_end = client.get(CONVERSATIONS, params={"limit": 100, "offset": 2**63})
    assert past_end.status_code == 200
    assert past_end.json() == {"items": [], "total": 2}


@pytest.mark.parametrize("query", ["limit=0", "limit=101", "offset=-1", "limit=abc"])
def test_list_rejects_invalid_pagination(client: TestClient, query: str) -> None:
    assert_error(client.get(f"{CONVERSATIONS}?{query}"), 400, "VALIDATION_ERROR")


def test_messages_return_stored_normalized_answers_and_isolate_conversations(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    class NormalizingLLM(FakeLLMClient):
        def chat(self, model: str, messages: list[ChatMessage]) -> str:
            answer = super().chat(model, messages)
            return normalize_model_output(f"<think>private reasoning</think>\n {answer}", model)

    caplog.set_level(logging.INFO)
    with make_client(NormalizingLLM(models=[MODEL]), data_dir=tmp_path) as client:
        first = send_chat(client, "  Xin chào  ")
        second = send_chat(client, "Second conversation")
        first_id, second_id = first["conversation_id"], second["conversation_id"]
        followup = send_chat(client, "Follow-up", conversation_id=first_id)
        assert client.get(CONVERSATIONS).status_code == 200
        for conversation_id, turns in (
            (first_id, [("Xin chào", first, "Answer 1"), ("Follow-up", followup, "Answer 3")]),
            (second_id, [("Second conversation", second, "Answer 2")]),
        ):
            response = client.get(f"{CONVERSATIONS}/{conversation_id}/messages")
            assert response.status_code == 200
            items = response.json()["items"]
            assert len(items) == 2 * len(turns)
            expected = []
            for index, (prompt, turn, answer) in enumerate(turns):
                assert turn["answer"] == answer
                expected.extend(
                    [
                        {
                            "id": items[2 * index]["id"],
                            "role": "user",
                            "mode": "chat",
                            "content": prompt,
                            "model": None,
                            "citations": [],
                            "created_at": turn["created_at"],
                        },
                        {
                            "id": turn["message_id"],
                            "role": "assistant",
                            "mode": "chat",
                            "content": answer,
                            "model": MODEL,
                            "citations": [],
                            "created_at": turn["created_at"],
                        },
                    ]
                )
            assert response.json() == {"conversation_id": conversation_id, "items": expected}
    assert "Xin chào" not in caplog.text
    assert "Second conversation" not in caplog.text
    assert "Answer 1" not in caplog.text
    assert "private reasoning" not in caplog.text


@pytest.mark.parametrize("invalid_id", ["not-a-uuid", "00000000-0000-1000-8000-000000000000"])
def test_conversation_routes_require_uuid4(client: TestClient, invalid_id: str) -> None:
    url = f"{CONVERSATIONS}/{invalid_id}"
    assert_error(client.get(f"{url}/messages"), 400, "VALIDATION_ERROR")
    assert_error(client.delete(url), 400, "VALIDATION_ERROR")


def test_unknown_conversation_returns_not_found(client: TestClient) -> None:
    url = f"{CONVERSATIONS}/{uuid4()}"
    assert_error(client.get(f"{url}/messages"), 404, "NOT_FOUND")
    assert_error(client.delete(url), 404, "NOT_FOUND")


def test_delete_cascades_and_prevents_subsequent_chat(tmp_path: Path) -> None:
    llm = FakeLLMClient(models=[MODEL])
    with make_client(llm, data_dir=tmp_path) as client:
        target = send_chat(client, "Delete me")["conversation_id"]
        survivor = send_chat(client, "Keep me")["conversation_id"]
        url = f"{CONVERSATIONS}/{target}"
        deleted = client.delete(url)
        assert "content-type" not in deleted.request.headers
        assert deleted.status_code == 204
        assert deleted.content == b""
        assert_error(client.get(f"{url}/messages"), 404, "NOT_FOUND")
        assert_error(client.delete(url), 404, "NOT_FOUND")
        remaining = client.get(CONVERSATIONS).json()
        assert remaining["total"] == 1
        assert [item["id"] for item in remaining["items"]] == [survivor]
        with closing(connect(tmp_path / "localmind.db")) as connection:
            assert connection.execute(
                "SELECT COUNT(*) FROM messages WHERE conversation_id = ?", (target,)
            ).fetchone()[0] == 0
            rejected = client.post(CHAT, json={"message": "Again", "conversation_id": target})
            assert_error(rejected, 404, "NOT_FOUND")
            assert connection.execute("SELECT COUNT(*) FROM conversations").fetchone()[0] == 1
            assert connection.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 2
    assert len(llm.chat_calls) == 2


def test_chat_cannot_save_when_conversation_is_deleted_during_generation(tmp_path: Path) -> None:
    db_path = tmp_path / "localmind.db"
    repository = ConversationRepository(db_path)

    class DeletingLLM(FakeLLMClient):
        delete_on_chat: str | None = None

        def chat(self, model: str, messages: list[ChatMessage]) -> str:
            answer = super().chat(model, messages)
            if self.delete_on_chat is not None:
                repository.delete(self.delete_on_chat)
            return answer

    llm = DeletingLLM(models=[MODEL])
    with make_client(llm, data_dir=tmp_path) as client:
        conversation_id = send_chat(client, "First turn")["conversation_id"]
        llm.delete_on_chat = conversation_id
        response = client.post(
            CHAT, json={"message": "In-flight turn", "conversation_id": conversation_id}
        )
        assert_error(response, 404, "NOT_FOUND")
        assert len(llm.chat_calls) == 2
        with closing(connect(db_path)) as connection:
            assert connection.execute("SELECT COUNT(*) FROM conversations").fetchone()[0] == 0
            assert connection.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0


def test_all_conversation_routes_enforce_token(monkeypatch: pytest.MonkeyPatch) -> None:
    token = uuid4().hex
    monkeypatch.setenv("LOCALMIND_API_TOKEN", token)
    with make_client(FakeLLMClient(models=[MODEL])) as client:
        headers = {"X-LocalMind-Token": token}
        created = client.post(CHAT, json={"message": "Hello"}, headers=headers)
        assert created.status_code == 200
        url = f"{CONVERSATIONS}/{created.json()['conversation_id']}"
        for method, path, success in (
            ("GET", CONVERSATIONS, 200),
            ("GET", f"{url}/messages", 200),
            ("DELETE", url, 204),
        ):
            assert_error(client.request(method, path), 401, "UNAUTHORIZED")
            assert client.request(method, path, headers=headers).status_code == success


def test_conversation_routes_keep_host_and_body_guards() -> None:
    def empty_chunks() -> Iterator[bytes]:
        yield b""

    with make_client(FakeLLMClient(), max_request_bytes=1) as client:
        url = f"{CONVERSATIONS}/{uuid4()}"
        for method, path in (
            ("GET", CONVERSATIONS),
            ("GET", f"{url}/messages"),
            ("DELETE", url),
        ):
            assert client.request(method, path, headers={"Host": "example.test"}).status_code == 400
            assert_error(
                client.request(method, path, content=b"{}"), 413, "PAYLOAD_TOO_LARGE"
            )
            assert_error(
                client.request(method, path, content=b"x"), 415, "UNSUPPORTED_MEDIA_TYPE"
            )
            empty = client.request(method, path, content=empty_chunks())
            assert empty.request.headers["transfer-encoding"] == "chunked"
            assert empty.status_code == (200 if path == CONVERSATIONS else 404)
