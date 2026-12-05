from pathlib import Path

import pytest

from localmind.services.chat_service import ChatService
from localmind.storage.db import initialize
from localmind.storage.repositories import ConversationRepository
from tests.conftest import FakeLLMClient


@pytest.mark.parametrize(
    ("prompt", "title"),
    [("Xin chào bạn", "Xin chào bạn"), ("a" * 60, "a" * 60), ("a" * 61, "a" * 60)],
)
def test_conversation_title(tmp_path: Path, prompt: str, title: str) -> None:
    path = tmp_path / "chat.db"
    initialize(path)
    repository = ConversationRepository(path)
    llm = FakeLLMClient(models=["local:latest"])
    chat = ChatService(repository, llm, "local", history_max_messages=10, history_max_chars=12000)

    exchange = chat.send(prompt, None, None).exchange

    assert repository.get(exchange.conversation_id).title == title


def test_chat_includes_only_the_last_ten_messages(tmp_path: Path) -> None:
    path = tmp_path / "chat.db"
    initialize(path)
    llm = FakeLLMClient(models=["local:latest"])
    chat = ChatService(
        ConversationRepository(path), llm, "local", history_max_messages=10, history_max_chars=12000
    )
    conversation_id = chat.send("Turn 1", None, None).exchange.conversation_id
    for turn in range(2, 8):
        chat.send(f"Turn {turn}", conversation_id, None)

    model, messages = llm.chat_calls[-1]
    assert model == "local"
    assert messages[0]["role"] == "system"
    assert messages[1:-1] == [
        item
        for turn in range(2, 7)
        for item in (
            {"role": "user", "content": f"Turn {turn}"},
            {"role": "assistant", "content": f"Answer {turn}"},
        )
    ]
    assert messages[-1] == {"role": "user", "content": "Turn 7"}


def test_chat_drops_oldest_history_until_it_fits_character_limit(tmp_path: Path) -> None:
    path = tmp_path / "chat.db"
    initialize(path)
    llm = FakeLLMClient(models=["local:latest"])
    chat = ChatService(
        ConversationRepository(path), llm, "local", history_max_messages=10, history_max_chars=9
    )
    conversation_id = chat.send("Earlier", None, None).exchange.conversation_id
    chat.send("à", conversation_id, None)
    chat.send("The current message is longer than the history limit", conversation_id, None)

    messages = llm.chat_calls[-1][1]
    assert messages[0]["role"] == "system"
    assert messages[1:-1] == [
        {"role": "user", "content": "à"},
        {"role": "assistant", "content": "Answer 2"},
    ]
    assert messages[-1]["content"] == "The current message is longer than the history limit"
