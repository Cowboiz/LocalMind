"""Generate local chat replies and store successful turns."""

from dataclasses import dataclass

from localmind.llm.ollama_client import (
    ChatMessage,
    LLMClient,
    LLMUnavailableError,
    model_is_available,
)
from localmind.storage.repositories import ChatTurn, ConversationRepository

HISTORY_LIMIT = 10
TITLE_LIMIT = 60
SYSTEM_PROMPT = "You are LocalMind, a helpful assistant. Respond in the user's language."


class ModelNotInstalledError(LLMUnavailableError):
    """The requested model is absent from the local Ollama installation."""


@dataclass(frozen=True)
class ChatResult:
    turn: ChatTurn
    answer: str
    model: str


def conversation_title(message: str) -> str:
    title = " ".join(message.split())
    if len(title) > TITLE_LIMIT:
        return title[: TITLE_LIMIT - 1].rstrip() + "…"
    return title


class ChatService:
    def __init__(
        self, repository: ConversationRepository, llm: LLMClient, default_model: str
    ) -> None:
        self._repository = repository
        self._llm = llm
        self._default_model = default_model

    def chat(self, message: str, conversation_id: str | None, model: str | None) -> ChatResult:
        messages: list[ChatMessage] = [{"role": "system", "content": SYSTEM_PROMPT}]
        if conversation_id is not None:
            history = self._repository.messages(conversation_id, limit=HISTORY_LIMIT)
            messages.extend({"role": item.role, "content": item.content} for item in history)
        messages.append({"role": "user", "content": message})

        selected_model = self._default_model if model is None else model
        if not model_is_available(selected_model, self._llm.list_models()):
            raise ModelNotInstalledError
        answer = self._llm.chat(selected_model, messages)
        turn = self._repository.save_turn(
            conversation_id=conversation_id,
            title=conversation_title(message),
            prompt=message,
            answer=answer,
            model=selected_model,
        )
        return ChatResult(turn, answer, selected_model)
