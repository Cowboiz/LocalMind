"""Context assembly: what exactly reaches the LLM for each conversation.

A capturing fake LLM proves the application side independently of model quality: if these pass,
a wrong answer from a real model with the same history is a model/runtime problem, not ours.
"""

import logging
import threading
from datetime import UTC, datetime
from pathlib import Path

import pytest

from localmind.llm.ollama_client import ChatMessage, ModelInfo
from localmind.services import prompts
from localmind.services.chat_service import ChatService
from localmind.storage import repositories
from localmind.storage.db import initialize
from localmind.storage.repositories import ConversationRepository
from tests.conftest import FakeLLMClient


def make_chat(
    tmp_path: Path, llm: object, *, max_messages: int = 10, max_chars: int = 12000
) -> tuple[ChatService, ConversationRepository]:
    path = tmp_path / "chat.db"
    initialize(path)
    repository = ConversationRepository(path)
    chat = ChatService(
        repository, llm, "local",  # type: ignore[arg-type]
        history_max_messages=max_messages, history_max_chars=max_chars,
    )
    return chat, repository


def turn(user: str, answer: str) -> list[ChatMessage]:
    return [{"role": "user", "content": user}, {"role": "assistant", "content": answer}]


def test_each_conversation_receives_only_its_own_history_in_order(tmp_path: Path) -> None:
    llm = FakeLLMClient(models=["local:latest"])
    chat, _ = make_chat(tmp_path, llm)

    a = chat.send("Code for A is A123", None, None).exchange.conversation_id  # Answer 1
    b = chat.send("Code for B is B456", None, None).exchange.conversation_id  # Answer 2
    chat.send("Weather in A?", a, None)  # Answer 3 (interleaved on purpose)
    chat.send("Still B", b, None)  # Answer 4
    chat.send("What was the A code?", a, None)
    a_payload = llm.chat_calls[-1][1]
    chat.send("What was the B code?", b, None)
    b_payload = llm.chat_calls[-1][1]

    assert a_payload == [
        {"role": "system", "content": prompts.SYSTEM_PROMPT},
        *turn("Code for A is A123", "Answer 1"),
        *turn("Weather in A?", "Answer 3"),
        {"role": "user", "content": "What was the A code?"},
    ]
    assert b_payload == [
        {"role": "system", "content": prompts.SYSTEM_PROMPT},
        *turn("Code for B is B456", "Answer 2"),
        *turn("Still B", "Answer 4"),
        {"role": "user", "content": "What was the B code?"},
    ]
    assert not any("B456" in m["content"] for m in a_payload)
    assert not any("A123" in m["content"] for m in b_payload)


def test_order_is_deterministic_when_timestamps_collide(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A coarse clock (e.g. Windows timer resolution) can give several turns one timestamp."""

    class FrozenClock(datetime):
        @classmethod
        def now(cls, tz=None):  # type: ignore[no-untyped-def, override]
            return datetime(2026, 1, 1, tzinfo=UTC)

    monkeypatch.setattr(repositories, "datetime", FrozenClock)
    llm = FakeLLMClient(models=["local:latest"])
    chat, repository = make_chat(tmp_path, llm)
    cid = chat.send("one", None, None).exchange.conversation_id
    chat.send("two", cid, None)
    chat.send("three", cid, None)

    assert [m["content"] for m in llm.chat_calls[-1][1][1:]] == [
        "one", "Answer 1", "two", "Answer 2", "three",
    ]
    assert [m.content for m in repository.messages(cid)] == [
        "one", "Answer 1", "two", "Answer 2", "three", "Answer 3",
    ]


@pytest.mark.parametrize(("max_messages", "max_chars"), [(1, 12000), (10, 1), (10, 30)])
def test_truncation_never_drops_the_latest_user_message(
    tmp_path: Path, max_messages: int, max_chars: int
) -> None:
    llm = FakeLLMClient(models=["local:latest"])
    chat, _ = make_chat(tmp_path, llm, max_messages=max_messages, max_chars=max_chars)
    cid = chat.send("x" * 40, None, None).exchange.conversation_id
    chat.send("y" * 40, cid, None)
    latest = "The latest request is longer than the whole history budget: " + "z" * 100
    chat.send(latest, cid, None)

    payload = llm.chat_calls[-1][1]
    assert payload[0]["role"] == "system"
    assert payload[-1] == {"role": "user", "content": latest}
    history = payload[1:-1]
    assert len(history) <= max_messages
    assert sum(len(m["content"]) for m in history) <= max_chars
    # What is kept is the most recent contiguous tail, oldest first.
    full = [*turn("x" * 40, "Answer 1"), *turn("y" * 40, "Answer 2")]
    assert history == full[len(full) - len(history):]


class GatedLLM:
    """Holds the first chat call until the second one has finished (a late response)."""

    def __init__(self) -> None:
        self.calls: list[list[ChatMessage]] = []
        self.first_started = threading.Event()
        self.second_done = threading.Event()
        self._lock = threading.Lock()

    def list_models(self) -> list[ModelInfo]:
        return [ModelInfo(name="local:latest", size_bytes=1)]

    def chat(self, model: str, messages: list[ChatMessage]) -> str:
        with self._lock:
            self.calls.append(messages)
            first = len(self.calls) == 1
        question = messages[-1]["content"]
        if first:
            self.first_started.set()
            assert self.second_done.wait(5)
        return f"reply to {question}"


def test_a_late_response_is_stored_in_its_own_conversation(tmp_path: Path) -> None:
    llm = GatedLLM()
    chat, repository = make_chat(tmp_path, llm)
    a = repository.save_exchange(
        conversation_id=None, title="A", user_msg="A says A123", assistant_msg="ok A",
        model="local", mode="chat",
    ).conversation_id
    b = repository.save_exchange(
        conversation_id=None, title="B", user_msg="B says B456", assistant_msg="ok B",
        model="local", mode="chat",
    ).conversation_id

    results: dict[str, str] = {}
    def send_a() -> None:
        results["a"] = chat.send("A again", a, None).exchange.conversation_id

    slow = threading.Thread(target=send_a)
    slow.start()
    assert llm.first_started.wait(5)
    results["b"] = chat.send("B again", b, None).exchange.conversation_id
    llm.second_done.set()
    slow.join(5)

    assert results == {"a": a, "b": b}
    assert [m.content for m in repository.messages(a)] == [
        "A says A123", "ok A", "A again", "reply to A again",
    ]
    assert [m.content for m in repository.messages(b)] == [
        "B says B456", "ok B", "B again", "reply to B again",
    ]


def test_system_prompt_grounds_capabilities_and_comes_first(tmp_path: Path) -> None:
    llm = FakeLLMClient(models=["local:latest"])
    chat, _ = make_chat(tmp_path, llm)
    chat.send("Thời tiết hôm nay thế nào?", None, None)

    system = llm.chat_calls[-1][1][0]
    assert system["role"] == "system"
    text = system["content"].lower()
    for capability_rule in ("no internet", "no live data", "weather", "prices", "news"):
        assert capability_rule in text
    assert "role labels" in text


def test_prompts_and_history_are_not_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    llm = FakeLLMClient(models=["local:latest"])
    chat, _ = make_chat(tmp_path, llm)
    with caplog.at_level(logging.DEBUG):
        cid = chat.send("private synthetic secret S-789", None, None).exchange.conversation_id
        chat.send("follow-up S-790", cid, None)
    assert "S-789" not in caplog.text and "S-790" not in caplog.text
