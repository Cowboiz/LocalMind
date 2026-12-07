"""Build the messages sent to Ollama for plain chat."""

from collections.abc import Sequence

from localmind.llm.ollama_client import ChatMessage

# Capability grounding is best-effort: a prompt steers the model, it is not a security boundary
# (docs/ARCHITECTURE.md §4.1c). LocalMind has no web search, weather, price or news source in M1.
SYSTEM_PROMPT = (
    "You are LocalMind, a private assistant that runs entirely on the user's own computer. "
    "Respond in the user's language.\n"
    "Use the earlier messages of this conversation when the user refers to them.\n"
    "You have no internet access and no live data. Never state current weather, temperatures, "
    "prices, exchange rates, news or other real-time facts, not even as an estimate: say that "
    "you cannot access live information and suggest where to check.\n"
    "If you do not know something, say so instead of guessing.\n"
    'Do not add role labels such as "User:" or "Assistant:" and do not write the user\'s turns.'
)


def build_chat_messages(
    history: Sequence[ChatMessage],
    message: str,
    sources: Sequence[ChatMessage] | None = None,
) -> list[ChatMessage]:
    """System prompt, then this conversation's history oldest first, then the new message last."""
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        *history,
        *(sources or ()),
        {"role": "user", "content": message},
    ]
