"""Build the messages sent to Ollama for plain chat."""

from collections.abc import Sequence

from localmind.llm.ollama_client import ChatMessage

SYSTEM_PROMPT = "You are LocalMind, a helpful assistant. Respond in the user's language."


def build_chat_messages(
    history: Sequence[ChatMessage],
    message: str,
    sources: Sequence[ChatMessage] | None = None,
) -> list[ChatMessage]:
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        *history,
        *(sources or ()),
        {"role": "user", "content": message},
    ]
