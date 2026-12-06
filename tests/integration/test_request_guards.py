import asyncio
import json
import logging
from collections.abc import Iterator
from uuid import uuid4

import pytest
from starlette.types import Message

from localmind.api.main import create_app
from tests.conftest import FakeLLMClient, make_client, make_settings

CHAT = "/api/v1/chat"
HEALTH = "/api/v1/health"
MODEL = "qwen2.5:7b-instruct"
JSON_HEADERS = {"Content-Type": "application/json"}


def test_content_length_over_limit_is_rejected_before_parsing() -> None:
    llm = FakeLLMClient(models=[MODEL])
    with make_client(llm, max_request_bytes=4) as client:
        response = client.post(CHAT, content=b"invalid JSON", headers=JSON_HEADERS)
    assert response.status_code == 413
    assert response.json() == {
        "error": {
            "code": "PAYLOAD_TOO_LARGE",
            "message": "Request body is too large.",
            "details": {"max_bytes": 4},
        }
    }
    assert llm.chat_calls == []


@pytest.mark.parametrize("chunked", [False, True])
def test_chat_body_exactly_at_limit_is_accepted(chunked: bool) -> None:
    body = '{"message":"café"}'.encode()

    def chunks() -> Iterator[bytes]:
        yield body[:-3]
        yield body[-3:]

    with make_client(FakeLLMClient(models=[MODEL]), max_request_bytes=len(body)) as client:
        response = client.post(CHAT, content=chunks() if chunked else body, headers=JSON_HEADERS)
    assert response.status_code == 200
    assert response.json()["answer"] == "Answer 1"


@pytest.mark.parametrize(("method", "path"), [("POST", CHAT), ("GET", HEALTH)])
def test_chunked_body_over_limit_stops_receiving(method: str, path: str) -> None:
    llm = FakeLLMClient(models=[MODEL])
    app = create_app(make_settings(max_request_bytes=4), llm_client=llm)
    chunks = iter([b"1234", b"5"])
    sent: list[Message] = []

    async def receive() -> Message:
        chunk = next(chunks, None)
        assert chunk is not None, "The app read past the size limit."
        return {"type": "http.request", "body": chunk, "more_body": True}

    async def send(message: Message) -> None:
        sent.append(message)

    asyncio.run(
        app(
            {
                "type": "http",
                "method": method,
                "path": path,
                "headers": [
                    (b"host", b"localhost"),
                    (b"content-type", b"application/json"),
                    (b"transfer-encoding", b"chunked"),
                ],
            },
            receive,
            send,
        )
    )
    assert sent[0]["status"] == 413
    assert json.loads(sent[1]["body"]) == {
        "error": {
            "code": "PAYLOAD_TOO_LARGE",
            "message": "Request body is too large.",
            "details": {"max_bytes": 4},
        }
    }
    assert llm.chat_calls == []


@pytest.mark.parametrize("content_length", ["-1", "not-an-integer", "1.5"])
def test_invalid_content_length_is_rejected(content_length: str) -> None:
    with make_client(FakeLLMClient()) as client:
        response = client.post(CHAT, headers={**JSON_HEADERS, "Content-Length": content_length})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


def test_bodyless_get_is_unaffected_by_a_small_limit() -> None:
    with make_client(FakeLLMClient(), max_request_bytes=1) as client:
        assert client.get(HEALTH).status_code == 200


def test_trusted_host_and_token_are_checked_before_body_size() -> None:
    token = uuid4().hex
    with make_client(FakeLLMClient(), api_token=token, max_request_bytes=1) as client:
        wrong_host = client.post(CHAT, json={}, headers={"Host": "evil.com"})
        assert wrong_host.status_code == 400
        assert wrong_host.text == "Invalid host header"
        assert client.post(CHAT, json={}).status_code == 401
        assert client.post(CHAT, json={}, headers={"X-LocalMind-Token": token}).status_code == 413
        wrong_type = client.post(CHAT, content=b"x", headers={"X-LocalMind-Token": token})
        assert wrong_type.status_code == 415


@pytest.mark.parametrize("configured", [False, True])
def test_api_token_startup_warning(configured: bool, caplog: pytest.LogCaptureFixture) -> None:
    token = uuid4().hex
    caplog.set_level(logging.INFO)
    client = make_client(FakeLLMClient(), api_token=token if configured else "")
    assert not caplog.records
    with client:
        headers = {"X-LocalMind-Token": token} if configured else {}
        assert client.get(HEALTH, headers=headers).status_code == 200
        assert client.get(HEALTH, headers=headers).status_code == 200

    warnings = [
        record.getMessage()
        for record in caplog.records
        if record.name == "localmind.api.main" and record.levelno == logging.WARNING
    ]
    if configured:
        assert warnings == []
    else:
        assert warnings == [
            "Any local process can call the API. Set LOCALMIND_API_TOKEN to require authentication."
        ]
    assert token not in caplog.text
