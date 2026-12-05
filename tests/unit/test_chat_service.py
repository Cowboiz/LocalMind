from pathlib import Path

import pytest

from localmind.services.chat_service import ChatService, conversation_title
from localmind.storage.db import initialize
from localmind.storage.repositories import ConversationRepository
from tests.conftest import FakeLLMClient


@pytest.mark.parametrize(
    ("prompt", "title"),
    [("  Xin chào\nbạn  ", "Xin chào bạn"), ("a" * 60, "a" * 60), ("a" * 61, "a" * 59 + "…")],
)
def test_conversation_title(prompt: str, title: str) -> None:
    assert conversation_title(prompt) == title


def test_chat_includes_only_the_last_ten_messages(tmp_path: Path) -> None:
    path = tmp_path / "chat.db"
    initialize(path)
    llm = FakeLLMClient(models=["local:latest"])
    chat = ChatService(ConversationRepository(path), llm, "local")
    conversation_id = chat.chat("Turn 1", None, None).turn.conversation_id
    for turn in range(2, 8):
        chat.chat(f"Turn {turn}", conversation_id, None)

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
