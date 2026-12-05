"""Generate local chat replies and store successful turns."""

import logging
from dataclasses import dataclass
from time import perf_counter

from localmind.llm.ollama_client import (
    ChatMessage,
    LLMClient,
    LLMUnavailableError,
    ModelNotFoundError,
    model_is_available,
)
from localmind.services.prompts import build_chat_messages
from localmind.storage.repositories import ChatExchange, ConversationRepository

TITLE_LIMIT = 60
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ChatResult:
    exchange: ChatExchange
    answer: str
    model: str


class ChatService:
    def __init__(
        self,
        repository: ConversationRepository,
        llm: LLMClient,
        default_model: str,
        *,
        history_max_messages: int,
        history_max_chars: int,
    ) -> None:
        self._repository = repository
        self._llm = llm
        self._default_model = default_model
        self._history_max_messages = history_max_messages
        self._history_max_chars = history_max_chars

    def _history(self, conversation_id: str) -> list[ChatMessage]:
        recent = self._repository.recent_messages(conversation_id, self._history_max_messages)
        history: list[ChatMessage] = []
        remaining = self._history_max_chars
        for item in reversed(recent):
            remaining -= len(item.content)
            if remaining < 0:
                break
            history.append({"role": item.role, "content": item.content})
        history.reverse()
        return history

    def send(self, message: str, conversation_id: str | None, model: str | None) -> ChatResult:
        started = perf_counter()
        history = [] if conversation_id is None else self._history(conversation_id)
        messages = build_chat_messages(history, message)
        selected_model = self._default_model if model is None else model
        try:
            if not model_is_available(selected_model, self._llm.list_models()):
                raise ModelNotFoundError
            answer = self._llm.chat(selected_model, messages)
        except ModelNotFoundError:
            if model is None:
                raise LLMUnavailableError("The configured Ollama model is unavailable.") from None
            raise
        exchange = self._repository.save_exchange(
            conversation_id=conversation_id,
            title=message[:TITLE_LIMIT],
            user_msg=message,
            assistant_msg=answer,
            model=selected_model,
            mode="chat",
        )
        logger.info(
            "Chat stored conversation_id=%s message_id=%s duration_ms=%.0f",
            exchange.conversation_id,
            exchange.message_id,
            (perf_counter() - started) * 1000,
        )
        return ChatResult(exchange, answer, selected_model)
